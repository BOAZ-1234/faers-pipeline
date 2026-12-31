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
        "('acetaminophen', 'Odd/event', 2, 2, 2, 100000, 0.5, -1.0, 1.0, 1.0, 2, 0), "  # 게이트 미통과(샘플에도 없음)
        "('acetaminophen', 'Rash', 2, 2, 2, 100000, 0.5, -0.3, 1.0, 1.0, 2, 0), "  # 게이트 미통과(샘플엔 있음)
        "('metformin', 'Headache', 10, 10, 10, 100000, 0.9, 0.5, 1.2, 1.1, 10, 0), "  # 게이트 통과, 25만건 샘플엔 없음
        "('drugT', 'Tie event', 3, 3, 3, 100000, 0.9, 0.5, 1.2, 1.1, 3, 0)"  # 동률 정렬 테스트용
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
        "('case3', 'acetaminophen', 'PS'), "
        # drugT×Tie event: case10/case11/case12 가 중심 쌍. case10 의 병용약 zzzdrug 과
        # case11 의 병용약 aaadrug 은 둘 다 1건씩 공유(동률) — 정렬이 이름순으로 고정되는지 검증용.
        "('case10', 'drugT', 'PS'), ('case10', 'zzzdrug', 'C'), "
        "('case11', 'drugT', 'PS'), ('case11', 'aaadrug', 'C'), "
        "('case12', 'drugT', 'PS')"
    )
    con.execute(f"COPY dc TO '{drug_case_path.as_posix()}' (FORMAT parquet)")

    # case1 은 같은 신고에서 Nausea 외에 Dizziness 도 보고됨 → Nausea 의 관련 반응으로 떠야 함.
    # acetaminophen×Rash: case1 이 Nausea 외에 Rash 도 보고 — 샘플엔 있지만 게이트 미통과(ic025<=0).
    # drugT×Tie event: case10 의 zzzevent 와 case11 의 aaaevent 가 둘 다 1건씩 공유(동률).
    con.execute("CREATE TABLE ce(caseid VARCHAR, pt VARCHAR)")
    con.execute(
        "INSERT INTO ce VALUES "
        "('case1', 'Nausea'), ('case1', 'Dizziness'), ('case1', 'Rash'), "
        "('case2', 'Nausea'), "
        "('case3', 'Nausea'), "
        "('case10', 'Tie event'), ('case10', 'zzzevent'), "
        "('case11', 'Tie event'), ('case11', 'aaaevent'), "
        "('case12', 'Tie event')"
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


def test_graph_ungated_pair_with_kg_sample_data_is_still_404(client):
    # acetaminophen×Rash 는 kg 샘플에 케이스(case1)가 있지만 게이트(a>=3, ic025>0)는 못 넘는다.
    # 예전 코드는 center_rows 가 비어있을 때만 게이트를 검사해서, 샘플에 케이스가 있다는 이유만으로
    # 이런 쌍도 200 으로 signal 엣지가 나갔다(리뷰로 발견) — 게이트를 먼저 봐야 한다.
    r = client.get("/graph", params={"ingredient": "acetaminophen", "pt": "Rash"})
    assert r.status_code == 404
    assert r.json()["detail"] == "pair below gate"


def test_graph_ties_break_by_name_not_hash_order(client):
    # zzzdrug·aaadrug 둘 다 drugT×Tie event 와 1건씩만 공유 — 동률이다. set 순회 순서로 정렬하면
    # 파이썬 해시 시드에 따라 서버를 재시작할 때마다 남는 쪽이 바뀐다(리뷰로 발견). 이름을 2차
    # 정렬키로 둬 limit 로 잘릴 때 항상 같은 노드(알파벳상 앞선 aaadrug/aaaevent)가 남아야 한다.
    body = client.get(
        "/graph", params={"ingredient": "drugT", "pt": "Tie event", "limit": 1}
    ).json()
    comeds = [e for e in body["edges"] if e["kind"] == "comedication"]
    assert [e["target"] for e in comeds] == ["ing::aaadrug"]
    co_rx = [e for e in body["edges"] if e["kind"] == "co_reaction"]
    assert [e["target"] for e in co_rx] == ["pt::aaaevent"]
