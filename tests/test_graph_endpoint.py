"""/graph 엔드포인트 테스트 — 작은 가짜 kg_* 샘플로 실제 서빙 앱을 띄워 확인한다."""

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
        "('metformin', 'Headache', 10, 10, 10, 100000, 0.9, 0.5, 1.2, 1.1, 10, 0)"  # 게이트 통과, 25만건 샘플엔 없음
    )
    con.execute(f"COPY s TO '{path.as_posix()}' (FORMAT parquet)")

    drug_case_path = path.with_name("kg_drug_case.parquet")
    case_event_path = path.with_name("kg_case_event.parquet")

    # case1·case2·case3 = acetaminophen×Nausea 중심 쌍의 케이스.
    # case1·case2 는 ibuprofen 을 병용약(C)으로 공유, case1 은 aspirin 도 의심약(SS)으로 같이 적힘.
    con.execute("CREATE TABLE dc(caseid VARCHAR, ingredient VARCHAR, role_cod VARCHAR)")
    con.execute(
        "INSERT INTO dc VALUES "
        "('case1', 'acetaminophen', 'PS'), ('case1', 'aspirin', 'SS'), ('case1', 'ibuprofen', 'C'), "
        "('case2', 'acetaminophen', 'PS'), ('case2', 'ibuprofen', 'C'), "
        "('case3', 'acetaminophen', 'PS')"
    )
    con.execute(f"COPY dc TO '{drug_case_path.as_posix()}' (FORMAT parquet)")

    # case1 은 같은 신고에서 Nausea 외에 Dizziness 도 보고됨 → Nausea 의 관련 반응으로 떠야 함.
    con.execute("CREATE TABLE ce(caseid VARCHAR, pt VARCHAR)")
    con.execute(
        "INSERT INTO ce VALUES "
        "('case1', 'Nausea'), ('case1', 'Dizziness'), "
        "('case2', 'Nausea'), "
        "('case3', 'Nausea')"
    )
    con.execute(f"COPY ce TO '{case_event_path.as_posix()}' (FORMAT parquet)")
    con.close()

    from serving import app as serving_app

    mp = pytest.MonkeyPatch()
    mp.setattr(serving_app, "SOURCE", str(path))
    mp.setattr(serving_app, "RESOLUTION_SOURCE", "")
    mp.setattr(serving_app, "CASE_LIST_SOURCE", "")
    mp.setattr(serving_app, "KG_DRUG_CASE_SOURCE", str(drug_case_path))
    mp.setattr(serving_app, "KG_CASE_EVENT_SOURCE", str(case_event_path))
    mp.setattr(serving_app, "KG_CASE_SOURCE", "")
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


def test_graph_pair_outside_kg_sample_is_404(client):
    # 신호 기준(a>=3, ic025>0)은 통과했는데 25만 건 샘플(kg_*)엔 안 잡히는 쌍.
    r = client.get("/graph", params={"ingredient": "metformin", "pt": "Headache"})
    assert r.status_code == 404
    assert r.json()["detail"] == "pair not in 250k-case sample"
