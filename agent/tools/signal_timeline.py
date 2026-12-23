"""② signal_timeline — 분기별 추이 + 최초 게이트 통과 시점 + (gold 양성이면) FDA 대비 리드타임."""

from __future__ import annotations

from typing import Literal, Optional

import httpx
from pydantic import BaseModel

from agent.schemas.tool_output import ToolOutput
from agent.tools._serving import query


class QuarterPoint(BaseModel):
    q: int
    quarter_label: str
    a: float  # 그 체크포인트까지의 누적 건수(분기별 신규 건수가 아님)
    ic025: Optional[float]


class SignalTimeline(BaseModel):
    series: list[QuarterPoint]
    first_q: Optional[int]
    first_quarter_label: Optional[str]
    trend: Optional[Literal["increasing", "decreasing", "flat"]]
    lead_quarters: Optional[int]


def _caveats(d: SignalTimeline) -> list[str]:
    out = []
    if d.first_q is None:
        out.append("이 쌍은 한 번도 게이트(a>=3, ic025>0)를 통과하지 못함 — 리드타임 계산 불가")
    elif d.lead_quarters is None:
        out.append("FDA 조치 정답(gold)에 없는 쌍 — 리드타임은 gold 양성에서만 나옴")
    if d.trend is None:
        out.append("분기 데이터 2개 미만 — 추세 판단 불가")
    out.append("Q 는 선형 분기 인덱스(year*4+quarter-1) — 뺄셈이 분기 수 차이")
    out.append("패널 체크포인트가 분기별이 아니라 연 1회(매년 Q1) — first_q·lead_quarters 는 최대 3분기 오차")
    out.append("series[].a 는 그 체크포인트까지의 누적 건수 — trend 는 인접 체크포인트 차분(신규 건수)의 기울기")
    out.append("caseversion 을 분기별이 아니라 전체 최신 1회로 근사 — 리드타임이 과대 추정일 수 있음")
    return out


def signal_timeline(ingredient: str, pt: str, client: Optional[httpx.Client] = None) -> ToolOutput:
    return query("signal_timeline", "/timeline/pair", SignalTimeline, ingredient, pt, client, _caveats)
