"""통합 뼈대 스모크 테스트 — 4번(통합) W1 산출물.

Mock 으로 라우팅·조건부 외부·인용검증이 의도대로 도는지. 실 툴 붙기 전 회귀 방지.
"""

from __future__ import annotations

import os

os.environ["AGENT_TRACE"] = "0"  # 테스트는 Langfuse 로 trace 를 보내지 않는다

import pytest

from agent.evaluation.verify_citations import verify
from agent.graph.routing import route_signal
from agent.graph.workflow import TOOLS, collect_all, run_dossier
from agent.schemas.report import Citation, Section, SignalDossier
from agent.tools import mock


def _outs(ing, pt):
    """그래프가 모으는 것과 같은 툴 출력 세트 (check_combination 은 성분 집합 입력)."""
    return collect_all(ing, pt)


def test_strong_novel_signal_routes_investigate_and_verifies():
    ing, pt = "gadodiamide", "Nephrogenic systemic fibrosis"
    r, _ = route_signal(mock.signal_detail(ing, pt), pt)
    assert r == "INVESTIGATE"
    d = run_dossier(ing, pt)
    assert d.verdict == "further_review"      # 라벨 미등재 + 두드러짐
    assert not d.short_circuited
    assert verify(d, _outs(ing, pt)) == []     # 인용 전부 실재


def test_weak_signal_short_circuits_without_external():
    ing, pt = "weakdrug", "Headache"           # a=2, ic025<0
    r, _ = route_signal(mock.signal_detail(ing, pt), pt)
    assert r == "WEAK"
    d = run_dossier(ing, pt)
    assert d.verdict == "weak_signal" and d.short_circuited


def test_non_ae_pt_is_skipped():
    d = run_dossier("somedrug", "Off label use")
    assert d.verdict == "insufficient_evidence" and d.short_circuited


def test_known_label_signal_marked_likely_known():
    d = run_dossier("acetaminophen", "Nausea")
    assert d.verdict == "likely_known"         # on_label=True


def test_verify_catches_hallucinated_value():
    ing, pt = "gadodiamide", "Nephrogenic systemic fibrosis"
    fake = SignalDossier(
        ingredient=ing, pt=pt,
        signal_summary=Section(body="x", cited=[Citation(tool="signal_detail", field="ic025", value="999")]),
        temporal_trend=Section(body=""), comparison_context=Section(body=""),
        case_characteristics=Section(body=""), known_and_literature=Section(body=""),
        assessment=Section(body=""), verdict="further_review", verdict_reason="x",
    )
    v = verify(fake, _outs(ing, pt))
    assert len(v) == 1 and "ic025" in v[0]


def test_real_values_normalize_across_types():
    # bool/float/int 가 보고서에선 문자열로 들어와도 매칭돼야 한다
    ing, pt = "acetaminophen", "Nausea"
    outs = _outs(ing, pt)
    ok = SignalDossier(
        ingredient=ing, pt=pt,
        signal_summary=Section(body="x", cited=[
            Citation(tool="signal_detail", field="a", value="152"),
            Citation(tool="signal_detail", field="ror", value="1.42"),
        ]),
        temporal_trend=Section(body=""), comparison_context=Section(body=""),
        case_characteristics=Section(body=""),
        known_and_literature=Section(body="x", cited=[
            Citation(tool="check_fda_label", field="on_label", value="True")]),
        assessment=Section(body=""), verdict="likely_known", verdict_reason="x",
    )
    assert verify(ok, outs) == []


def _bad_then_good():
    """1회차는 없는 값을 인용(환각), 2회차는 정상 Mock — 재생성 경로 확인용."""
    from agent.graph import workflow as wf
    calls = {"n": 0}

    def draft(ing, pt, outs, route, reason):
        calls["n"] += 1
        d = wf._draft_mock(ing, pt, outs, route, reason)
        if calls["n"] == 1:
            d.signal_summary.cited.append(Citation(tool="signal_detail", field="a", value="99999"))
        return d
    return draft, calls


def test_graph_retries_once_on_citation_failure():
    draft, calls = _bad_then_good()
    ing, pt = "gadodiamide", "Nephrogenic systemic fibrosis"
    d = run_dossier(ing, pt, draft_fn=draft)
    assert calls["n"] == 2
    assert verify(d, _outs(ing, pt)) == []


