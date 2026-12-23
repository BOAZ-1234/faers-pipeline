"""Mock 툴 — 실 툴(1·2·3번 담당)이 오기 전 통합 흐름을 돌리는 가짜 응답.

기획서 §5: "4번은 1~3번을 기다리지 않는다. 처음부터 Mock JSON 으로 전체 흐름·보고서
템플릿을 만들어 두고, 나중에 실제 툴을 꽂는다."

모든 응답은 §6 공통 봉투(ToolOutput). 실 툴로 교체할 때 이 모듈의 함수 시그니처
(ingredient, pt) -> ToolOutput 만 지키면 graph 쪽은 안 바뀐다.

수치는 전부 가짜(기획서 §4 예시). 두 쌍을 준비:
  - acetaminophen × Nausea      : 유효하지만 흔한(배경) 신호
  - gadodiamide × NSF           : 라벨 미등재 → 강한 신규 후보(리드타임 큼)
  - weakdrug × Headache         : 약한 신호(게이트 미달) → 라우팅이 조기 종료하는지 시험용
"""

from __future__ import annotations

from agent.schemas.tool_output import Source, ToolOutput, no_data, success
from pydantic import BaseModel


def _src_internal(ingredient: str, pt: str) -> Source:
    return Source(type="internal", ref=f"run_id=mock / entity_id={ingredient}+pt={pt}")


# 가짜 데이터 테이블: (ingredient, pt) -> 각 툴의 data dict
_FIXTURES: dict[tuple[str, str], dict] = {
    ("acetaminophen", "Nausea"): {
        "signal_detail": {"a": 152, "a_plus_b": 40000, "a_plus_c": 9000, "n": 1_700_000,
                          "ic": 0.9, "ic025": 0.84, "ror": 1.42, "prr": 1.40,
                          "score_c2": 0.31, "rank_c2": 5100},
        "compare_context": {"n_drugs": 1800, "n_signal_drugs": 900, "rank": 120,
                            "pct": 6.7, "rank_ic025": 1400},
        "case_features": {"death_frac": 0.02, "dechal_frac": 0.3, "rechal_frac": None,
                          "recency": 0.4, "solo_case_count": 30000, "combo_case_count": 10000},
        "signal_timeline": {"first_q": "2012Q1", "trend": "flat", "lead_quarters": None,
                            "series": [{"q": "2012Q1", "a": 20, "ic025": 0.5}]},
        "check_fda_label": {"on_label": True, "effective_time": "20180101",
                            "indication": "pain, fever", "pharm_class": "Analgesic"},
        "search_europepmc": {"hits": [{"pmid": "11111111", "title": "APAP and GI symptoms", "year": 2019}]},
        "comedication": {"top_comeds": [{"ingredient": "ibuprofen", "n_cases": 310, "frac": 0.2},
                                        {"ingredient": "codeine", "n_cases": 150, "frac": 0.1}]},
    },
    ("gadodiamide", "Nephrogenic systemic fibrosis"): {
        "signal_detail": {"a": 240, "a_plus_b": 1500, "a_plus_c": 300, "n": 1_700_000,
                          "ic": 5.1, "ic025": 4.7, "ror": 88.0, "prr": 85.0,
                          "score_c2": 0.98, "rank_c2": 12},
        "compare_context": {"n_drugs": 20, "n_signal_drugs": 9, "rank": 1,
                            "pct": 5.0, "rank_ic025": 1},
        "case_features": {"death_frac": 0.12, "dechal_frac": 0.1, "rechal_frac": None,
                          "recency": 0.1, "solo_case_count": 900, "combo_case_count": 100},
        "signal_timeline": {"first_q": "2006Q1", "trend": "increasing", "lead_quarters": 14,
                            "series": [{"q": "2006Q1", "a": 5, "ic025": 1.2}]},
        "check_fda_label": {"on_label": False, "effective_time": "20091231",
                            "indication": "MRI contrast", "pharm_class": "Contrast agent"},
        "search_europepmc": {"hits": [
            {"pmid": "17409311", "title": "Gadolinium and NSF", "year": 2007},
            {"pmid": "18461316", "title": "NSF risk with gadodiamide", "year": 2008}]},
        "comedication": {"top_comeds": [{"ingredient": "epoetin alfa", "n_cases": 40, "frac": 0.17}]},
    },
    # 약한 신호(게이트 미달) — 라우팅이 조기 종료하는지 보는 용도
    ("weakdrug", "Headache"): {
        "signal_detail": {"a": 2, "a_plus_b": 10, "a_plus_c": 50000, "n": 1_700_000,
                          "ic": -0.3, "ic025": -1.1, "ror": None, "prr": None,
                          "score_c2": None, "rank_c2": None},
    },
}


