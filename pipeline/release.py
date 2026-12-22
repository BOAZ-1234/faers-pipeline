"""서빙 파일 묶음을 S3 에 올리고, 어느 묶음을 쓸지 가리키는 serving/current.json 을 바꾼다.

파일은 날짜 폴더(dt=)에 새로 올리고 기존 파일은 덮어쓰지 않는다. current.json 은 전부 올라간 뒤 마지막에 바꾼다.
그래서 도중에 죽어도 서빙은 이전 묶음을 그대로 쓰고, 되돌릴 때는 current.json 만 바꾸면 된다.

  python pipeline/release.py pull                               # 다음 단계가 쓸 현재 묶음 내려받기
  python pipeline/release.py publish --quarter 2026Q3 --dt 20261222
  python pipeline/release.py rollback                           # 바로 이전 묶음으로
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from _common import BUCKET, ROOT, ZIP_DIR, GateFailed, out_dir, run
from faers_lib.quarters import parse, zip_name

PREFIX = f"s3://{BUCKET}/serving"
CURRENT = f"{PREFIX}/current.json"
DICT_DIR = ROOT / "silver" / "drug_dict"
BASE_DIR = ROOT / "out" / "quarterly" / "current"
DICT_FILES = ("resolution_merged.csv", "raw_name_entity_map.csv", "candidate_merged.csv")

# current.json 이 아직 없을 때(자동화 전) 쓰던 자리.
FIRST = {
    "dt": "20261205", "quarter": "2026Q2", "run_id": "v6_20261205", "previous": None,
    "files": {"fct_signal_scores.parquet": "scoring_v6_loga/dt=20261205/fct_signal_scores.parquet",
              **{f: f"inputs/{f}" for f in (*DICT_FILES, "case_list.parquet", "comeds.parquet", "panel_all.parquet")}},
}


def aws(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["aws", "s3", *args, "--only-show-errors"], capture_output=True, text=True)


def copy(src: str, dst: str) -> None:
    r = aws("cp", src, dst)
    if r.returncode:
        raise GateFailed(f"복사 실패 {src} → {dst}: {r.stderr.strip()}")


def load_current() -> dict:
    r = aws("cp", CURRENT, "-")
    if r.returncode == 0:
        return json.loads(r.stdout)
    # "아직 없음"일 때만 기본값을 쓴다. 권한·네트워크 오류를 "없음"으로 읽으면 옛 묶음으로 되돌아간다.
    if "404" in r.stderr or "does not exist" in r.stderr or "NoSuchKey" in r.stderr:
        return FIRST
    raise GateFailed(f"current.json 을 읽지 못했습니다: {r.stderr.strip()}")


def write_current(cur: dict) -> None:
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "current.json"
        f.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        copy(str(f), CURRENT)


def pull() -> None:
    cur = load_current()
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    for name in DICT_FILES:
        copy(f"{PREFIX}/{cur['files'][name]}", str(DICT_DIR / name))
    for name in ("fct_signal_scores.parquet", "panel_all.parquet"):
        copy(f"{PREFIX}/{cur['files'][name]}", str(BASE_DIR / name))
    print(f"현재 묶음 {cur['run_id']} ({cur['quarter']}) 내려받음")


def describe(path: Path) -> dict:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(1 << 20):
            h.update(block)
    return {"bytes": path.stat().st_size, "sha256": h.hexdigest()}


def make_release(cur: dict, quarter: str, dt: str) -> dict:
    """새 current.json 내용. 이전 묶음은 되돌리기용으로 한 단계만 들고 있는다."""
    if parse(quarter) < parse(cur["quarter"]):
        raise GateFailed(f"지금 서빙 중인 {cur['quarter']} 보다 앞선 {quarter} 는 올리지 않습니다.")
    if dt == cur["dt"] and quarter != cur["quarter"]:
        raise GateFailed(f"dt={dt} 는 {cur['quarter']} 가 쓰고 있습니다. 다른 날짜로 실행하세요.")
    files = dict(cur["files"])
    files["fct_signal_scores.parquet"] = f"scoring_v6_loga/dt={dt}/fct_signal_scores.parquet"
    for name in (*DICT_FILES, "case_list.parquet", "comeds.parquet", "panel_all.parquet"):
        files[name] = f"inputs/dt={dt}/{name}"
    # 같은 묶음을 다시 올리는 경우(재시도) 되돌릴 대상이 자기 자신이 되지 않게 한다.
    previous = cur["previous"] if dt == cur["dt"] else {k: v for k, v in cur.items() if k != "previous"}
    return {"dt": dt, "quarter": quarter, "run_id": f"v6_{dt}", "files": files, "previous": previous}


def publish(quarter: str, dt: str) -> None:
    new = make_release(load_current(), quarter, dt)
    made = out_dir(quarter)
    local = {f: made / f for f in ("fct_signal_scores.parquet", "case_list.parquet", "comeds.parquet",
                                   "panel_all.parquet")} | {f: DICT_DIR / f for f in DICT_FILES}
    missing = [str(p) for p in local.values() if not p.exists()]
    if missing:
        raise GateFailed(f"올릴 파일이 없습니다: {missing}")
    zip_path = ZIP_DIR / quarter / zip_name(quarter)
    manifest = {
        "run_id": new["run_id"], "source_period": quarter, "scoring_version": "v6_loga",
        "source_file": {"name": zip_path.name, **(describe(zip_path) if zip_path.exists() else {})},
        "git_commit": subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
                                     text=True).stdout.strip(),
        "published_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "files": {n: {"key": new["files"][n], **describe(p)} for n, p in local.items()},
        "checks": {f.stem: json.loads(f.read_text(encoding="utf-8"))
                   for f in (made / "check_scores.json", made / "dict" / "stats.json",
                             made / "drift" / "summary.json") if f.exists()},
    }
    for name, path in local.items():
        copy(str(path), f"{PREFIX}/{new['files'][name]}")
    unmatched = made / "dict" / "new_unmatched.csv"
    if unmatched.exists():
        copy(str(unmatched), f"{PREFIX}/inputs/dt={dt}/new_unmatched.csv")
    f = made / "run_manifest.json"
    f.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    copy(str(f), f"{PREFIX}/scoring_v6_loga/dt={dt}/run_manifest.json")
    write_current(new)
    print(f"서빙 묶음 교체: {new['run_id']} ({quarter})")


def rollback() -> None:
    cur = load_current()
    if not cur.get("previous"):
        raise GateFailed("되돌릴 이전 묶음이 없습니다.")
    # rolled_back: 예약 실행이 다음 날 같은 분기를 다시 올리지 않게 남긴다(actions.py check).
    write_current({**cur["previous"], "previous": None, "rolled_back": cur["quarter"]})
    print(f"{cur['run_id']} → {cur['previous']['run_id']}")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pull")
    sub.add_parser("rollback")
    pub = sub.add_parser("publish")
    pub.add_argument("--quarter", required=True)
    pub.add_argument("--dt", required=True)
    args = p.parse_args()
    if args.cmd == "publish":
        publish(args.quarter, args.dt)
    else:
        {"pull": pull, "rollback": rollback}[args.cmd]()
    return 0


if __name__ == "__main__":
    run(main)
