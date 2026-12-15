"""⑤ search_europepmc — 약+이상반응을 다룬 문헌이 있나(Europe PMC REST, 키 불필요).

PubMed/MEDLINE(source=MED) 레코드의 PMID·제목·연도만 돌려준다. 문헌을 못 찾았다고
관련 없다는 뜻은 아니고, 제목·초록 전문 매칭이라 무관한 논문이 섞일 수 있다.
"""

from __future__ import annotations

from typing import Optional

import httpx
from pydantic import BaseModel

from agent import config
from agent.schemas.tool_output import Source, ToolOutput, error, no_data, success
from agent.tools._external import ExternalFailure, get_json

_DEFAULT_LIMIT = 5


class Article(BaseModel):
    pmid: str
    title: str
    year: Optional[str]


class EuropePmc(BaseModel):
    hit_count: int                  # 전체 매칭 수(반환 건수가 아님)
    articles: list[Article]


def _caveats() -> list[str]:
    return [
        "문헌을 못 찾았다고 약–이상반응 관계가 없다는 뜻은 아님",
        "제목·초록 전문 매칭이라 실제로 이 관계를 다루지 않는 논문이 섞일 수 있음",
        "PubMed/MEDLINE(source=MED) PMID 보유 레코드만 — preprint·비MED 소스는 제외",
    ]


def search_europepmc(ingredient: str, pt: str, client: Optional[httpx.Client] = None,
                     limit: int = _DEFAULT_LIMIT) -> ToolOutput:
    tool = "search_europepmc"
    params = {
        "query": f"{ingredient} AND {pt}",
        "format": "json",
        "resultType": "core",
        "pageSize": max(limit, 1),
    }
    try:
        status, body = get_json(config.EUROPEPMC_SEARCH_URL, params, client, config.EXTERNAL_TIMEOUT)
    except ExternalFailure as exc:
        return error(tool, str(exc))

    if status != 200:
        return error(tool, f"Europe PMC {status}")
    if not isinstance(body, dict) or "hitCount" not in body:
        return error(tool, "Europe PMC 응답 형식 오류")

    hit_count = body.get("hitCount") or 0
    results = ((body.get("resultList") or {}).get("result")) or []
    articles: list[Article] = []
    for r in results:
        if not isinstance(r, dict) or r.get("source") != "MED":
            continue
        pmid = r.get("pmid")
        title = r.get("title")
        if not pmid or not title:
            continue
        articles.append(Article(pmid=str(pmid), title=str(title),
                                year=str(r["pubYear"]) if r.get("pubYear") else None))
        if len(articles) >= limit:
            break

    if not articles:
        return no_data(tool, f"Europe PMC 에서 MEDLINE 문헌 없음: {ingredient} + {pt}")

    data = EuropePmc(hit_count=int(hit_count), articles=articles)
    sources = [Source(type="europepmc", ref=f"PMID:{a.pmid}") for a in articles]
    return success(tool, data, sources, _caveats())
