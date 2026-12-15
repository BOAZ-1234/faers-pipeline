"""⑥ drug_profile — 성분의 한국 허가 제품명(보고서 도입 단락용)."""

from __future__ import annotations

from typing import Optional
from urllib.parse import quote

import httpx
from pydantic import BaseModel

from agent.schemas.tool_output import Source, ToolOutput
from agent.tools._serving import fetch


class DrugProfile(BaseModel):
    ingredient: str
    kr_products: list[str]          # 대표 제품명 몇 개(함량은 뺀 이름)
    n_kr_products: int              # 사전에 있는 전체 품목 수(함량별로 따로 셈)
    # 아래 둘은 check_fda_label 이 같은 라벨에서 가져오므로 여기서는 채우지 않는다.
    indication: Optional[str] = None
    drug_class: Optional[str] = None


def _caveats(_: DrugProfile) -> list[str]:
    return [
        "판매량 자료 없음 — kr_products 는 단일성분 중 허가 품목이 많은 순이지 많이 팔리는 순이 아님",
        "적응증·약물계열은 비어 있음 — check_fda_label 결과를 쓸 것",
    ]


def drug_profile(ingredient: str, client: Optional[httpx.Client] = None) -> ToolOutput:
    source = Source(type="kfda", ref=f"kfda_product_ingredient.csv / entity_id={ingredient}")
    return fetch("drug_profile", f"/drug/{quote(ingredient, safe='')}/profile", {}, DrugProfile,
                 client, ingredient, source, _caveats)
