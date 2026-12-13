"""③ compare_context — 이 PT 가 여러 약에 흔한지, 그 안에서 이 성분이 어디쯤인지."""

from __future__ import annotations

from typing import Optional

import httpx
from pydantic import BaseModel

from agent.schemas.tool_output import ToolOutput
from agent.tools._serving import query


class CompareContext(BaseModel):
    n_drugs: int            # 이 PT 가 1건이라도 보고된 성분 수
    n_signal_drugs: int     # 그중 게이트(a>=3, ic025>0)를 통과한 성분 수
    rank: int               # 보고 건수(a) 순위, 1 = 최다
    pct: float              # rank / n_drugs * 100 (작을수록 상위)
    rank_ic025: int         # ic025 순위, 1 = 가장 두드러짐


def _caveats(_: CompareContext) -> list[str]:
    return [
        "ATC 계열정보 없음 — 같은 계열 비교가 아니라 전체 성분 비교",
        "rank 는 보고 건수 순위라 많이 쓰이는 약이 위로 온다 — 두드러짐은 rank_ic025 로 볼 것",
    ]


def compare_context(ingredient: str, pt: str, client: Optional[httpx.Client] = None) -> ToolOutput:
    return query("compare_context", "/pt/context", CompareContext, ingredient, pt, client, _caveats)
