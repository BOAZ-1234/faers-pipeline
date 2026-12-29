"""에이전트 전체 흐름 — 기획서 §2/§3. 신호 클릭 → 보고서. LangGraph StateGraph.

    collect_detail ─▶ decide_route ─┬─ SKIP ───────────────────────────▶ skip ─▶ END
                                    ├─ WEAK ───────────────────────────▶ draft
                                    └─ INVESTIGATE ────▶ collect_internal
    collect_internal ─┬─ INVESTIGATE+needs_external ─▶ collect_external ─▶ draft
                      └─ 그 외 ──────────────────────────────────────────▶ draft
    draft ─▶ verify ─┬─ 통과 ──────────────────▶ END
                     ├─ 실패 & 1회차 ─▶ draft (재생성)
                     └─ 실패 & 2회차 ─▶ strip ─▶ END   (근거 없는 칸 '자료 부족')

노드는 State(dict) 를 받아 바뀐 키만 돌려준다. 노드 하나 = Langfuse span 하나,
run_dossier 1회 = trace 1개 (agent/tracing.py, 키 없으면 no-op).
draft_fn 기본값은 근거 템플릿 작성기, 실 LLM 은 agent.draft_llm.make_llm_draft.
"""

from __future__ import annotations

import functools
import inspect
from typing import Callable, Mapping, Optional, TypedDict

from langgraph.graph import END, StateGraph

from agent import tracing
from agent.evaluation.verify_citations import (SECTIONS, build_allowed, check_section,
                                               check_verdict_reason, verify)
from agent.graph.routing import needs_external, route_signal
from agent.schemas.report import Citation, Section, SignalDossier
from agent.schemas.tool_output import ToolOutput
from agent.tools import mock


ToolRegistry = Mapping[str, Callable[..., ToolOutput]]

# run_mock 및 기존 평가 스크립트에서 사용하는 샘플 툴.
TOOLS: ToolRegistry = {
    "signal_detail": mock.signal_detail,
    "compare_context": mock.compare_context,
    "case_features": mock.case_features,
    "signal_timeline": mock.signal_timeline,
    "check_fda_label": mock.check_fda_label,
    "search_europepmc": mock.search_europepmc,
    "comedication": mock.comedication,
    "check_combination": mock.check_combination,
}

INTERNAL = ("compare_context", "case_features", "signal_timeline", "comedication", "drug_profile")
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


def _call_tools(tools: ToolRegistry, names, ing: str, pt: str) -> dict[str, ToolOutput]:
    res = {}
    for n in names:
        with tracing.span(f"tool:{n}", input={"ingredient": ing, "pt": pt}) as sp:
            out = tools[n](ing, pt)
            sp.update(output=out.model_dump(mode="json"))
        res[n] = out
    return res


# ---- 노드 -------------------------------------------------------------------
def _collect_detail(st: State, tools: ToolRegistry) -> State:
    return {"outs": _call_tools(tools, ["signal_detail"], st["ingredient"], st["pt"])}


def _route(st: State) -> State:
    route, reason = route_signal(st["outs"]["signal_detail"], st["pt"])
    return {"route": route, "reason": reason}


def _collect_internal(st: State, tools: ToolRegistry) -> State:
    names = [name for name in INTERNAL if name in tools]
    return {"outs": {**st["outs"], **_call_tools(tools, names, st["ingredient"], st["pt"])}}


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


def _collect_external(st: State, tools: ToolRegistry) -> State:
    outs = {**st["outs"], **_call_tools(tools, EXTERNAL, st["ingredient"], st["pt"])}
    ings = comed_set(st["ingredient"], outs)
    if ings:  # 성분 집합 입력 툴 — (ingredient, pt) 시그니처가 아니라 따로 호출
        with tracing.span("tool:check_combination", input={"ingredients": ings}) as sp:
            out = tools["check_combination"](ings)
            sp.update(output=out.model_dump(mode="json"))
        outs["check_combination"] = out

    # 같은 PT에 신호가 있는 최상위 병용약도 확인한다. 도구 키에 성분을 넣어 근거를 구분한다.
    comeds = _d(outs.get("comedication", _empty())).get("top_comeds", [])
    candidate = next((c["ingredient"] for c in comeds if c.get("has_signal")), None)
    if candidate:
        for name, result in _call_tools(tools, EXTERNAL, candidate, st["pt"]).items():
            outs[f"{name}:{candidate}"] = result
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
    return {"SKIP": "skip", "WEAK": "draft", "INVESTIGATE": "collect_internal"}[st["route"]]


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


