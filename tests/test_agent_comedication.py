"""⑧ comedication 테스트 — 작은 가짜 순위표+comeds 로 실제 서빙 앱을 띄워 확인한다."""

from __future__ import annotations

import httpx
import pytest

duckdb = pytest.importorskip("duckdb")
testclient = pytest.importorskip("fastapi.testclient")

from agent import config  # noqa: E402
from agent.tools.comedication import comedication  # noqa: E402


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    d = tmp_path_factory.mktemp("serving")
    sig, com = d / "signals.parquet", d / "comeds.parquet"
    con = duckdb.connect()
    # 순위표: gadodiamide×NSF(집계 있음), lonely×Gate(게이트 통과하나 집계 없음)
    con.execute("CREATE TABLE s(ingredient VARCHAR, pt VARCHAR, a INT, ic025 DOUBLE)")
    con.execute("INSERT INTO s VALUES ('gadodiamide','NSF',879,10.0),('lonely','Gate',50,1.0)")
    con.execute(f"COPY s TO '{sig.as_posix()}' (FORMAT parquet)")
    # comeds: gadodiamide×NSF 의 병용약 3종(co_count 내림차순 아님 — 정렬 확인용으로 섞어 둠)
    con.execute(
        "CREATE TABLE c(ingredient VARCHAR, pt VARCHAR, a INT, co_ingredient VARCHAR, "
        "co_count BIGINT, share DOUBLE, containment DOUBLE, co_total_cases BIGINT, "
        "has_signal BOOLEAN, co_ic025 DOUBLE, co_a INT)")
    con.execute(
        "INSERT INTO c VALUES "
        "('gadodiamide','NSF',879,'gadopentetate dimeglumine',337,0.383,0.25,1348,true,9.43,465),"
        "('gadodiamide','NSF',879,'prednisone',100,0.114,0.0001,900000,false,NULL,NULL),"
        "('gadodiamide','NSF',879,'combo-salt',200,0.228,0.95,210,true,5.0,210)")
    con.execute(f"COPY c TO '{com.as_posix()}' (FORMAT parquet)")
    con.close()

    from serving import app as serving_app
    mp = pytest.MonkeyPatch()
    mp.setattr(serving_app, "SOURCE", str(sig))
    mp.setattr(serving_app, "COMEDS_SOURCE", str(com))
    mp.setattr(serving_app, "RESOLUTION_SOURCE", "")
    mp.setattr(serving_app, "KFDA_SOURCE", str(d / "nope.csv"))
    mp.setattr(serving_app, "CASE_LIST_SOURCE", str(d / "nope.parquet"))
    mp.setattr(serving_app, "REACTION_KOR_SOURCE", "")
    mp.setattr(serving_app, "COREPORT_SOURCE", "")
    with testclient.TestClient(serving_app.app) as c:
        yield c
    mp.undo()


def test_comedication_returns_sorted_comeds(client):
    out = comedication("gadodiamide", "NSF", client)
    assert out.status == "success"
    assert out.data["a"] == 879
    names = [c["ingredient"] for c in out.data["top_comeds"]]
    assert names == ["gadopentetate dimeglumine", "combo-salt", "prednisone"]  # co_count desc
    top = out.data["top_comeds"][0]
    assert top["share"] == 0.383 and top["has_signal"] is True and top["co_a"] == 465
    assert out.sources[0].type == "internal"
    assert out.sources[0].ref == f"run_id={config.RUN_ID} / entity_id=gadodiamide+pt=NSF"


def test_comedication_null_signal_fields_pass_through(client):
    out = comedication("gadodiamide", "NSF", client)
    pred = next(c for c in out.data["top_comeds"] if c["ingredient"] == "prednisone")
    assert pred["has_signal"] is False
    assert pred["co_ic025"] is None and pred["co_a"] is None


def test_comedication_high_containment_warns_combination(client):
    out = comedication("gadodiamide", "NSF", client)
    assert any("check_combination" in c for c in out.caveats)  # combo-salt containment 0.95


def test_comedication_n_limits_rows(client):
    out = comedication("gadodiamide", "NSF", client, n=1)
    assert len(out.data["top_comeds"]) == 1
    assert out.data["top_comeds"][0]["ingredient"] == "gadopentetate dimeglumine"


def test_comedication_gate_pair_without_aggregate_is_no_data(client):
    out = comedication("lonely", "Gate", client)
    assert out.status == "no_data"
    assert "사전집계에 없는" in out.caveats[0]
    assert "error" not in out.model_dump()


def test_comedication_unknown_pair_is_no_data(client):
    out = comedication("no-such-drug", "Nausea", client)
    assert out.status == "no_data"
    assert "순위표에 없는" in out.caveats[0]


def test_comedication_contract_fields(client):
    dumped = comedication("gadodiamide", "NSF", client).model_dump()
    assert set(dumped) == {"tool", "status", "data", "sources", "caveats"}
    assert dumped["tool"] == "comedication"
    assert [set(s) for s in dumped["sources"]] == [{"type", "ref"}]


def _failing(handler):
    return httpx.Client(transport=httpx.MockTransport(handler), base_url="http://api")


@pytest.mark.parametrize("handler", [
    lambda r: httpx.Response(503, json={"detail": "store not ready"}),
    lambda r: httpx.Response(404, json={"detail": "Not Found"}),   # 경로 없음 = 배포 어긋남
    lambda r: httpx.Response(200, text="<html>"),
    lambda r: httpx.Response(200, json={"a": 1}),                  # comeds 키 누락
])
def test_comedication_api_failure_is_error(handler):
    dumped = comedication("gadodiamide", "NSF", _failing(handler)).model_dump()
    assert dumped["status"] == "error"
    assert dumped["data"] is None and dumped["caveats"] == [] and dumped["error"]
