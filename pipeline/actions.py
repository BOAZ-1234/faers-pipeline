"""GitHub Actions 가 부르는 명령: 새 분기 확인 → 서버 켜고 DAG 시작 → 기다리기 → 서버 끄기.

  check   처리할 분기가 있으면 quarter 출력
  start   서버를 켜고 DAG 을 시작. was_running, command_id 출력
  wait    끝날 때까지 기다린다. 시간 안에 안 끝나면 done=false (작업 하나가 최대 6시간이라 이어서 기다린다)
  stop    서버 끄기

필요한 권한은 infra/policies/faers-github-actions.json.
"""
from __future__ import annotations

import argparse
import base64
import os
import shlex
import time

from _common import GateFailed, run
from faers_lib import quarters

INSTANCE = "i-09ea3552c292bd78c"  # faers-work
REGION = "ap-northeast-2"
REPO = "https://github.com/BOAZ-1234/faers-pipeline.git"
RUNNING = ("Pending", "InProgress", "Delayed", "Cancelling")
MAX_HOURS = 17
POLL_SECONDS = 30


def client(name: str):
    import boto3

    return boto3.client(name, region_name=REGION)


def output(**values) -> None:
    for k, v in values.items():
        print(f"{k}={v}")
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
                f.write(f"{k}={v}\n")


def check(quarter: str) -> None:
    """지정한 분기, 없으면 지금 서빙 중인 것의 바로 다음 분기. 한 분기를 놓쳐도 순서대로 따라잡는다."""
    if quarter:
        quarters.parse(quarter)
    else:
        from release import load_current

        cur = load_current()
        quarter = quarters.shift(cur["quarter"], 1)
        if cur.get("rolled_back") == quarter:
            print(f"{quarter} 는 되돌린 분기라 자동으로 돌리지 않습니다. 고친 뒤 분기를 지정해 직접 실행하세요.")
            return output(quarter="")
    found = quarters.find_release(quarter)
    print(f"{quarter}: " + (f"공개됨 {found[0]}" if found else "아직 공개되지 않음"))
    output(quarter=quarter if found else "")


def server_state(ec2) -> str:
    r = ec2.describe_instances(InstanceIds=[INSTANCE])
    return r["Reservations"][0]["Instances"][0]["State"]["Name"]


def boot_command(quarter: str, publish: str, sha: str) -> str:
    """SSM 은 root 로 실행하므로 ssm-user 로 바꾼다. 서버 코드는 이 워크플로와 같은 커밋으로 맞춘다."""
    quarters.parse(quarter)
    if publish not in ("true", "false"):
        raise ValueError(f"publish 는 true/false: {publish!r}")
    script = f"""set -euo pipefail
mkdir -p ~/airflow && cd ~/airflow
[ -d faers-pipeline/.git ] || git clone -q {REPO} faers-pipeline
cd faers-pipeline
git fetch -q origin
git checkout -q --detach {shlex.quote(sha)}
exec bash pipeline/run_dag.sh {quarter} {publish}
"""
    b64 = base64.b64encode(script.encode()).decode()
    return f"echo {b64} | base64 -d | sudo -H -u ssm-user bash -s"


def start(quarter: str, publish: str, sha: str, timeout: int = 600) -> None:
    command = boot_command(quarter, publish, sha)
    ec2, ssm = client("ec2"), client("ssm")
    was_running = server_state(ec2) in ("running", "pending")
    # 켜기 전에 먼저 남긴다 — 이 뒤에서 실패해도 stop 이 서버를 끌 수 있게.
    output(was_running=str(was_running).lower())
    end = time.monotonic() + timeout
    if not was_running:
        while server_state(ec2) == "stopping" and time.monotonic() < end:
            time.sleep(POLL_SECONDS)
        ec2.start_instances(InstanceIds=[INSTANCE])
    while True:
        info = ssm.describe_instance_information(
            Filters=[{"Key": "InstanceIds", "Values": [INSTANCE]}])["InstanceInformationList"]
        if info and info[0]["PingStatus"] == "Online" and server_state(ec2) == "running":
            break
        if time.monotonic() > end:
            raise GateFailed(f"{timeout}초 안에 서버가 준비되지 않았습니다.")
        time.sleep(POLL_SECONDS)
    r = ssm.send_command(InstanceIds=[INSTANCE], DocumentName="AWS-RunShellScript", TimeoutSeconds=600,
                         Parameters={"commands": [command], "executionTimeout": [str(MAX_HOURS * 3600)]})
    output(command_id=r["Command"]["CommandId"])


def wait(command_id: str, minutes: float, last: bool = False) -> None:
    from botocore.exceptions import BotoCoreError, ClientError

    ssm, end, errors = client("ssm"), time.monotonic() + minutes * 60, 0
    while time.monotonic() < end:
        time.sleep(POLL_SECONDS)
        try:
            r = ssm.get_command_invocation(CommandId=command_id, InstanceId=INSTANCE)
        except (BotoCoreError, ClientError) as exc:  # 보낸 직후이거나 잠깐 끊긴 것 — 몇 번은 다시 본다
            errors += 1
            if errors > 10:
                raise GateFailed(f"상태를 확인하지 못했습니다: {exc}") from exc
            continue
        errors = 0
        if r["Status"] not in RUNNING:
            print(r["StandardOutputContent"], r["StandardErrorContent"], sep="\n")
            if r["Status"] != "Success":
                raise GateFailed(f"파이프라인 실패: {r['Status']}")
            return output(done="true")
    if last:
        raise GateFailed(f"{MAX_HOURS}시간 가까이 지나도 끝나지 않았습니다.")
    output(done="false")


def stop(was_running: str) -> None:
    """우리가 켠 서버만, 접속한 사람이 없을 때만 끈다. 남겨 둔 서버는 유휴 2시간 경보가 끈다."""
    if was_running != "false":
        print("이 실행이 켠 서버가 아니라 그대로 둡니다.")
        return
    sessions = client("ssm").describe_sessions(
        State="Active", Filters=[{"key": "Target", "value": INSTANCE}])["Sessions"]
    if sessions:
        print(f"접속 중인 사람이 있어 그대로 둡니다({len(sessions)}명).")
        return
    client("ec2").stop_instances(InstanceIds=[INSTANCE])
    print("서버를 껐습니다.")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--quarter", default="")
    s = sub.add_parser("start")
    s.add_argument("--quarter", required=True)
    s.add_argument("--publish", default="true")
    s.add_argument("--sha", required=True)
    w = sub.add_parser("wait")
    w.add_argument("--command-id", required=True)
    w.add_argument("--minutes", type=float, default=335)
    w.add_argument("--last", action="store_true", help="마지막 대기 — 안 끝나면 실패")
    e = sub.add_parser("stop")
    e.add_argument("--was-running", default="")
    a = p.parse_args()
    if a.cmd == "check":
        check(a.quarter)
    elif a.cmd == "start":
        start(a.quarter, a.publish, a.sha)
    elif a.cmd == "wait":
        wait(a.command_id, a.minutes, a.last)
    else:
        stop(a.was_running)
    return 0


if __name__ == "__main__":
    run(main)
