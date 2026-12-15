"""최종 보고서(Signal Dossier) 스키마 — 기획서 §2-④, 6항목.

통합(4번)의 산출물 형식 계약. 1주차에 고정하고 이후 바꾸지 않는다.
LLM 은 이 스키마에 **맞춰서만** 출력하고, 모든 수치는 §6 봉투의 툴 출력에서 온 값이어야 한다
(인용 검증 evaluation/verify_citations 가 강제).

각 섹션은 서술 문장(body)과, 그 문장이 인용한 근거(cited) 를 나눠 담는다.
cited 에 적힌 (tool, field, value) 는 반드시 실제 ToolOutput.data 에 존재해야 한다.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict


class Citation(BaseModel):
    """보고서 문장이 참조한 근거 1건. verify_citations 가 이걸 툴 출력과 대조한다."""

    model_config = ConfigDict(extra="forbid")

    tool: str                 # 어느 툴 출력에서 왔나 (예: "signal_detail")
    field: str                # 그 data 안의 어느 필드 (예: "ic025", "PMID")
    value: str                # 인용한 값(문자열화). 툴 출력의 해당 값과 일치해야 함


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body: str                 # 사람이 읽는 서술
    cited: list[Citation] = []  # 이 서술이 쓴 수치/출처들


# 판정 제안 — 확정이 아니라 '제안'. 최종 판정은 담당자(HITL).
Verdict = Literal["further_review", "likely_known", "weak_signal", "insufficient_evidence"]


class SignalDossier(BaseModel):
    """6항목 보고서. 섹션 번호는 기획서 §2-④."""

    model_config = ConfigDict(extra="forbid")

    ingredient: str
    pt: str

    # 1 신호 요약(통계)
    signal_summary: Section
    # 2 시간적 추이(+리드타임)
    temporal_trend: Section
    # 3 비교·계열 맥락
    comparison_context: Section
    # 4 신고 사례 특성(집계)
    case_characteristics: Section
    # 5 기존 인지 여부·문헌
    known_and_literature: Section
    # 6 종합 평가·판정 제안
    assessment: Section
    verdict: Verdict
    verdict_reason: str

    # 약한 신호로 조기 종료된 경우 True (내부 통계만, 외부 조회 생략)
    short_circuited: bool = False

    # 상시 노출 면책 (기획서 §2-④ 주의 문구). 고정 문자열.
    disclaimer: str = (
        "FAERS 자발보고는 발생률·인과관계 확정 자료가 아니다. "
        "통계적 신호는 인과 확정이 아니며, 최종 판정·조치는 담당자가 내린다."
    )