def build_graph(draft_fn: Optional[Callable] = None, tools: ToolRegistry = TOOLS):
    g = StateGraph(State)
    nodes = {
        "collect_detail": functools.partial(_collect_detail, tools=tools),
        "decide_route": _route,
        "collect_internal": functools.partial(_collect_internal, tools=tools),
        "collect_external": functools.partial(_collect_external, tools=tools),
        "draft": _make_draft(draft_fn or draft_from_evidence),
        "verify": _verify,
        "strip": _strip,
        "skip": _skip,
    }
    for name, fn in nodes.items():
        g.add_node(name, _traced(name, fn))
    g.set_entry_point("collect_detail")
    g.add_edge("collect_detail", "decide_route")
    g.add_conditional_edges("decide_route", _after_route, ["skip", "draft", "collect_internal"])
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
    return invoke_dossier(graph, ingredient, pt)["dossier"]


def invoke_dossier(graph, ingredient: str, pt: str) -> State:
    with tracing.span(f"dossier: {ingredient} × {pt}",
                      input={"ingredient": ingredient, "pt": pt}) as root:
        final = graph.invoke({"ingredient": ingredient, "pt": pt})
        d: SignalDossier = final["dossier"]
        root.update(output={"verdict": d.verdict, "route": final.get("route"),
                            "attempts": final.get("attempts", 0),
                            "violations": final.get("violations", [])})
    tracing.flush()
    return final


# --------------------------------------------------------------------------
# 근거 템플릿 작성기 — 툴 값을 직접 인용해 6항목을 채운다.
# --------------------------------------------------------------------------
def _show(v, unit: str = "") -> str:
    """값이 없으면 'None' 대신 '자료 부족'. 0 은 정상 값이므로 그대로 쓴다."""
    return "자료 부족" if v is None else f"{v}{unit}"


def _cites(tool: str, data: dict, *fields: str) -> list[Citation]:
    """값이 있는(None 이 아닌) 필드만 인용. 0 도 인용한다."""
    return [_cite(tool, f, data[f]) for f in fields if data.get(f) is not None]