def test_graph_strips_after_second_failure():
    from agent.graph import workflow as wf
    calls = {"n": 0}

    def always_bad(ing, pt, outs, route, reason):
        calls["n"] += 1
        d = wf._draft_mock(ing, pt, outs, route, reason)
        d.signal_summary.cited.append(Citation(tool="signal_detail", field="a", value="99999"))
        return d

    ing, pt = "gadodiamide", "Nephrogenic systemic fibrosis"
    d = run_dossier(ing, pt, draft_fn=always_bad)
    assert calls["n"] == 2                      # 재생성은 1회까지만
    assert "자료 부족" in d.signal_summary.body
    assert verify(d, _outs(ing, pt)) == []      # 미검증 인용은 제거됨


def test_nested_path_citations_accepted_but_fake_values_rejected():
    from agent.graph import workflow as wf
    ing, pt = "gadodiamide", "Nephrogenic systemic fibrosis"
    outs = _outs(ing, pt)
    d = wf._draft_mock(ing, pt, outs, "INVESTIGATE", "")
    d.temporal_trend.cited += [
        Citation(tool="signal_timeline", field="series[0].a", value="5"),
        Citation(tool="search_europepmc", field="hits.year", value="2007"),
        Citation(tool="search_europepmc", field="year", value="2008"),
    ]
    assert verify(d, outs) == []
    d.temporal_trend.cited.append(Citation(tool="search_europepmc", field="year", value="2099"))
    assert len(verify(d, outs)) == 1


def _gado():
    from agent.graph import workflow as wf
    ing, pt = "gadodiamide", "Nephrogenic systemic fibrosis"
    outs = _outs(ing, pt)
    return wf, ing, pt, outs, wf._draft_mock(ing, pt, outs, "INVESTIGATE", "")


def test_uncited_number_in_body_is_rejected():
    _, _, _, outs, d = _gado()
    d.signal_summary.body += " 전체 99999건."                  # 인용 없이 본문에만 쓴 숫자
    assert any("99999" in v for v in verify(d, outs))


def test_body_number_differs_from_correct_citation_is_rejected():
    _, _, _, outs, d = _gado()
    real = d.signal_summary.cited[1].value                     # ic025 실제 값
    d.signal_summary.body = d.signal_summary.body.replace(f"IC025 {real}", "IC025 9.99")
    assert any("9.99" in v for v in verify(d, outs))


def test_strip_drops_fabricated_claim_and_verdict():
    wf, ing, pt, outs, _ = _gado()

    def always_bad(i, p, o, route, reason):
        d = wf._draft_mock(i, p, o, route, reason)
        d.signal_summary.body = "공동보고 99999건."
        d.signal_summary.cited = [Citation(tool="signal_detail", field="a", value="99999")]
        return d

    d = run_dossier(ing, pt, draft_fn=always_bad)
    assert "99999" not in d.signal_summary.body                # 지어낸 주장은 본문에서도 제거
    assert d.verdict == "insufficient_evidence"                 # 판정도 무효
    assert verify(d, outs) == []


def test_llm_prompt_includes_tool_caveats(monkeypatch):
    import agent.draft_llm as dl
    from agent.schemas.tool_output import ToolOutput
    seen = {}

    class FakeMessages:
        def create(self, **kw):
            seen["prompt"] = kw["messages"][0]["content"]
            raise RuntimeError("stop")

    class FakeClient:
        messages = FakeMessages()

    monkeypatch.setattr(dl.anthropic, "Anthropic", lambda: FakeClient())
    outs = {"case_features": ToolOutput(tool="case_features", status="success",
                                        data={"solo_case_count": 3},
                                        caveats=["solo_case_count is ingredient-wide, not per PT"])}
    with pytest.raises(RuntimeError):
        dl.make_llm_draft("m")("x", "y", outs, "INVESTIGATE", "")
    assert "ingredient-wide, not per PT" in seen["prompt"]


