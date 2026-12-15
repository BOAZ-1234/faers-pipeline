"""④ case_features — 이 쌍의 신고들을 집계한 특성. 개별 환자 판정이 아니다."""

from __future__ import annotations

from typing import Optional

import httpx
from pydantic import BaseModel

from agent.schemas.tool_output import ToolOutput
from agent.tools._serving import query


class CaseFeatures(BaseModel):
    death_frac: Optional[float]
    dechal_frac: Optional[float]
    rechal_frac: Optional[float]
    recency: Optional[float]
    # 아래 둘은 이 쌍이 아니라 '성분 전체'의 신고 수다.
    solo_case_count: Optional[int]
    combo_case_count: Optional[int]


def _caveats(d: CaseFeatures) -> list[str]:
    out = []
    missing = [k for k in ("death_frac", "dechal_frac", "rechal_frac", "recency")
               if getattr(d, k) is None]
    if missing:
        out.append("자료 부족: " + ", ".join(missing))
    if d.death_frac is not None:
        out.append("death_frac 은 사망이 함께 보고된 신고 비율 — 약이 사망 원인이라는 뜻이 아님")
    if d.dechal_frac is not None or d.rechal_frac is not None:
        out.append("dechal·rechal 은 미기재도 분모에 포함 — 낮은 값이 '호전·재발 없음'을 뜻하지 않음")
    out.append("solo·combo_case_count 는 이 쌍이 아니라 성분 전체의 신고 수")
    return out


def case_features(ingredient: str, pt: str, client: Optional[httpx.Client] = None) -> ToolOutput:
    return query("case_features", "/pair", CaseFeatures, ingredient, pt, client, _caveats)
