"""⑤ check_combination — 함께 보고된 성분 **집합**이 실제 허가 복합제인지 (외부 RxNorm/RxNav).

입력은 (ingredient, pt) 가 아니라 성분 목록이다. 병용약(⑧ comedication)에서 특정 성분이
자주 같이 뜰 때, 그게 "복합제 한 알을 두 성분으로 쪼개 보고한 것"인지 확인하는 용도.

흐름(RxNav, 키 불필요):
  1) 성분마다 /rxcui?name= 로 ingredient rxcui 를 얻는다(2개 이상 식별돼야 복합제 후보).
  2) /brands?ingredientids=<id>+<id>+... 로 그 성분들을 모두 담은 브랜드 제품이 있나 본다.
     있으면 허가 복합제로 보고, 그 제품 rxcui 를 근거로 남긴다.

주의: 확인되기 전엔 복합제라고 단정하지 않는다(브랜드 제품을 못 찾으면 '복합제 아님'이 아니라
'RxNorm 에서 확인 안 됨'일 수 있어 caveat 로 남긴다).

반환 data (4번 통합이 쓰는 계약): {is_licensed_combination, rxcui, combination}
"""

from __future__ import annotations

from typing import Optional

import httpx
from pydantic import BaseModel

from agent import config
from agent.schemas.tool_output import Source, ToolOutput, error, no_data, success
from agent.tools._external import ExternalFailure, get_json


class Combination(BaseModel):
    is_licensed_combination: bool       # 두 성분 이상을 담은 허가(브랜드) 제품을 찾았나
    rxcui: Optional[str]                # 찾은 복합제 제품의 rxcui(못 찾으면 None)
    combination: list[str]              # 그 제품에 들어 있는(식별된) 입력 성분들


def _rxcui_of(name: str, client: Optional[httpx.Client]) -> Optional[str]:
    """성분 이름 → ingredient(IN) rxcui(첫 결과). 못 찾으면 None. 실패는 ExternalFailure 로 올린다.

    exact 매칭(search 파라미터 없음)을 쓴다. search=1(정규화 검색)은 codeine 처럼 성분명 하나에
    여러 rxcui(염·조합형 포함)를 돌려줘서 brands 조회가 어긋난다.
    """
    status, body = get_json(f"{config.RXNAV_BASE}/rxcui.json",
                            {"name": name}, client, config.EXTERNAL_TIMEOUT)
    if status != 200:
        raise ExternalFailure(f"RxNav rxcui {status}")
    if not isinstance(body, dict):
        raise ExternalFailure("RxNav rxcui 응답 형식 오류")
    ids = ((body.get("idGroup") or {}).get("rxnormId")) or []
    return str(ids[0]) if ids else None


def _caveats(found: bool) -> list[str]:
    if found:
        return ["RxNorm 에 같은 성분들을 담은 허가 제품이 있어 복합제로 봄 — 보고가 그 복합제에서 왔는지까지 확정하진 않음"]
    return [
        "RxNorm 에서 이 성분 집합의 허가 복합제를 못 찾음 — '복합제 아님'이 아니라 '확인 안 됨'일 수 있음",
    ]


def check_combination(ingredients: list[str],
                      client: Optional[httpx.Client] = None) -> ToolOutput:
    tool = "check_combination"
    names = sorted({i.strip().lower() for i in ingredients if i and i.strip()})
    if len(names) < 2:
        return no_data(tool, "성분이 2개 미만이라 복합제 판정 대상이 아님")

    try:
        resolved = {name: rx for name in names if (rx := _rxcui_of(name, client))}
        if len(resolved) < 2:
            return no_data(tool, "RxNorm 에서 성분을 2개 이상 식별하지 못함")
        # RxNav 는 ingredientids 를 공백/+ 로 구분한다. httpx 가 '+' 를 %2B 로 바꿔 400 이 나므로
        # 공백으로 넘긴다(%20 은 RxNav 가 받아들임).
        ids = " ".join(resolved.values())
        status, body = get_json(f"{config.RXNAV_BASE}/brands.json",
                                {"ingredientids": ids}, client, config.EXTERNAL_TIMEOUT)
    except ExternalFailure as exc:
        return error(tool, str(exc))

    if status != 200:
        return error(tool, f"RxNav brands {status}")
    if not isinstance(body, dict):
        return error(tool, "RxNav brands 응답 형식 오류")

    brands = ((body.get("brandGroup") or {}).get("conceptProperties")) or []
    first = brands[0] if brands and isinstance(brands[0], dict) else None
    if first and first.get("rxcui"):
        data = Combination(is_licensed_combination=True, rxcui=str(first["rxcui"]),
                           combination=list(resolved.keys()))
        return success(tool, data, [Source(type="rxnorm", ref=f"rxcui={first['rxcui']}")],
                       _caveats(True))

    data = Combination(is_licensed_combination=False, rxcui=None, combination=[])
    return success(tool, data, [], _caveats(False))