def test_redraft_receives_violation_feedback():
    from agent.graph import workflow as wf
    got = []

    def draft(ing, pt, outs, route, reason, feedback=None):
        got.append(feedback)
        d = wf._draft_mock(ing, pt, outs, route, reason)
        if feedback is None:
            d.signal_summary.body += " 99999건."
        return d

    run_dossier("gadodiamide", "Nephrogenic systemic fibrosis", draft_fn=draft)
    assert got[0] is None and any("99999" in v for v in got[1])


def test_null_field_citable_as_null():
    _, _, _, outs, d = _gado()
    d.case_characteristics.cited.append(Citation(tool="case_features", field="rechal_frac", value="null"))
    assert verify(d, outs) == []


def test_rxnorm_source_type_and_combination_tools():
    from pydantic import ValidationError
    from agent.schemas.tool_output import Source
    assert Source(type="rxnorm", ref="rxcui=123").type == "rxnorm"
    with pytest.raises(ValidationError):
        Source(type="not_a_type", ref="x")           # 허용값 외에는 여전히 거부
    ing, pt = "gadodiamide", "Nephrogenic systemic fibrosis"
    cc = mock.check_combination(["gadodiamide", "epoetin alfa"])
    assert cc.status == "success" and cc.sources[0].type == "rxnorm"
    assert cc.sources[0].ref.startswith("rxcui=")
    assert mock.comedication(ing, pt).sources[0].type == "internal"
    assert mock.check_combination(["epoetin alfa", "GADODIAMIDE"]).status == "success"   # 순서·대소문자 무관
    assert mock.check_combination(["foo", "bar"]).status == "no_data"


def test_combination_values_citable_and_in_flow():
    from agent.graph import workflow as wf
    ing, pt = "gadodiamide", "Nephrogenic systemic fibrosis"
    outs = {n: f(ing, pt) for n, f in TOOLS.items() if n != "check_combination"}
    outs["check_combination"] = mock.check_combination([ing, "epoetin alfa"])
    d = wf._draft_mock(ing, pt, outs, "INVESTIGATE", "")
    d.known_and_literature.cited += [
        Citation(tool="check_combination", field="is_licensed_combination", value="false"),
        Citation(tool="check_combination", field="rxcui", value="mock-0002"),
    ]
    assert verify(d, outs) == []
    # 그래프: comedication 의 상위 병용약으로 집합을 만들어 check_combination 을 부른다
    from agent.graph.workflow import build_graph
    final = build_graph().invoke({"ingredient": ing, "pt": pt})
    assert final["outs"]["check_combination"].status == "success"
    assert verify(final["dossier"], final["outs"]) == []


# ---- PR#88 이수연 리뷰 5건 -------------------------------------------------
def test_review1_fabricated_number_in_verdict_reason_is_caught_and_stripped():
    wf, ing, pt, outs, d = _gado()
    d.verdict_reason = "사망 7777건으로 추가 검토 필요."
    assert any("verdict_reason" in v and "7777" in v for v in verify(d, outs))

    def bad_reason(i, p, o, route, reason):
        x = wf._draft_mock(i, p, o, route, reason)
        x.verdict_reason = "사망 7777건으로 추가 검토 필요."
        return x

    out = run_dossier(ing, pt, draft_fn=bad_reason)
    assert "7777" not in out.verdict_reason
    assert out.verdict == "insufficient_evidence"


@pytest.mark.parametrize("pt,expect", [
    ("Drug use disorder", "INVESTIGATE"),       # 실제 이상반응 — 부분일치로 빠지면 안 됨
    ("Medication error related death", "INVESTIGATE"),
    ("Off label use", "SKIP"),
    ("Off-label use", "SKIP"),
    ("  OFF LABEL USE ", "SKIP"),
])
def test_review2_skip_requires_exact_pt_match(pt, expect):
    detail = mock.signal_detail("gadodiamide", "Nephrogenic systemic fibrosis")  # 유효 신호 통계
    assert route_signal(detail, pt)[0] == expect


