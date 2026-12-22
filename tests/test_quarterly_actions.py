"""GitHub Actions 가 부르는 pipeline/actions.py — 서버를 언제 켜고 끄는지."""
import base64
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

import actions  # noqa: E402
import release  # noqa: E402
from _common import GateFailed  # noqa: E402


class Fake:
    def __init__(self, state="stopped", sessions=0, statuses=("Success",), online=True):
        self.state, self.sessions, self.statuses, self.online = state, sessions, list(statuses), online
        self.calls = []

    def describe_instances(self, **_):
        return {"Reservations": [{"Instances": [{"State": {"Name": self.state}}]}]}

    def start_instances(self, **_):
        self.calls.append("start")
        self.state = "running"

    def stop_instances(self, **_):
        self.calls.append("stop")

    def describe_instance_information(self, **_):
        return {"InstanceInformationList": [{"PingStatus": "Online"}] if self.online else []}

    def describe_sessions(self, **_):
        return {"Sessions": [{}] * self.sessions}

    def send_command(self, Parameters, **_):
        self.calls.append("send")
        self.command = Parameters["commands"][0]
        return {"Command": {"CommandId": "cid"}}

    def get_command_invocation(self, **_):
        return {"Status": self.statuses.pop(0), "StandardOutputContent": "", "StandardErrorContent": ""}


@pytest.fixture
def use(monkeypatch, tmp_path):
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setattr(actions, "POLL_SECONDS", 0)

    def _use(fake):
        monkeypatch.setattr(actions, "client", lambda _: fake)
        return lambda: dict(x.split("=", 1) for x in out.read_text().splitlines()) if out.exists() else {}
    return _use


def test_start_boots_server_and_runs_same_commit(use):
    fake = Fake()
    out = use(fake)
    actions.start("2026Q3", "true", "abc123")
    assert fake.calls == ["start", "send"] and out() == {"was_running": "false", "command_id": "cid"}
    script = base64.b64decode(re.search(r"echo (\S+)", fake.command)[1]).decode()
    assert "--detach abc123" in script and "run_dag.sh 2026Q3 true" in script and "ssm-user" in fake.command


def test_server_that_never_comes_up_can_still_be_stopped(use):
    fake = Fake(online=False)
    out = use(fake)
    with pytest.raises(GateFailed):
        actions.start("2026Q3", "true", "abc", timeout=0)
    actions.stop(out()["was_running"])
    assert fake.calls == ["start", "stop"]


@pytest.mark.parametrize("quarter, publish", [("2026Q3; rm -rf /", "true"), ("2026Q3", "yes; ls")])
def test_bad_input_never_reaches_server(use, quarter, publish):
    fake = Fake()
    use(fake)
    with pytest.raises(ValueError):
        actions.start(quarter, publish, "abc")
    assert fake.calls == []


@pytest.mark.parametrize("was_running, sessions, stopped", [
    ("false", 0, True), ("true", 0, False), ("false", 1, False), ("", 0, False)])
def test_stop_only_our_idle_server(use, was_running, sessions, stopped):
    fake = Fake("running", sessions)
    use(fake)
    actions.stop(was_running)
    assert (fake.calls == ["stop"]) is stopped


def test_wait(use):
    pytest.importorskip("botocore")
    out = use(Fake(statuses=["Pending", "InProgress", "Success"]))
    actions.wait("cid", 1)
    assert out()["done"] == "true"
    use(Fake(statuses=["InProgress", "Failed"]))
    with pytest.raises(GateFailed, match="Failed"):
        actions.wait("cid", 1)
    actions.wait("cid", 0)
    assert out()["done"] == "false"
    with pytest.raises(GateFailed):
        actions.wait("cid", 0, last=True)


@pytest.mark.parametrize("current, published, want", [
    ({"quarter": "2026Q2"}, True, "2026Q3"), ({"quarter": "2026Q2"}, False, ""),
    ({"quarter": "2026Q2", "rolled_back": "2026Q3"}, True, "")])
def test_check_picks_next_quarter(use, monkeypatch, current, published, want):
    out = use(None)
    monkeypatch.setattr(release, "load_current", lambda: current)
    monkeypatch.setattr(actions.quarters, "find_release", lambda q: ("url", 1) if published else None)
    actions.check("")
    assert out()["quarter"] == want