def draft_from_evidence(ingredient: str, pt: str, outs: dict[str, ToolOutput],
                route: str, reason: str) -> SignalDossier:
    sd = _d(outs.get("signal_detail", _empty()))
    cc = _d(outs.get("compare_context", _empty()))
    cf = _d(outs.get("case_features", _empty()))
    tl = _d(outs.get("signal_timeline", _empty()))
    lb = _d(outs.get("check_fda_label", _empty()))
    pm = outs.get("search_europepmc")
    profile = _d(outs.get("drug_profile", _empty()))
    comeds = _d(outs.get("comedication", _empty())).get("top_comeds", [])
    combination = _d(outs.get("check_combination", _empty()))

    summary = Section(
        body=f"공동보고 {_show(sd.get('a'), '건')}, IC025 {_show(sd.get('ic025'))}, "
             f"ROR {_show(sd.get('ror'))}, PRR {_show(sd.get('prr'))}.",
        cited=_cites("signal_detail", sd, "a", "ic025", "ror", "prr"),
    )
    if profile.get("kr_products"):
        products = profile["kr_products"]
        summary.body += " 국내 허가 제품명 예시 " + ", ".join(products) + "."
        summary.cited += [_cite("drug_profile", "kr_products", product) for product in products]
    lead = tl.get("lead_quarters")
    first = "first_quarter_label" if "first_quarter_label" in tl else "first_q"
    trend = Section(
        body=f"최초 포착 {_show(tl.get(first))}, 추세 {_show(tl.get('trend'))}."
             + (f" 리드타임(조치 분기 − 포착 분기) {lead}분기." if lead is not None else ""),
        cited=_cites("signal_timeline", tl, first, "trend", "lead_quarters"),
    )
    comp = Section(
        body=f"이 PT 는 {_show(cc.get('n_drugs'), '개')} 성분에 보고됨. 보고건수 순위 {_show(cc.get('rank'), '위')}.",
        cited=_cites("compare_context", cc, "n_drugs", "rank"),
    )
    case = Section(
        body=f"사망분율 {_show(cf.get('death_frac'))}, dechal {_show(cf.get('dechal_frac'))} (집계; 개별 인과 아님).",
        cited=_cites("case_features", cf, "death_frac", "dechal_frac"),
    )
    if comeds:
        co = comeds[0]
        case.body += f" 최다 동시 보고 성분은 {co['ingredient']}이다."
        if co.get("co_count") is not None:
            case.body += f" 함께 보고된 건수는 {co['co_count']}건이다."
        case.cited += _cites("comedication", co, "ingredient", "co_count")
    if combination.get("matches"):
        matches = combination["matches"]
        case.body += " RxNorm에서 확인한 복합제 포함 성분은 " + ", ".join(m["ingredient"] for m in matches) + "."
        case.cited += [_cite("check_combination", "matches.ingredient", m["ingredient"]) for m in matches]

    on_label = lb.get("on_label")
    if on_label is True:
        label_text = ("조회한 라벨 경고란에서 해당 용어 확인."
                      if lb.get("matched_section", "adverse_reactions") != "adverse_reactions"
                      else "조회한 라벨 이상반응란에서 해당 용어 확인.")
    elif on_label is False:
        label_text = "조회한 라벨의 대상 항목에서 해당 용어를 찾지 못함."
    else:
        label_text = "라벨 등재 여부 자료 부족." if "check_fda_label" in outs else "외부 조회 생략."
    known = Section(body=label_text, cited=_cites("check_fda_label", lb, "on_label", "matched_section"))
    if pm and pm.status == "success":
        hits = _d(pm).get("hits", [])
        if hits:
            known.body += " 문헌 검색 결과 PMID " + ", ".join(str(h["pmid"]) for h in hits) + "."
            known.cited += [_cite("search_europepmc", "pmid", h["pmid"]) for h in hits]

    if route == "WEAK":
        trend = comp = case = Section(body="약한 신호로 추가 조사 생략.")
    verdict, vreason = _decide(route, sd, lb)
    assessment = Section(body=vreason, cited=[])

    return SignalDossier(
        ingredient=ingredient, pt=pt,
        signal_summary=summary, temporal_trend=trend, comparison_context=comp,
        case_characteristics=case, known_and_literature=known, assessment=assessment,
        verdict=verdict, verdict_reason=vreason, short_circuited=(route == "WEAK"),
    )


# 기존 mock 평가 스크립트와 테스트의 작성기 이름.
_draft_mock = draft_from_evidence


def _decide(route: str, sd: dict, lb: dict):
    if route == "WEAK":
        return "weak_signal", "게이트 미달 — 약한 신호로 분류, 추가 조사 보류."
    if lb and lb.get("on_label") is False:
        return "further_review", "통계적으로 두드러지고 라벨 미등재 — 신규 후보로 추가 검토 제안."
    if lb.get("on_label") is True and lb.get("matched_section", "adverse_reactions") == "adverse_reactions":
        return "likely_known", "조회한 라벨 이상반응란에 해당 용어가 있어 기존 인지 가능성 검토."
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
    # 판정 문구에만 근거 없는 숫자가 있어도 무효 — 섹션이 다 정상이어도 그대로 나가면 안 된다(PR#88 리뷰)
    if check_verdict_reason(dossier):
        dropped.append("verdict_reason")
    if dropped:
        reason = "근거 검증 실패 항목이 있어 판정 보류: " + ", ".join(dropped)
        dossier.assessment = Section(body=reason)
        dossier.verdict = "insufficient_evidence"
        dossier.verdict_reason = reason
    return dossier


def _empty() -> ToolOutput:
    return ToolOutput(tool="_", status="no_data", caveats=["없음"])