@pytest.mark.parametrize("body,ok", [
    ("IC025가 0을 넘는 신호다.", True),            # 비교 문맥 기준값 → 허용
    ("게이트(a ≥ 3)를 통과했다.", True),
    ("사망 1건이 보고됐다.", False),               # 실제 값처럼 쓴 1 → 인용 필요
    ("보고건수 순위 1위다.", False),
    ("사망 0건.", False),
    ("death=1 이다.", False),                       # '=' 는 값 단언
])
def test_review3_zero_one_exempt_only_as_threshold(body, ok):
    _, _, _, outs, d = _gado()
    d.assessment.body = body
    assert (verify(d, outs) == []) is ok


def test_review4_missing_values_render_as_insufficient_not_none():
    from agent.graph import workflow as wf
    ing, pt = "weakdrug", "Headache"
    d = wf._draft_mock(ing, pt, collect_all(ing, pt), "WEAK", "")
    for name in ("signal_summary", "temporal_trend", "comparison_context", "case_characteristics"):
        assert "None" not in getattr(d, name).body, name
    assert "자료 부족" in d.signal_summary.body                # ror 없음


def test_review5_zero_value_is_cited_not_dropped():
    from agent.graph import workflow as wf
    from agent.schemas.tool_output import ToolOutput
    ing, pt = "gadodiamide", "Nephrogenic systemic fibrosis"
    outs = collect_all(ing, pt)
    outs["compare_context"] = ToolOutput(tool="compare_context", status="success",
                                         data={"n_drugs": 0, "rank": 0}, sources=outs["compare_context"].sources)
    outs["signal_timeline"] = ToolOutput(tool="signal_timeline", status="success",
                                         data={"first_q": "2006Q1", "trend": "flat", "lead_quarters": 0},
                                         sources=outs["signal_timeline"].sources)
    d = wf._draft_mock(ing, pt, outs, "INVESTIGATE", "")
    assert {c.field for c in d.comparison_context.cited} == {"n_drugs", "rank"}
    assert "lead_quarters" in {c.field for c in d.temporal_trend.cited}
    assert verify(d, outs) == []


def test_named_timeline_citations_verify_only_the_referenced_quarter():
    from agent.evaluation.verify_citations import build_allowed, check_section
    from agent.schemas.tool_output import ToolOutput

    allowed = build_allowed({"signal_timeline": ToolOutput(
        tool="signal_timeline", status="success",
        data={"series": [
            {"quarter_label": "2012Q4", "a": 19.0, "ic025": 4.5},
            {"quarter_label": "2014Q4", "a": 789.0, "ic025": 9.5},
        ]},
    )})
    section = Section(
        body="2012Q4에 19건, 2014Q4에 789건으로 2012~2014년 사이 증가했다.",
        cited=[
            Citation(tool="signal_timeline", field="series[2012Q4].a", value="19.0"),
            Citation(tool="signal_timeline", field="series[2014Q4].a", value="789"),
        ],
    )
    assert check_section("temporal_trend", section, allowed) == []

    section.cited[1].field = "series[1].a"
    assert check_section("temporal_trend", section, allowed) == []

    section.body = section.body.replace("2012Q4에", "2012Q3에")
    assert any("2012Q3" in v for v in check_section("temporal_trend", section, allowed))

    section.cited[0].value = "789"
    assert any("series[2012Q4].a" in v for v in check_section("temporal_trend", section, allowed))


def test_named_comedication_citations_verify_only_the_referenced_ingredient():
    from agent.evaluation.verify_citations import build_allowed, check_section
    from agent.schemas.tool_output import ToolOutput

    allowed = build_allowed({"comedication": ToolOutput(
        tool="comedication", status="success",
        data={"top_comeds": [
            {"ingredient": "gadopentetate dimeglumine", "co_count": 337, "has_signal": True},
            {"ingredient": "prednisone", "co_count": 10, "has_signal": False},
        ]},
    )})
    section = Section(
        body="gadopentetate dimeglumine과 함께 보고된 건수는 337건이며 prednisone은 신호 기준에 미달했다.",
        cited=[
            Citation(tool="comedication", field="top_comeds[gadopentetate dimeglumine].co_count", value="337"),
            Citation(tool="comedication", field="top_comeds[prednisone].has_signal", value="false"),
        ],
    )
    assert check_section("case_characteristics", section, allowed) == []

    section.cited[1].value = "true"
    assert any("top_comeds[prednisone].has_signal" in v
               for v in check_section("case_characteristics", section, allowed))
