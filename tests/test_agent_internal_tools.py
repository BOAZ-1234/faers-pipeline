"""에이전트 내부 데이터 툴(①③④⑥⑦) 테스트 — 작은 가짜 순위표로 실제 서빙 앱을 띄워 확인한다."""

from __future__ import annotations

import httpx
import pytest
from pydantic import ValidationError

duckdb = pytest.importorskip("duckdb")
testclient = pytest.importorskip("fastapi.testclient")

from agent import config  # noqa: E402
from agent.schemas.tool_output import ToolOutput  # noqa: E402
from agent.tools.case_features import case_features  # noqa: E402
from agent.tools.case_list import case_list  # noqa: E402
from agent.tools.compare_context import compare_context  # noqa: E402
from agent.tools.drug_profile import drug_profile as _drug_profile  # noqa: E402
from agent.tools.signal_detail import signal_detail  # noqa: E402


def drug_profile(ingredient, pt, client):  # pt 가 필요 없는 툴이지만 공통 규약 테스트를 같이 돌리려고 맞춘다
    return _drug_profile(ingredient, client)


TOOLS = [signal_detail, compare_context, case_features, case_list, drug_profile]
N_COMMON = 600  # 서빙 목록 API 의 limit(500)보다 많게 — 잘리지 않고 세는지 본다


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    path = tmp_path_factory.mktemp("serving") / "signals.parquet"
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE s(ingredient VARCHAR, pt VARCHAR, a INT, a_plus_b INT, a_plus_c INT, n INT, "
        "ic DOUBLE, ic025 DOUBLE, ror DOUBLE, prr DOUBLE, solo_case_count INT, combo_case_count INT, "
        "score_c2 DOUBLE, rank_c2 INT, death_frac DOUBLE, dechal_frac DOUBLE, recency DOUBLE)"
    )
    # 흔한 PT: drug1 이 a 최다(600), drug600 이 최소(1). ic025 는 반대로 drug600 이 최고.
    con.execute(
        "INSERT INTO s SELECT 'drug'||i, 'Nausea', 601-i, 1000, 5000, 100000, 1.0, i/100.0 - 3, "
        "1.5, 1.4, 900, 100, 0.5, i, 0.1, 0.2, 0.3 FROM range(1, ?) t(i)", [N_COMMON + 1])
    # 드문 쌍: ROR 발산, 게이트 미통과라 순위·피처 없음
    con.execute(
        "INSERT INTO s VALUES ('rare', 'Odd/event', 2, 2, 2, 100000, 0.5, -1.0, 'inf', 'inf', "
        "2, 0, NULL, NULL, NULL, NULL, NULL)")
    con.execute(f"COPY s TO '{path.as_posix()}' (FORMAT parquet)")
    # 개별 신고: drug400×Nausea 는 전체 201건 중 120건을 넣어 둔다(API 는 100건까지만)
    cases_path = path.with_name("case_list.parquet")
    con.execute(
        "COPY (SELECT 'drug400' AS ingredient, 'Nausea' AS pt, 201 AS total_cases, "
        "  (1000+i)::VARCHAR AS caseid, strftime(DATE '2024-01-01' + i::INT, '%Y-%m-%d') AS report_dt, "
        "  '2023Q4' AS event_q, 61.5 AS age, 'F' AS sex, 'KR' AS country, 'PS' AS role, "
        "  ['HO'] AS outcomes, ['ibuprofen'] AS other_suspects, 1 AS n_other_suspects, "
        "  []::VARCHAR[] AS comeds, 0 AS n_comeds FROM range(120) t(i)) "
        f"TO '{cases_path.as_posix()}' (FORMAT parquet)")
    con.close()
    kfda_path = path.with_name("kfda.csv")
    kfda_path.write_text(
        "raw_drug_name,resolved_ingredient_set\n"
        "복합정10/5밀리그램,drug1 calcium|drug2|drug1\n복합정20/5밀리그램,drug1 calcium|drug2|drug1\n"
        "복합정40/5밀리그램,drug1 calcium|drug2|drug1\n"
        "원조정5밀리그람(드럭원칼슘),Drug1 Calcium|Drug1\n원조정10밀리그람(드럭원칼슘),Drug1 Calcium|Drug1\n"
        "가정(드럭원),Drug1|Drug1\n드럭정(수출용),drug1\n"
        "나눔정,a/b acid\n", encoding="utf-8")

    from serving import app as serving_app

    mp = pytest.MonkeyPatch()
    mp.setattr(serving_app, "SOURCE", str(path))
    mp.setattr(serving_app, "RESOLUTION_SOURCE", "")
    mp.setattr(serving_app, "CASE_LIST_SOURCE", str(cases_path))
    mp.setattr(serving_app, "KFDA_SOURCE", str(kfda_path))
    with testclient.TestClient(serving_app.app) as c:
        yield c
    mp.undo()


