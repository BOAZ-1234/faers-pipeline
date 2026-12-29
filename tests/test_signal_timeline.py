"""에이전트 ② signal_timeline 테스트 — 작은 가짜 패널로 실제 서빙 앱을 띄워 확인한다."""

from __future__ import annotations

import pytest

duckdb = pytest.importorskip("duckdb")
testclient = pytest.importorskip("fastapi.testclient")

from agent.tools.signal_timeline import signal_timeline  # noqa: E402


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("serving")
    signals_path = tmp / "signals.parquet"
    panel_path = tmp / "panel_all.parquet"
    gold_path = tmp / "gold_cases.csv"

    con = duckdb.connect()
    # 메인 순위표(끝 시점 집계) — /pair 등 다른 엔드포인트가 쓰는 테이블. 이 테스트는 건드리지 않음.
    con.execute(
        "CREATE TABLE s(ingredient VARCHAR, pt VARCHAR, a INT, a_plus_b INT, a_plus_c INT, n INT, "
        "ic DOUBLE, ic025 DOUBLE, ror DOUBLE, prr DOUBLE, solo_case_count INT, combo_case_count INT)"
    )
    con.execute("INSERT INTO s VALUES ('drugA','Nausea',10,10,10,1000,1.0,2.0,1.5,1.4,5,5)")
    con.execute(f"COPY s TO '{signals_path.as_posix()}' (FORMAT parquet)")

    # 분기 패널. a 는 그 체크포인트까지의 **누적** 건수다(panel_all.parquet 실데이터 확인 —
    # 마지막 체크포인트 a 가 fct_signal_scores 전체 기간 a 와 일치, 그래서 당연히 감소하지 않는다).
    # drugA×Nausea: 8032(a=1,ic025=-1, 게이트 미통과) -> 8033(a=4,ic025=1.2, 최초 통과)
    # -> 8034(a=10,ic025=2.0) -> 8035(a=25,ic025=2.5). 신규 건수(차분) 3→6→15 로 갈수록 느니까 증가 추세.
    # drugB×Headache: 한 분기뿐이라 추세 판단 불가(점 1개).
    # drugC×Dizziness: 게이트를 한 번도 못 넘음(ic025 계속 0 이하).
    con.execute(
        "CREATE TABLE p(ingredient VARCHAR, pt VARCHAR, Q INT, a DOUBLE, ic025 DOUBLE, "
        "death_frac DOUBLE, serious_frac DOUBLE, dechal_frac DOUBLE, rechal_frac DOUBLE, recency DOUBLE)"
    )
    rows = [
        ("drugA", "Nausea", 8032, 1.0, -1.0),
        ("drugA", "Nausea", 8033, 4.0, 1.2),
        ("drugA", "Nausea", 8034, 10.0, 2.0),
        ("drugA", "Nausea", 8035, 25.0, 2.5),
        ("drugB", "Headache", 8040, 4.0, 0.5),
        ("drugC", "Dizziness", 8020, 1.0, -2.0),
        ("drugC", "Dizziness", 8021, 2.0, -0.5),
        # drugD×Vomiting: 누적 a=[10,60,80,85] 자체는 끝까지 감소하지 않는다(누적이라 당연함) —
        # 그런데 신규 건수(차분) 는 50->20->5 로 계속 줄고 있다. a 자체의 기울기로 판단하면 누적은
        # 절대 음수가 될 수 없어 영원히 increasing/flat 만 나오는 버그(PR#90 리뷰로 발견)를,
        # 차분의 기울기로 판단해야 여기서 decreasing 이 나온다.
        ("drugD", "Vomiting", 8032, 10.0, 1.0),
        ("drugD", "Vomiting", 8033, 60.0, 1.0),
        ("drugD", "Vomiting", 8034, 80.0, 1.0),
        ("drugD", "Vomiting", 8035, 85.0, 1.0),
    ]
    for ing, pt, q, a, ic in rows:
        con.execute(
            "INSERT INTO p VALUES (?, ?, ?, ?, ?, NULL, NULL, NULL, NULL, NULL)", [ing, pt, q, a, ic]
        )
    con.execute(f"COPY p TO '{panel_path.as_posix()}' (FORMAT parquet)")

    # gold: drugA×Nausea 만 양성, action_q=8036(최초통과 8033 대비 3분기 리드).
    # key 는 canonical()(소문자) 로 들어온다 — panel/signals 의 pt 원표기(Nausea)와 대소문자가 다름.
    # 이 불일치를 그대로 두면 join 이 항상 실패해 lead_quarters 가 전부 null 이 되는 회귀가 난다.
    gold_path.write_text(
        "key,band,action_q,rank,a,ic025,death_frac,serious_frac,dechal_frac,rechal_frac,recency\n"
        "druga||nausea,rank_top100k,8036,1,99,3.0,0.0,0.0,0.0,0.0,0.0\n",
        encoding="utf-8",
    )

    from serving import app as serving_app

    mp = pytest.MonkeyPatch()
    mp.setattr(serving_app, "SOURCE", str(signals_path))
    mp.setattr(serving_app, "RESOLUTION_SOURCE", "")
    mp.setattr(serving_app, "PANEL_SOURCE", str(panel_path))
    mp.setattr(serving_app, "GOLD_SOURCE", str(gold_path))
    with testclient.TestClient(serving_app.app) as c:
        yield c
    mp.undo()


