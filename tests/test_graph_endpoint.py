"""/graph 엔드포인트 테스트 — 작은 가짜 case_list 로 실제 서빙 앱을 띄워 확인한다."""

from __future__ import annotations

import pytest

duckdb = pytest.importorskip("duckdb")
testclient = pytest.importorskip("fastapi.testclient")


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    path = tmp_path_factory.mktemp("serving") / "signals.parquet"
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE s(ingredient VARCHAR, pt VARCHAR, a INT, a_plus_b INT, a_plus_c INT, n INT, "
        "ic DOUBLE, ic025 DOUBLE, ror DOUBLE, prr DOUBLE, solo_case_count INT, combo_case_count INT)"
    )
    con.execute(
        "INSERT INTO s VALUES "
        "('acetaminophen', 'Nausea', 150, 1000, 5000, 100000, 1.0, 0.8, 1.4, 1.3, 100, 50), "
        "('acetaminophen', 'Odd/event', 2, 2, 2, 100000, 0.5, -1.0, 1.0, 1.0, 2, 0), "  # 게이트 미통과
        "('metformin', 'Headache', 10, 10, 10, 100000, 0.9, 0.5, 1.2, 1.1, 10, 0)"  # 게이트 통과, case_list 없음
    )
    con.execute(f"COPY s TO '{path.as_posix()}' (FORMAT parquet)")

    cases_path = path.with_name("case_list.parquet")
    con.execute(
        "CREATE TABLE cl(ingredient VARCHAR, pt VARCHAR, total_cases INT, caseid VARCHAR, "
        "report_dt VARCHAR, event_q VARCHAR, age DOUBLE, sex VARCHAR, country VARCHAR, role VARCHAR, "
        "outcomes VARCHAR[], other_suspects VARCHAR[], n_other_suspects INT, "
        "comeds VARCHAR[], n_comeds INT)"
    )
    # acetaminophen×Nausea 의 3개 신고. case1·case2 는 ibuprofen 을 공유(comed), case1 은 aspirin도 의심약 공유.
    con.execute(
        "INSERT INTO cl VALUES "
        "('acetaminophen', 'Nausea', 3, 'case1', '2024-01-03', '2024Q1', 50, 'F', 'KR', 'PS', "
        " [], ['aspirin'], 1, ['ibuprofen'], 1), "
        "('acetaminophen', 'Nausea', 3, 'case2', '2024-01-02', '2024Q1', 40, 'M', 'KR', 'PS', "
        " [], [], 0, ['ibuprofen'], 1), "
        "('acetaminophen', 'Nausea', 3, 'case3', '2024-01-01', '2024Q1', 30, 'F', 'KR', 'PS', "
        " [], [], 0, [], 0)"
    )
    # case1 은 다른 (ingredient, pt) 로도 샘플에 잡혀 있다 → Nausea 의 관련 반응으로 Dizziness 가 나와야 함.
    con.execute(
        "INSERT INTO cl VALUES "
        "('aspirin', 'Dizziness', 1, 'case1', '2024-01-03', '2024Q1', 50, 'F', 'KR', 'SS', "
        " [], [], 0, [], 0)"
    )
    con.execute(f"COPY cl TO '{cases_path.as_posix()}' (FORMAT parquet)")
    con.close()

    from serving import app as serving_app

    mp = pytest.MonkeyPatch()
    mp.setattr(serving_app, "SOURCE", str(path))
    mp.setattr(serving_app, "RESOLUTION_SOURCE", "")
    mp.setattr(serving_app, "CASE_LIST_SOURCE", str(cases_path))
    mp.setattr(serving_app, "KFDA_SOURCE", "")
    with testclient.TestClient(serving_app.app) as c:
        yield c
    mp.undo()


def test_graph_has_center_nodes_and_signal_edge(client):
    r = client.get("/graph", params={"ingredient": "acetaminophen", "pt": "Nausea"})
    assert r.status_code == 200
    body = r.json()
    centers = [n for n in body["nodes"] if n["is_center"]]
    assert {n["id"] for n in centers} == {"ing::acetaminophen", "pt::Nausea"}
    signal_edges = [e for e in body["edges"] if e["kind"] == "signal"]
    assert signal_edges == [{
        "source": "ing::acetaminophen", "target": "pt::Nausea", "weight": 3,
        "kind": "signal", "role": None,
    }]
    assert body["sample_cases"] == 3


def test_graph_finds_comedication_with_role_and_weight(client):
    body = client.get("/graph", params={"ingredient": "acetaminophen", "pt": "Nausea"}).json()
    comeds = {e["target"]: e for e in body["edges"] if e["kind"] == "comedication"}
    assert comeds["ing::ibuprofen"]["weight"] == 2
    assert comeds["ing::ibuprofen"]["role"] == "concomitant"
    assert comeds["ing::aspirin"]["weight"] == 1
    assert comeds["ing::aspirin"]["role"] == "suspect"


def test_graph_finds_co_reaction_via_shared_caseid(client):
    body = client.get("/graph", params={"ingredient": "acetaminophen", "pt": "Nausea"}).json()
    co_rx = {e["target"]: e for e in body["edges"] if e["kind"] == "co_reaction"}
    assert co_rx["pt::Dizziness"]["weight"] == 1
    rx_node = next(n for n in body["nodes"] if n["id"] == "pt::Dizziness")
    assert rx_node == {"id": "pt::Dizziness", "type": "pt", "label": "Dizziness", "is_center": False}


def test_graph_limit_caps_related_nodes_per_side(client):
    body = client.get("/graph", params={"ingredient": "acetaminophen", "pt": "Nausea", "limit": 1}).json()
    assert len([e for e in body["edges"] if e["kind"] == "comedication"]) == 1
    # weight 가 더 큰 ibuprofen(2건)이 aspirin(1건)보다 우선해야 함
    kept = next(e for e in body["edges"] if e["kind"] == "comedication")
    assert kept["target"] == "ing::ibuprofen"


def test_graph_below_gate_pair_is_404(client):
    r = client.get("/graph", params={"ingredient": "acetaminophen", "pt": "Odd/event"})
    assert r.status_code == 404
    assert r.json()["detail"] == "pair below gate"


def test_graph_unknown_pair_is_404(client):
    r = client.get("/graph", params={"ingredient": "no-such-drug", "pt": "Nausea"})
    assert r.status_code == 404
    assert r.json()["detail"] == "pair not found"


def test_graph_stale_case_list_is_503(client):
    # 신호 기준(a>=3, ic025>0)은 통과했는데 case_list 에는 없는 쌍 = 목록 파일이 순위표보다 옛것.
    r = client.get("/graph", params={"ingredient": "metformin", "pt": "Headache"})
    assert r.status_code == 503
    assert r.json()["detail"] == "case_list out of date"