# check_combination 전용 가짜 테이블: 성분 집합(정렬 튜플) -> data
_COMBINATIONS: dict[tuple[str, ...], dict] = {
    ("acetaminophen", "codeine", "ibuprofen"): {
        "is_licensed_combination": True, "rxcui": "mock-0001",
        "combination": ["acetaminophen", "codeine"]},
    ("epoetin alfa", "gadodiamide"): {
        "is_licensed_combination": False, "rxcui": "mock-0002", "combination": []},
}


def _lookup(tool: str, ingredient: str, pt: str) -> ToolOutput:
    row = _FIXTURES.get((ingredient, pt), {})
    data = row.get(tool)
    if data is None:
        return no_data(tool, f"mock 에 없는 쌍/툴: {tool}({ingredient} × {pt})")

    # tool 별 sources.type 구분 (기획서 §6)
    if tool == "check_fda_label":
        sources = [Source(type="openfda_label", ref=f"effective_time={data.get('effective_time')}")]
    elif tool == "search_europepmc":
        sources = [Source(type="europepmc", ref=f"PMID:{h['pmid']}") for h in data.get("hits", [])]
    elif tool == "drug_profile":
        sources = [Source(type="kfda", ref=f"entity_id={ingredient}")]
    else:
        sources = [_src_internal(ingredient, pt)]

    class _D(BaseModel):  # 봉투 success()가 BaseModel 을 받으므로 감싼다
        model_config = {"extra": "allow"}

    return success(tool, _D(**data), sources)


# 실 툴과 같은 시그니처 — graph 는 이 이름만 안다
def signal_detail(ingredient: str, pt: str) -> ToolOutput:    return _lookup("signal_detail", ingredient, pt)
def compare_context(ingredient: str, pt: str) -> ToolOutput:  return _lookup("compare_context", ingredient, pt)
def case_features(ingredient: str, pt: str) -> ToolOutput:    return _lookup("case_features", ingredient, pt)
def signal_timeline(ingredient: str, pt: str) -> ToolOutput:  return _lookup("signal_timeline", ingredient, pt)
def check_fda_label(ingredient: str, pt: str) -> ToolOutput:  return _lookup("check_fda_label", ingredient, pt)
def search_europepmc(ingredient: str, pt: str) -> ToolOutput: return _lookup("search_europepmc", ingredient, pt)
def comedication(ingredient: str, pt: str) -> ToolOutput:     return _lookup("comedication", ingredient, pt)  # ⑧ internal
def check_combination(ingredients: list[str]) -> ToolOutput:
    """⑤ check_combination — 함께 보고된 성분 **집합**이 실제 허가 복합제인지 (외부 RxNorm).

    입력은 (ingredient, pt) 가 아니라 성분 목록이다. 실 툴은 RxNorm /rxcui?name= →
    /related?tty=SCD+SBD 로 복합제 구성을 확인한다. 확인 전엔 복합제라 단정하지 않는다.
    """
    key = tuple(sorted({i.strip().lower() for i in ingredients if i and i.strip()}))
    data = _COMBINATIONS.get(key)
    if data is None:
        return no_data("check_combination", f"mock 에 없는 성분 집합: {', '.join(key)}")

    class _D(BaseModel):
        model_config = {"extra": "allow"}

    return success("check_combination", _D(**data), [Source(type="rxnorm", ref=f"rxcui={data['rxcui']}")])
