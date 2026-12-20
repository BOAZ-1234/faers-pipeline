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

# 실제 이상반응이 아닌 행정/사용오류 PT (기획서 §2-①). **PT 이름 전체가 일치할 때만** 제외한다.
# 부분 문자열로 거르면 "Drug use disorder" 같은 실제 이상반응까지 빠진다(PR#88 리뷰).
_NON_AE_PT = frozenset({
    "off label use", "product use issue", "product use in unapproved indication",
    "intentional product misuse", "accidental exposure to product", "medication error",
    "drug ineffective", "no adverse event",
})


def route_signal(detail: ToolOutput, pt: str) -> tuple[Route, str]:
    """signal_detail 봉투 + PT 를 보고 경로를 정한다. 사유 문자열도 돌려준다."""
    pt_low = " ".join(pt.strip().lower().replace("-", " ").split())
    if pt_low in _NON_AE_PT:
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

    데모 규칙(가짜): 사망분율이 있거나 신고가 꽤 많으면 외부(라벨·문헌)까지 본다.
    실제 규칙은 4번이 §2-④ plan_depth 로 다듬음.
    """
    if detail.status != "success" or not detail.data:
        return False
    a = detail.data.get("a") or 0
    death = (case_feat.data or {}).get("death_frac") if case_feat.status == "success" else None
    return a >= 10 or (death is not None and death > 0)