def test_first_gate_and_leadtime_from_gold(client):
    out = signal_timeline("drugA", "Nausea", client)
    assert out.status == "success"
    assert out.data["first_q"] == 8033
    assert out.data["first_quarter_label"] == "2008Q2"
    assert out.data["lead_quarters"] == 8036 - 8033 == 3
    assert out.data["trend"] == "increasing"
    assert len(out.data["series"]) == 4
    assert out.sources[0].type == "internal"
    assert any("누적" in c for c in out.caveats)


def test_single_quarter_has_no_trend(client):
    out = signal_timeline("drugB", "Headache", client)
    assert out.status == "success"
    assert out.data["trend"] is None
    assert any("추세" in c for c in out.caveats)


def test_never_gated_pair_has_no_leadtime(client):
    out = signal_timeline("drugC", "Dizziness", client)
    assert out.status == "success"
    assert out.data["first_q"] is None
    assert out.data["lead_quarters"] is None
    assert any("게이트" in c and "리드타임" in c for c in out.caveats)


def test_unknown_pair_is_no_data(client):
    out = signal_timeline("no-such-drug", "Nausea", client)
    assert out.status == "no_data"
    assert out.data is None


def test_trend_uses_deltas_not_the_cumulative_value_itself(client):
    # 누적 a = [10, 60, 80, 85] 는 끝까지 감소하지 않지만(누적이라 당연함), 구간별 신규 건수는
    # 50 -> 20 -> 5 로 계속 줄어든다. a 자체의 기울기로 판단하면 누적값은 절대 음수가 될 수 없어
    # decreasing 이 영원히 나올 수 없는 버그였다(PR#90 리뷰) — 차분 기준으로는 decreasing 이 맞다.
    out = signal_timeline("drugD", "Vomiting", client)
    assert out.status == "success"
    assert out.data["trend"] == "decreasing"


def test_dossier_returns_the_served_timeline_and_verified_lead(client, monkeypatch):
    from agent.schemas.tool_output import no_data
    from serving import dossier

    monkeypatch.delenv("FAERS_DOSSIER_MODEL", raising=False)
    monkeypatch.setattr(dossier, "check_fda_label", lambda *_: no_data("check_fda_label", "no label"))
    monkeypatch.setattr(dossier, "search_europepmc", lambda *_: no_data("search_europepmc", "no matches"))
    target = {"ingredient": "drugA", "pt": "Nausea"}

    response = client.post("/dossier", json=target)

    assert response.status_code == 200
    result = response.json()
    timeline = client.get("/timeline/pair", params=target).json()
    assert result["timeline"] == timeline
    assert {"tool": "signal_timeline", "field": "lead_quarters", "value": "3"} in (
        result["report"]["temporal_trend"]["cited"]
    )
