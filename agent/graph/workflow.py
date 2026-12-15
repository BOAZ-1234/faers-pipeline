"""에이전트 전체 흐름 — 기획서 §2/§3. 신호 클릭 → 보고서. LangGraph StateGraph.

    collect_detail ─▶ decide_route ─┬─ SKIP ───────────────────────────▶ skip ─▶ END
                                    └─ WEAK/INVESTIGATE ─▶ collect_internal
    collect_internal ─┬─ INVESTIGATE+needs_external ─▶ collect_external ─▶ draft
                      └─ 그 외 ──────────────────────────────────────────▶ draft
    draft ─▶ verify ─┬─ 통과 ──────────────────▶ END
                     ├─ 실패 & 1회차 ─▶ draft (재생성)
                     └─ 실패 & 2회차 ─▶ strip ─▶ END   (근거 없는 칸 '자료 부족')

노드는 State(dict) 를 받아 바뀐 키만 돌려준다. 노드 하나 = Langfuse span 하나,
run_dossier 1회 = trace 1개 (agent/tracing.py, 키 없으면 no-op).
draft_fn 기본값은 결정적 Mock 작성기, 실 LLM 은 agent.draft_llm.make_llm_draft.
"""

from __future__ import annotations

import functools
import inspect
from typing import Callable, Optional, TypedDict

from langgraph.graph import END, StateGraph

from agent import tracing
from agent.evaluation.verify_citations import SECTIONS, build_allowed, check_section, verify
from agent.graph.routing import needs_external, route_signal
from agent.schemas.report import Citation, Section, SignalDossier
from agent.schemas.tool_output import ToolOutput
from agent.tools import mock


# 툴 레지스트리 — 실 툴로 교체할 지점. 이름→(ingredient,pt)->ToolOutput
TOOLS: dict[str, Callable[[str, str], ToolOutput]] = {
    "signal_detail": mock.signal_detail,
    "compare_context": mock.compare_context,
    "case_features": mock.case_features,
    "signal_timeline": mock.signal_timeline,
    "check_fda_label": mock.check_fda_label,
    "search_europepmc": mock.search_europepmc,
    "comedication": mock.comedication,
    "check_combination": mock.check_combination,
}

INTERNAL = ("compare_context", "case_features", "signal_timeline", "comedication")
EXTERNAL = ("check_fda_label", "search_europepmc")
MAX_COMEDS = 5  # check_combination 에 넘길 병용약 수(상위 N)
MAX_DRAFTS = 2  # 최초 1회 + 재생성 1회


class State(TypedDict, total=False):
    ingredient: str
    pt: str
    outs: dict[str, ToolOutput]
    route: str
    reason: str
    dossier: SignalDossier
    violations: list[str]
    attempts: int


def _d(out: ToolOutput) -> dict:
    return out.data or {}


def _cite(tool: str, field: str, value) -> Citation:
    return Citation(tool=tool, field=field, value=str(value))


def _call_tools(names, ing: str, pt: str) -> dict[str, ToolOutput]:
    res = {}
    for n in names:
        with tracing.span(f"tool:{n}", input={"ingredient": ing, "pt": pt}) as sp:
            out = TOOLS[n](ing, pt)
            sp.update(output=out.model_dump(mode="json"))
        res[n] = out
    return res


# ---- 노드 -------------------------------------------------------------------
def _collect_detail(st: State) -> State:
    return {"outs": _call_tools(["signal_detail"], st["ingredient"], st["pt"])}


def _route(st: State) -> State:
    route, reason = route_signal(st["outs"]["signal_detail"], st["pt"])
    return {"route": route, "reason": reason}


def _collect_internal(st: State) -> State:
    return {"outs": {**st["outs"], **_call_tools(INTERNAL, st["ingredient"], st["pt"])}}


def comed_set(ingredient: str, outs: dict[str, ToolOutput]) -> list[str]:
    """대상 성분 + ⑧ comedication 상위 병용약 = check_combination 입력 집합. 병용약 자료가 없으면 []."""
    co = outs.get("comedication")
    if not co or co.status != "success":
        return []
    comeds = [c["ingredient"] for c in (co.data or {}).get("top_comeds", [])[:MAX_COMEDS]]
    return [ingredient, *comeds] if comeds else []


def collect_all(ingredient: str, pt: str) -> dict[str, ToolOutput]:
    """그래프가 INVESTIGATE+외부 경로에서 모으는 것과 같은 툴 출력 세트 (스크립트·테스트용)."""
    outs = {n: f(ingredient, pt) for n, f in TOOLS.items() if n != "check_combination"}
    ings = comed_set(ingredient, outs)
    if ings:
        outs["check_combination"] = TOOLS["check_combination"](ings)
    return outs


