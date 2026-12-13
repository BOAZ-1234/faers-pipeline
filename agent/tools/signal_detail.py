"""① signal_detail — 신고 건수와 불균형 지표."""

from __future__ import annotations

from typing import Optional

import httpx
from pydantic import BaseModel

from agent.schemas.tool_output import ToolOutput
from agent.tools._serving import query


class SignalDetail(BaseModel):
    a: int
    a_plus_b: int
    a_plus_c: int
    n: int
    ic: Optional[float]
    ic025: Optional[float]
    ror: Optional[float]
    prr: Optional[float]
    score_c2: Optional[float]
    rank_c2: Optional[int]


def _caveats(d: SignalDetail) -> list[str]:
    out = []
    if d.ror is None or d.prr is None:
        out.append("ROR·PRR 계산 불가(비교군 0건) — IC025 로 판단")
    if d.rank_c2 is None:
        out.append("우선순위 순위 없음(게이트 미통과 등)")
    return out


def signal_detail(ingredient: str, pt: str, client: Optional[httpx.Client] = None) -> ToolOutput:
    return query("signal_detail", "/pair", SignalDetail, ingredient, pt, client, _caveats)
