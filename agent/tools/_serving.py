"""내부 데이터 툴이 같이 쓰는 서빙 API 조회 + 봉투 포장.

ingredient·pt 는 순위표 철자 그대로 넘긴다(약명 해소는 /resolve 가 먼저 한다).
"""

from __future__ import annotations

from typing import Callable, Optional

import httpx
from pydantic import BaseModel

from agent import config
from agent.schemas.tool_output import Source, ToolOutput, error, no_data, success


# 서빙 API 가 '조회는 됐으나 자료 없음'으로 돌려주는 404 사유. 여기 없는 404 는 실패로 본다
# (경로 자체가 없는 404 = 배포가 어긋난 것).
_NO_DATA = {
    "pair not found": "순위표에 없는 쌍: {target}",
    "pair below gate": "신호 기준(a>=3, ic025>0) 미달이라 개별 신고 목록을 만들지 않은 쌍: {target}",
    "no kr product": "식약처 허가 제품 사전에 없는 성분: {target}",
    "comeds unavailable": "병용약 사전집계에 없는 쌍(상위 N 신호 밖이거나 병용약이 없음): {target}",
}


class _NotFound(Exception):
    pass


class _ApiFailure(Exception):
    pass


def _get(path: str, params: dict, client: Optional[httpx.Client]) -> dict:
    try:
        if client is not None:
            res = client.get(path, params=params)
        else:
            res = httpx.get(config.API_BASE + path, params=params, timeout=config.API_TIMEOUT)
    except httpx.HTTPError as exc:
        raise _ApiFailure(f"serving API 연결 실패: {type(exc).__name__}") from exc
    try:
        body = res.json()
    except ValueError:
        body = None
    if res.status_code == 404 and isinstance(body, dict) and body.get("detail") in _NO_DATA:
        raise _NotFound(_NO_DATA[body["detail"]])
    if res.status_code != 200:
        raise _ApiFailure(f"serving API {res.status_code}")
    if not isinstance(body, dict):
        raise _ApiFailure("serving API 응답 형식 오류")
    return body


def query(tool: str, path: str, schema: type[BaseModel], ingredient: str, pt: str,
          client: Optional[httpx.Client], caveats: Callable[[BaseModel], list[str]],
          **params) -> ToolOutput:
    """성분×PT 쌍 하나를 조회한다. params 는 추가 쿼리 파라미터."""
    source = Source(type="internal", ref=f"run_id={config.RUN_ID} / entity_id={ingredient}+pt={pt}")
    return fetch(tool, path, {"ingredient": ingredient, "pt": pt, **params}, schema, client,
                 f"{ingredient} × {pt}", source, caveats)


def fetch(tool: str, path: str, params: dict, schema: type[BaseModel], client: Optional[httpx.Client],
          target: str, source: Source, caveats: Callable[[BaseModel], list[str]]) -> ToolOutput:
    """path 를 조회해 schema 필드만 골라 봉투에 담는다.

    통합 쪽은 status 만 보고 분기하므로(§6) 응답이 깨져도 예외 대신 error 봉투를 돌려준다.
    """
    try:
        row = _get(path, params, client)
        data = schema(**{k: row[k] for k, f in schema.model_fields.items() if f.is_required()})
    except _NotFound as exc:
        return no_data(tool, str(exc).format(target=target))
    except _ApiFailure as exc:
        return error(tool, str(exc))
    except (KeyError, ValueError) as exc:  # 필드 누락 / 자료형 불일치(pydantic ValidationError 포함)
        return error(tool, f"serving API 응답 형식 오류: {type(exc).__name__}")
    return success(tool, data, [source], caveats(data))