def _collect_external(st: State) -> State:
    outs = {**st["outs"], **_call_tools(EXTERNAL, st["ingredient"], st["pt"])}
    ings = comed_set(st["ingredient"], outs)
    if ings:  # 성분 집합 입력 툴 — (ingredient, pt) 시그니처가 아니라 따로 호출
        with tracing.span("tool:check_combination", input={"ingredients": ings}) as sp:
            out = TOOLS["check_combination"](ings)
            sp.update(output=out.model_dump(mode="json"))
        outs["check_combination"] = out
    return {"outs": outs}


def _make_draft(draft_fn: Callable):
    # 재생성 때 직전 위반 목록을 넘긴다 — draft_fn 이 feedback 인자를 받을 때만(Mock·테스트용 fn 호환)
    takes_feedback = "feedback" in inspect.signature(draft_fn).parameters

    def _draft(st: State) -> State:
        args = (st["ingredient"], st["pt"], st["outs"], st["route"], st["reason"])
        prev = st.get("violations") or []
        d = draft_fn(*args, feedback=prev) if (takes_feedback and prev) else draft_fn(*args)
        return {"dossier": d, "attempts": st.get("attempts", 0) + 1}
    return _draft


def _verify(st: State) -> State:
    return {"violations": verify(st["dossier"], st["outs"])}


def _strip(st: State) -> State:
    return {"dossier": _strip_unverified(st["dossier"], st["outs"])}


def _skip(st: State) -> State:
    return {"dossier": _skip_dossier(st["ingredient"], st["pt"], st["reason"])}


# ---- 분기 -------------------------------------------------------------------
def _after_route(st: State) -> str:
    return "skip" if st["route"] == "SKIP" else "collect_internal"


def _after_internal(st: State) -> str:
    o = st["outs"]
    if st["route"] == "INVESTIGATE" and needs_external(o["signal_detail"], o["case_features"]):
        return "collect_external"
    return "draft"


def _after_verify(st: State) -> str:
    if not st["violations"]:
        return END
    return "draft" if st["attempts"] < MAX_DRAFTS else "strip"


def _traced(name: str, fn: Callable) -> Callable:
    """노드를 Langfuse span 으로 감싼다(키 없으면 그냥 통과)."""
    @functools.wraps(fn)
    def wrapper(st: State) -> State:
        with tracing.span(name) as sp:
            upd = fn(st)
            sp.update(output={k: v for k, v in upd.items() if k in ("route", "reason", "violations", "attempts")})
            return upd
    return wrapper


def build_graph(draft_fn: Optional[Callable] = None):
    g = StateGraph(State)
    nodes = {
        "collect_detail": _collect_detail,
        "decide_route": _route,
        "collect_internal": _collect_internal,
        "collect_external": _collect_external,
        "draft": _make_draft(draft_fn or _draft_mock),
        "verify": _verify,
        "strip": _strip,
        "skip": _skip,
    }
    for name, fn in nodes.items():
        g.add_node(name, _traced(name, fn))
    g.set_entry_point("collect_detail")
    g.add_edge("collect_detail", "decide_route")
    g.add_conditional_edges("decide_route", _after_route, ["skip", "collect_internal"])
    g.add_conditional_edges("collect_internal", _after_internal, ["collect_external", "draft"])
    g.add_edge("collect_external", "draft")
    g.add_edge("draft", "verify")
    g.add_conditional_edges("verify", _after_verify, ["draft", "strip", END])
    g.add_edge("strip", END)
    g.add_edge("skip", END)
    return g.compile()


_DEFAULT_GRAPH = None


def run_dossier(ingredient: str, pt: str,
                draft_fn: Optional[Callable] = None) -> SignalDossier:
    """신호 하나 → 보고서. draft_fn 을 주면 LLM 작성기로 교체(기본=결정적 Mock)."""
    global _DEFAULT_GRAPH
    if draft_fn is None:
        _DEFAULT_GRAPH = _DEFAULT_GRAPH or build_graph()
        graph = _DEFAULT_GRAPH
    else:
        graph = build_graph(draft_fn)
    with tracing.span(f"dossier: {ingredient} × {pt}",
                      input={"ingredient": ingredient, "pt": pt}) as root:
        final = graph.invoke({"ingredient": ingredient, "pt": pt})
        d: SignalDossier = final["dossier"]
        root.update(output={"verdict": d.verdict, "route": final.get("route"),
                            "attempts": final.get("attempts", 0),
                            "violations": final.get("violations", [])})
    tracing.flush()
    return d


