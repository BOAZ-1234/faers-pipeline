"""에이전트 외부 근거 툴(⑤ check_fda_label·search_europepmc) 테스트.

실제 외부 API 를 치지 않고 httpx.MockTransport 로 openFDA·Europe PMC 응답을 흉내 낸다.
내부 툴 테스트(test_agent_internal_tools.py)의 실패-모드 규약을 외부 툴에도 그대로 건다.
"""

from __future__ import annotations

import httpx
import pytest

from agent.schemas.tool_output import ToolOutput
from agent.tools.check_fda_label import check_fda_label
from agent.tools.search_europepmc import search_europepmc


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler), base_url="http://api")


# ---------- openFDA 응답 흉내 ----------

def _label(adverse="Nausea, headache and dizziness were reported.",
           effective_time="20240115",
           indication="For the relief of mild pain.",
           pharm_class=("Nonsteroidal Anti-inflammatory Drug [EPC]",)):
    results = [{
        "adverse_reactions": [adverse],
        "effective_time": effective_time,
        "indications_and_usage": [indication],
        "openfda": {"pharm_class_epc": list(pharm_class)},
    }]
    return lambda r: httpx.Response(200, json={"results": results})


def _openfda_not_found(r):
    return httpx.Response(404, json={"error": {"code": "NOT_FOUND", "message": "No matches found!"}})


def test_check_fda_label_on_label_true_when_pt_present():
    out = check_fda_label("ibuprofen", "Nausea", _client(_label()))
    assert out.status == "success"
    assert out.data["on_label"] is True
    assert out.data["effective_time"] == "20240115"
    assert out.data["pharm_class"] == ["Nonsteroidal Anti-inflammatory Drug [EPC]"]
    assert out.sources[0].type == "openfda_label"
    assert "effective_time=20240115" in out.sources[0].ref


def test_check_fda_label_on_label_false_when_pt_absent():
    out = check_fda_label("ibuprofen", "Nephrogenic systemic fibrosis", _client(_label()))
    assert out.status == "success"
    assert out.data["on_label"] is False
    assert any("미등재" in c for c in out.caveats)


def test_check_fda_label_matches_case_insensitively():
    out = check_fda_label("ibuprofen", "NAUSEA", _client(_label(adverse="Common: nausea.")))
    assert out.data["on_label"] is True


def _openfda(labels):
    """검색 조건·정렬·건수를 실제로 적용하는 가짜 openFDA."""
    def h(r):
        found = [x for x in labels
                 if "_exists_:adverse_reactions" not in r.url.params["search"] or "adverse_reactions" in x]
        if r.url.params.get("sort") == "effective_time:desc":
            found = sorted(found, key=lambda x: x["effective_time"], reverse=True)
        return httpx.Response(200, json={"results": found[:int(r.url.params["limit"])]}) if found \
            else _openfda_not_found(r)
    return _client(h)


OTC = {"effective_time": "20260101", "warnings": ["Stop use if stomach pain occurs."]}


def test_check_fda_label_picks_latest_label_with_adverse_reactions():
    old = {"effective_time": "20100101", "adverse_reactions": ["Rash."]}
    new = {"effective_time": "20250101", "adverse_reactions": ["Nausea."]}
    out = check_fda_label("ibuprofen", "Nausea", _openfda([OTC, old, new]))
    assert out.data["on_label"] is True and out.data["effective_time"] == "20250101"


@pytest.mark.parametrize("section", ["boxed_warning", "warnings_and_cautions", "warnings"])
def test_check_fda_label_searches_warning_sections(section):
    label = {"effective_time": "20250101", "adverse_reactions": ["Nausea."], section: ["Tendon rupture."]}
    out = check_fda_label("ciprofloxacin", "Tendon rupture", _openfda([label]))
    assert out.data["on_label"] is True and out.data["matched_section"] == section
    assert any(section in c for c in out.caveats)


def test_check_fda_label_without_adverse_section_is_unknown_not_false():
    out = check_fda_label("docusate", "Nausea", _openfda([OTC]))
    assert out.status == "success" and out.data["on_label"] is None
    assert any("확인 불가" in c for c in out.caveats)
    assert check_fda_label("docusate", "Stomach pain", _openfda([OTC])).data["on_label"] is True


def test_check_fda_label_truncates_long_indication():
    out = check_fda_label("ibuprofen", "Nausea", _client(_label(indication="x" * 900)))
    assert out.data["indication"].endswith("…")
    assert len(out.data["indication"]) <= 501


