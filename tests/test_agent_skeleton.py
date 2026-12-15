"""통합 뼈대 스모크 테스트 — 4번(통합) W1 산출물.

Mock 으로 라우팅·조건부 외부·인용검증이 의도대로 도는지. 실 툴 붙기 전 회귀 방지.
"""

from __future__ import annotations

import os

os.environ["AGENT_TRACE"] = "0"  # 테스트는 Langfuse 로 trace 를 보내지 않는다

import pytest

from agent.evaluation.verify_citations import verify
from agent.graph.routing import route_signal
from agent.graph.workflow import TOOLS, run_dossier
from agent.schemas.report import Citation, Section, SignalDossier
from agent.tools import mock


def _outs(ing, pt):
    return {n: f(ing, pt) for n, f in TOOLS.items()}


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