# --------------------------------------------------------------------------
# 결정적 Mock 작성기 — LLM 자리. 툴 출력 값을 그대로 떠서 6항목을 채운다.
# (그래서 인용이 항상 올바름 → verify 통과. 2주차에 LLM 으로 교체.)
# --------------------------------------------------------------------------
def _draft_mock(ingredient: str, pt: str, outs: dict[str, ToolOutput],
                route: str, reason: str) -> SignalDossier:
    sd = _d(outs.get("signal_detail", _empty()))
    cc = _d(outs.get("compare_context", _empty()))
    cf = _d(outs.get("case_features", _empty()))
    tl = _d(outs.get("signal_timeline", _empty()))
    lb = _d(outs.get("check_fda_label", _empty()))
    pm = outs.get("search_europepmc")

    summary = Section(
        body=f"{ingredient} × {pt}: 공동보고 {sd.get('a')}건, IC025 {sd.get('ic025')}, ROR {sd.get('ror')}.",
        cited=[_cite("signal_detail", "a", sd.get("a")),
               _cite("signal_detail", "ic025", sd.get("ic025"))]
              + ([_cite("signal_detail", "ror", sd.get("ror"))] if sd.get("ror") is not None else []),
    )
    lead = tl.get("lead_quarters")
    trend = Section(
        body=f"최초 포착 {tl.get('first_q')}, 추세 {tl.get('trend')}."
             + (f" FDA 조치보다 {lead}분기 먼저 포착(리드타임)." if lead else ""),
        cited=[c for c in [
            _cite("signal_timeline", "first_q", tl.get("first_q")) if tl.get("first_q") else None,
            _cite("signal_timeline", "lead_quarters", lead) if lead else None,
        ] if c],
    )
    comp = Section(
        body=f"이 PT 는 {cc.get('n_drugs')}개 성분에 보고됨. 보고건수 순위 {cc.get('rank')}위.",
        cited=[c for c in [
            _cite("compare_context", "n_drugs", cc.get("n_drugs")) if cc.get("n_drugs") else None,
            _cite("compare_context", "rank", cc.get("rank")) if cc.get("rank") else None,
        ] if c],
    )
    case = Section(
        body=f"사망분율 {cf.get('death_frac')}, dechal {cf.get('dechal_frac')} (집계; 개별 인과 아님).",
        cited=[c for c in [
            _cite("case_features", "death_frac", cf.get("death_frac")) if cf.get("death_frac") is not None else None,
            _cite("case_features", "dechal_frac", cf.get("dechal_frac")) if cf.get("dechal_frac") is not None else None,
        ] if c],
    )
    known_cites = []
    if lb:
        known_cites.append(_cite("check_fda_label", "on_label", lb.get("on_label")))
    if pm and pm.status == "success":
        for h in _d(pm).get("hits", []):
            known_cites.append(_cite("search_europepmc", "pmid", h["pmid"]))
    known = Section(
        body=("라벨 등재됨." if lb.get("on_label") else "라벨 미등재 — 신규 후보.") if lb
             else "외부 조회 생략(약한 신호 또는 조건 미달).",
        cited=known_cites,
    )

    verdict, vreason = _decide(route, sd, lb)
    assessment = Section(body=vreason, cited=[])

    return SignalDossier(
        ingredient=ingredient, pt=pt,
        signal_summary=summary, temporal_trend=trend, comparison_context=comp,
        case_characteristics=case, known_and_literature=known, assessment=assessment,
        verdict=verdict, verdict_reason=vreason, short_circuited=(route == "WEAK"),
    )


def _decide(route: str, sd: dict, lb: dict):
    if route == "WEAK":
        return "weak_signal", "게이트 미달 — 약한 신호로 분류, 추가 조사 보류."
    if lb and lb.get("on_label") is False:
        return "further_review", "통계적으로 두드러지고 라벨 미등재 — 신규 후보로 추가 검토 제안."
    if lb and lb.get("on_label"):
        return "likely_known", "라벨에 이미 등재된 기존 인지 이상반응."
    return "further_review", "유효 신호 — 담당자 추가 검토 제안."


def _skip_dossier(ingredient: str, pt: str, reason: str) -> SignalDossier:
    empty = Section(body=reason)
    return SignalDossier(
        ingredient=ingredient, pt=pt,
        signal_summary=empty, temporal_trend=empty, comparison_context=empty,
        case_characteristics=empty, known_and_literature=empty, assessment=empty,
        verdict="insufficient_evidence", verdict_reason=reason, short_circuited=True,
    )


_UNVERIFIED = "자료 부족 (근거 검증 실패로 내용 제외)"


def _strip_unverified(dossier: SignalDossier, outs) -> SignalDossier:
    """최후수단: 검증 실패한 섹션은 본문까지 통째로 '자료 부족'으로 바꾼다.

    인용만 지우고 본문을 남기면 근거 없는 주장이 그대로 사용자에게 간다(그리고 인용이
    비어 verify 가 통과해 버린다). 한 섹션이라도 버려지면 그 내용을 근거로 했을 수 있는
    종합 평가·판정도 무효로 돌린다.
    """
    allowed = build_allowed(outs)
    dropped = []
    for name in SECTIONS:
        if check_section(name, getattr(dossier, name), allowed):
            setattr(dossier, name, Section(body=_UNVERIFIED))
            dropped.append(name)
    if dropped:
        reason = "근거 검증 실패 항목이 있어 판정 보류: " + ", ".join(dropped)
        dossier.assessment = Section(body=reason)
        dossier.verdict = "insufficient_evidence"
        dossier.verdict_reason = reason
    return dossier


def _empty() -> ToolOutput:
    return ToolOutput(tool="_", status="no_data", caveats=["없음"])