def test_signal_detail_matches_pair_api(client):
    out = signal_detail("drug1", "Nausea", client)
    row = client.get("/pair", params={"ingredient": "drug1", "pt": "Nausea"}).json()
    assert out.status == "success"
    assert out.data == {k: row[k] for k in out.data}
    assert out.data["a"] == 600
    assert out.sources[0].ref == f"run_id={config.RUN_ID} / entity_id=drug1+pt=Nausea"


def test_divergent_ror_is_null_with_reason(client):
    out = signal_detail("rare", "Odd/event", client)
    assert out.data["ror"] is None and out.data["prr"] is None
    assert any("ROR" in c for c in out.caveats)


def test_compare_context_counts_past_list_limit(client):
    out = compare_context("drug100", "Nausea", client)
    assert out.data == {
        "n_drugs": N_COMMON,
        "n_signal_drugs": 298,  # ic025>0 은 i>300, a>=3 은 i<=598
        "rank": 100,
        "pct": 16.67,
        "rank_ic025": 501,
    }


def test_case_features_marks_missing_values(client):
    out = case_features("drug1", "Nausea", client)
    assert (out.data["death_frac"], out.data["dechal_frac"]) == (0.1, 0.2)
    assert out.data["rechal_frac"] is None
    assert out.caveats[0] == "자료 부족: rechal_frac"
    assert any("성분 전체" in c for c in out.caveats)


def test_case_list_returns_recent_cases_with_total(client):
    out = case_list("drug400", "Nausea", client)
    assert out.data["total_cases"] == 201 == signal_detail("drug400", "Nausea", client).data["a"]
    assert len(out.data["cases"]) == 100
    assert out.data["cases"][0]["caseid"] == "1119"  # 최근 접수가 먼저
    assert "201건 중 최근 접수 100건" in out.caveats[0]
    assert len(case_list("drug400", "Nausea", client, limit=5).data["cases"]) == 5


def test_case_list_distinguishes_below_gate_and_stale_file(client):
    below = case_list("rare", "Odd/event", client)
    assert below.status == "no_data" and "신호 기준" in below.caveats[0]
    assert case_list("drug401", "Nausea", client).status == "error"  # 통과한 쌍인데 목록에 없음


def test_drug_profile_prefers_single_ingredient_domestic(client):
    out = _drug_profile("drug1", client)
    # 염 이름이 같이 적힌 단일제(원조정)는 복합제가 아니다. 함량만 다른 제품은 한 이름으로 묶인다.
    assert out.data["kr_products"] == ["원조정", "가정", "드럭정", "복합정"]
    assert out.data["n_kr_products"] == 7
    assert out.data["indication"] is None and out.data["drug_class"] is None
    assert out.sources[0].type == "kfda"


def test_drug_profile_handles_slash_in_name(client):
    assert _drug_profile("a/b acid", client).data["kr_products"] == ["나눔정"]


@pytest.mark.parametrize("tool", TOOLS)
def test_unknown_pair_is_no_data(client, tool):
    dumped = tool("no-such-drug", "Nausea", client).model_dump()
    assert dumped["status"] == "no_data"
    assert dumped["data"] is None and dumped["caveats"]
    assert "error" not in dumped


@pytest.mark.parametrize("tool", TOOLS)
def test_success_has_exactly_the_contract_fields(client, tool):
    dumped = tool("drug400" if tool is case_list else "drug1", "Nausea", client).model_dump()
    assert set(dumped) == {"tool", "status", "data", "sources", "caveats"}
    assert dumped["tool"] == tool.__name__
    assert [set(s) for s in dumped["sources"]] == [{"type", "ref"}]


def _failing(handler):
    return httpx.Client(transport=httpx.MockTransport(handler), base_url="http://api")


def _refuse(request):
    raise httpx.ConnectError("refused")


@pytest.mark.parametrize("handler", [
    lambda r: httpx.Response(503, json={"detail": "store not ready"}),
    lambda r: httpx.Response(404, json={"detail": "Not Found"}),  # 경로 자체가 없음 = 배포 어긋남
    _refuse,
    # 200 인데 내용이 깨진 경우도 예외가 새면 안 된다
    lambda r: httpx.Response(200, text="<html>"),
    lambda r: httpx.Response(200, json=[]),
    lambda r: httpx.Response(200, json={}),
])
@pytest.mark.parametrize("tool", TOOLS)
def test_api_failure_is_error_not_no_data(tool, handler):
    dumped = tool("drug1", "Nausea", _failing(handler)).model_dump()
    assert dumped["status"] == "error"
    assert dumped["data"] is None and dumped["caveats"] == [] and dumped["error"]