def test_check_fda_label_not_found_is_no_data():
    out = check_fda_label("no-such-drug", "Nausea", _client(_openfda_not_found))
    assert out.status == "no_data"
    assert out.data is None and out.caveats
    assert "error" not in out.model_dump()


def test_check_fda_label_empty_results_is_no_data():
    out = check_fda_label("ibuprofen", "Nausea",
                          _client(lambda r: httpx.Response(200, json={"results": []})))
    assert out.status == "no_data"


# ---------- Europe PMC 응답 흉내 ----------

def _epmc(results, hit_count=None):
    hit_count = len(results) if hit_count is None else hit_count
    return lambda r: httpx.Response(200, json={
        "hitCount": hit_count,
        "resultList": {"result": results},
    })


def test_search_europepmc_returns_medline_articles():
    results = [
        {"source": "MED", "pmid": "12345678", "title": "Ibuprofen and nausea", "pubYear": "2021"},
        {"source": "PPR", "pmid": "99999999", "title": "A preprint", "pubYear": "2022"},
        {"source": "MED", "pmid": "22222222", "title": "Another study", "pubYear": "2019"},
    ]
    out = search_europepmc("ibuprofen", "Nausea", _client(_epmc(results, hit_count=57)))
    assert out.status == "success"
    assert out.data["hit_count"] == 57
    # preprint(PPR)는 빠지고 MED 만 남는다
    assert [a["pmid"] for a in out.data["hits"]] == ["12345678", "22222222"]
    assert [s.ref for s in out.sources] == ["PMID:12345678", "PMID:22222222"]
    assert all(s.type == "europepmc" for s in out.sources)


def test_search_europepmc_respects_limit():
    results = [{"source": "MED", "pmid": str(i), "title": f"t{i}", "pubYear": "2020"}
               for i in range(10)]
    out = search_europepmc("drug", "pt", _client(_epmc(results)), limit=3)
    assert len(out.data["hits"]) == 3


def test_search_europepmc_zero_hits_is_no_data():
    out = search_europepmc("drug", "pt", _client(_epmc([], hit_count=0)))
    assert out.status == "no_data"
    assert out.data is None and out.caveats


def test_search_europepmc_only_non_med_is_no_data():
    results = [{"source": "PPR", "pmid": "1", "title": "preprint", "pubYear": "2020"}]
    out = search_europepmc("drug", "pt", _client(_epmc(results, hit_count=1)))
    assert out.status == "no_data"


# ---------- 공통 실패-모드 규약 ----------

def _refuse(r):
    raise httpx.ConnectError("refused")


EXTERNAL_TOOLS = [check_fda_label, search_europepmc]


@pytest.mark.parametrize("tool", EXTERNAL_TOOLS)
@pytest.mark.parametrize("handler", [
    lambda r: httpx.Response(503, text="upstream down"),
    lambda r: httpx.Response(500, json={"x": 1}),
    _refuse,
    lambda r: httpx.Response(200, text="<html>"),   # 200 인데 JSON 아님
    lambda r: httpx.Response(200, json=[]),          # 200 인데 형식 다름
])
def test_external_failure_is_error_not_no_data(tool, handler):
    dumped = tool("ibuprofen", "Nausea", _client(handler)).model_dump()
    assert dumped["status"] == "error"
    assert dumped["data"] is None and dumped["caveats"] == [] and dumped["error"]


@pytest.mark.parametrize("tool", EXTERNAL_TOOLS)
def test_external_success_has_exactly_contract_fields(tool):
    handler = _label() if tool is check_fda_label else _epmc(
        [{"source": "MED", "pmid": "1", "title": "t", "pubYear": "2020"}])
    dumped = tool("ibuprofen", "Nausea", _client(handler)).model_dump()
    assert set(dumped) == {"tool", "status", "data", "sources", "caveats"}
    assert dumped["tool"] == tool.__name__
    assert [set(s) for s in dumped["sources"]] == [{"type", "ref"}] * len(dumped["sources"])


def test_external_outputs_validate_as_envelope():
    # 둘 다 §6 봉투로 되돌려 파싱되는지(통합 쪽이 다시 검증할 때 깨지지 않게)
    out = check_fda_label("ibuprofen", "Nausea", _client(_label()))
    assert ToolOutput(**out.model_dump()).status == "success"
