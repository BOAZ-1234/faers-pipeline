"""라우팅 — 기획서 §2-① "평가할 가치가 있는 신호인지" 분기.

클릭했다고 전체 조사를 돌리지 않는다. signal_detail(= 내부 통계) 하나만 먼저 보고
세 길로 나눈다. 외부 조회(돈 드는 단계)는 '유효 신호'에만 허용.

  SKIP        실제 이상반응이 아님(사용오류·행정항목) → 평가 안 함
  WEAK        a < 3 또는 ic025 <= 0 → 약한 신호, 내부 통계만 짧게(외부 조회 생략)
  INVESTIGATE 그 외 → 전체 조사(시간추이·비교·사례특성 + 조건부 외부)
"""

from __future__ import annotations

from typing import Literal

from agent.schemas.tool_output import ToolOutput

Route = Literal["SKIP", "WEAK", "INVESTIGATE"]

# 사용, 투약·조제 오류, 제품/기기 사용 이슈, 노출·비특이 플레이스홀더.
# (예: "Off label use" 2위 168만건, "Drug ineffective" 1위 249만건 — 신호 왜곡.)
# 중독/자해·질병경과·용량초과(toxicity) 등 임상적으로 유의한 건 의도적으로 제외하지 않음.
NON_AE_PT = {
    # 효능 / 반응 부족
    "drug ineffective", "drug ineffective for unapproved indication",
    "drug effect decreased", "drug effect incomplete",
    "drug effective for unapproved indication",
    "therapeutic product effect decreased", "therapeutic product effect incomplete",
    "therapeutic response decreased", "therapeutic response shortened",
    "therapeutic response unexpected", "therapy non-responder",
    "therapy partial responder", "treatment failure",
    "drug resistance", "pathogen resistance", "drug tolerance decreased",
    # 허가외 / 사용 이슈
    "off label use", "product use in unapproved indication",
    "product use issue", "intentional product use issue",
    "intentional product misuse", "product complaint",
    "suspected off label use", "product ineffective for unapproved use",
    # 투약 / 조제 / 경로 오류
    "medication error", "drug administration error", "product administration error",
    "circumstance or information capable of leading to medication error",
    "incorrect dose administered", "incorrect dose administered by device",
    "incorrect drug administration duration", "incorrect product administration duration",
    "incorrect route of drug administration", "incorrect route of product administration",
    "inappropriate schedule of drug administration",
    "inappropriate schedule of product administration",
    "drug dose omission", "drug dose omission by device",
    "product dose omission", "product dose omission in error",
    "product dose omission issue", "intentional dose omission",
    "extra dose administered", "expired product administered",
    "contraindicated product administered",
    "wrong technique in device usage process", "wrong technique in drug usage process",
    "wrong technique in product usage process",
    "prescribed overdose", "prescribed underdose", "underdose",
    # 제품 품질 / 물류 / 처방
    "product availability issue", "product dispensing error",
    "product preparation error", "product storage error", "product storage issue",
    "product prescribing error", "product prescribing issue",
    "product label confusion", "product physical issue", "product quality issue",
    "product substitution issue", "product adhesion issue",
    # 기기(기계적·사용) 이슈 — 약물 이상반응 아님
    "device breakage", "device delivery system issue", "device difficult to use",
    "device dislocation", "device expulsion", "device issue", "device leakage",
    "device malfunction", "device use error", "needle issue",
    # 노출 / 비특이 플레이스홀더
    "no adverse event", "unevaluable event", "adverse event",
    "adverse drug reaction", "adverse reaction",
    "accidental exposure to product", "exposure via skin contact",
    "exposure during pregnancy", "maternal exposure during pregnancy",
    "foetal exposure during pregnancy", "maternal exposure timing unspecified",
    "treatment noncompliance", "therapy cessation", "therapy interrupted",
}

def route_signal(detail: ToolOutput, pt: str) -> tuple[Route, str]:
    """signal_detail 봉투 + PT 를 보고 경로를 정한다. 사유 문자열도 돌려준다."""
    pt_low = " ".join(pt.strip().lower().replace("-", " ").split())
    if pt_low in NON_AE_PT:
        return "SKIP", f"실제 이상반응이 아닌 항목(행정/사용오류): {pt}"

    # 통계 자체를 못 가져왔으면 평가 불가 → SKIP 로 처리(외부 조회 낭비 방지)
    if detail.status != "success" or not detail.data:
        return "SKIP", f"신호 통계 조회 실패({detail.status}) — 평가 불가"

    a = detail.data.get("a")
    ic025 = detail.data.get("ic025")
    if a is None or ic025 is None:
        return "WEAK", "a 또는 ic025 없음 → 약한 신호로 분류"
    if a < 3 or ic025 <= 0:
        return "WEAK", f"게이트 미달(a={a}, ic025={ic025}) → 약한 신호"

    return "INVESTIGATE", f"유효 신호(a={a}, ic025={ic025}) → 전체 조사"


def needs_external(detail: ToolOutput, case_feat: ToolOutput) -> bool:
    """기획서 §2-③ 조건부 외부조회 — '평가할 만하다'고 본 유효 신호에만.

    신고가 10건 이상이거나 사망 보고가 있거나 사례 집계를 조회할 수 없으면
    라벨·문헌으로 추가 근거를 확인한다.
    """
    if detail.status != "success" or not detail.data:
        return False
    a = detail.data.get("a") or 0
    death = (case_feat.data or {}).get("death_frac") if case_feat.status == "success" else None
    return a >= 10 or case_feat.status != "success" or (death is not None and death > 0)