@pytest.mark.parametrize("bad", [
    {"status": "success"},
    {"status": "no_data"},
    {"status": "no_data", "caveats": ["x"], "data": {}},
    {"status": "error"},
    {"status": "error", "error": "x", "caveats": ["y"]},
    {"status": "partial", "data": {}},
    {"status": "success", "data": {}, "sources": [{"type": "pubmed", "ref": "1"}]},
])
def test_envelope_rejects_contract_violations(bad):
    with pytest.raises(ValidationError):
        ToolOutput(tool="t", **bad)


def test_dossier_uses_live_pair_and_preserves_external_source(client, monkeypatch):
    from agent.schemas.tool_output import Source, no_data
    from serving import dossier

    calls = []

    def label(ingredient, pt):
        calls.append((ingredient, pt))
        return ToolOutput(
            tool="check_fda_label", status="success",
            data={"on_label": None},
            sources=[Source(type="openfda_label", ref="effective_time=20240115")],
        )

    monkeypatch.delenv("FAERS_DOSSIER_MODEL", raising=False)
    monkeypatch.setattr(dossier, "check_fda_label", label)
    monkeypatch.setattr(dossier, "search_europepmc", lambda *_: no_data("search_europepmc", "no matches"))
    target = {"ingredient": "drug400", "pt": "Nausea"}
    response = client.post("/dossier", json=target)

    assert response.status_code == 200
    result = response.json()
    assert result["route"] == "INVESTIGATE"
    assert result["writer"] == "template"
    evidence = result["evidence"]
    assert evidence["signal_detail"]["status"] == "success"
    assert evidence["check_fda_label"]["sources"][0]["type"] == "openfda_label"
    assert evidence["search_europepmc"]["status"] == "no_data"
    assert evidence["signal_timeline"]["status"] == "error"
    report = result["report"]
    assert report["verdict"] == "further_review"
    assert "자료 부족" in report["known_and_literature"]["body"]
    a = client.get("/pair", params=target).json()["a"]
    assert {"tool": "signal_detail", "field": "a", "value": str(a)} in report["signal_summary"]["cited"]
    assert calls == [("drug400", "Nausea")]


@pytest.mark.parametrize(("pt", "route"), [("Odd/event", "WEAK"), ("Product storage issue", "SKIP")])
def test_dossier_short_circuits_without_external_tools_or_model(client, monkeypatch, pt, route):
    from serving import dossier

    def unexpected(*args, **kwargs):
        pytest.fail("additional investigation was called before passing the gate")

    monkeypatch.setenv("FAERS_DOSSIER_MODEL", "test-model")
    for name in ("make_llm_draft", "check_fda_label", "search_europepmc", "signal_timeline", "comedication"):
        monkeypatch.setattr(dossier, name, unexpected)
    response = client.post("/dossier", json={"ingredient": "rare", "pt": pt})

    assert response.status_code == 200
    result = response.json()
    assert result["route"] == route
    assert result["report"]["short_circuited"]
    assert set(result["evidence"]) == {"signal_detail"}


def test_dossier_strips_unverified_model_claims(client, monkeypatch):
    from agent.graph.workflow import draft_from_evidence
    from agent.schemas.tool_output import no_data
    from serving import dossier

    attempts = []

    def model(*args, **kwargs):
        def draft(ingredient, pt, outs, route, reason, feedback):
            attempts.append(feedback)
            report = draft_from_evidence(ingredient, pt, outs, route, reason)
            report.signal_summary.body = "공동보고 99999건"
            report.disclaimer = "generated"
            return report
        return draft

    monkeypatch.setenv("FAERS_DOSSIER_MODEL", "test-model")
    monkeypatch.setattr(dossier, "make_llm_draft", model)
    monkeypatch.setattr(dossier, "check_fda_label", lambda *_: no_data("check_fda_label", "no label"))
    monkeypatch.setattr(dossier, "search_europepmc", lambda *_: no_data("search_europepmc", "no matches"))
    response = client.post("/dossier", json={"ingredient": "drug400", "pt": "Nausea"})

    assert response.status_code == 200
    report = response.json()["report"]
    assert len(attempts) == 2 and "99999" in str(attempts[1])
    assert report["verdict"] == "insufficient_evidence"
    assert "99999" not in response.text and "generated" not in report["disclaimer"]
