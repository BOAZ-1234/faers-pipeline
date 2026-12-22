"""⑧ comedication — 이 신호 사례들에서 함께 보고된 성분 Top n(병용약 교란 점검).

내부 서빙 `/comeds`(build_comeds.py 사전집계) 조회. 출처는 type=internal 이라 봉투 문제 없다.
한 쌍이 여러 병용약 행을 돌려주므로 단일행용 `_serving.fetch` 대신 `_get` 을 직접 쓴다.

share=함께 보고된 비율(co_count/a), containment=그 성분 전체 사례 중 이 쌍과 겹친 비율(복합제·
단짝 의심). 함께 적혔다는 것일 뿐 인과가 아니고, 복합제 확정은 check_combination(RxNorm)이 한다.
"""

from __future__ import annotations

from typing import Optional

import httpx
from pydantic import BaseModel

from agent import config
from agent.schemas.tool_output import Source, ToolOutput, error, no_data, success
from agent.tools._serving import _ApiFailure, _NotFound, _get


class Comed(BaseModel):
    ingredient: str                   # 함께 보고된 성분
    co_count: int
    share: Optional[float]
    containment: Optional[float]
    has_signal: bool                  # 그 성분×같은 PT 도 신호 기준(a>=3, ic025>0)을 넘나
    co_ic025: Optional[float]
    co_a: Optional[int]


class Comedication(BaseModel):
    a: int                            # 이 쌍의 전체 신고 수(= 순위표 a)
    top_comeds: list[Comed]           # co_count 많은 순


def _caveats(d: Comedication) -> list[str]:
    out = ["병용약은 같은 신고에 함께 적힌 성분일 뿐 — 그 성분이 원인이라는 뜻이 아님(교란 점검용)"]
    if any(c.containment is not None and c.containment >= 0.8 for c in d.top_comeds):
        out.append("containment 가 높은 성분은 복합제(한 알을 두 성분으로 쪼개 보고)일 수 있음 — check_combination 으로 확인")
    out.append("role PS/SS/C 전부 집계. 상위 N 신호만 사전집계하므로 그 밖 쌍은 자료 없음")
    return out


def comedication(ingredient: str, pt: str, client: Optional[httpx.Client] = None,
                 n: int = 20) -> ToolOutput:
    tool = "comedication"
    source = Source(type="internal",
                    ref=f"run_id={config.RUN_ID} / entity_id={ingredient}+pt={pt}")
    try:
        body = _get("/comeds", {"ingredient": ingredient, "pt": pt, "n": n}, client)
        comeds = [Comed(ingredient=row["co_ingredient"],
                        **{k: row[k] for k in Comed.model_fields if k != "ingredient"})
                  for row in body["comeds"]]
        data = Comedication(a=body["a"], top_comeds=comeds)
    except _NotFound as exc:
        return no_data(tool, str(exc).format(target=f"{ingredient} × {pt}"))
    except _ApiFailure as exc:
        return error(tool, str(exc))
    except (KeyError, TypeError, ValueError) as exc:  # 필드 누락/형식 불일치
        return error(tool, f"serving API 응답 형식 오류: {type(exc).__name__}")
    return success(tool, data, [source], _caveats(data))
