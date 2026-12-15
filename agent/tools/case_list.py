"""⑦ case_list — 이 성분×PT 의 개별 신고 목록(최근 접수 순)."""

from __future__ import annotations

from typing import Optional

import httpx
from pydantic import BaseModel

from agent.schemas.tool_output import ToolOutput
from agent.tools._serving import query


class CaseRow(BaseModel):
    caseid: str
    report_dt: Optional[str]        # FDA 접수일
    event_q: Optional[str]          # 이상반응 발생 분기
    age: Optional[float]            # 세
    sex: Optional[str]
    country: Optional[str]          # 발생국, 없으면 보고국
    role: str                       # 이 성분의 역할: PS 주의심 / SS 부의심
    outcomes: list[str]             # DE 사망·LT 생명위협·HO 입원·DS 장애·CA 선천기형·RI 처치필요·OT 기타
    other_suspects: list[str]       # 같은 신고의 다른 의심약(최대 20개)
    n_other_suspects: int
    comeds: list[str]               # 병용약(최대 20개)
    n_comeds: int


class CaseList(BaseModel):
    total_cases: int                # 전체 신고 수 = signal_detail 의 a
    cases: list[CaseRow]


def _caveats(d: CaseList) -> list[str]:
    out = []
    if len(d.cases) < d.total_cases:
        out.append(f"전체 {d.total_cases:,}건 중 최근 접수 {len(d.cases)}건만 — 이 목록으로 비율을 계산하지 말 것")
    out.append("outcomes 는 신고 전체의 결과 — 이 약 때문에 생겼다는 뜻이 아님")
    if any(c.n_other_suspects for c in d.cases):
        out.append("다른 의심약이 함께 보고된 신고가 있음(other_suspects)")
    return out


def case_list(ingredient: str, pt: str, client: Optional[httpx.Client] = None,
              limit: int = 100) -> ToolOutput:
    return query("case_list", "/cases", CaseList, ingredient, pt, client, _caveats, limit=limit)
