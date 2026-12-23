"""외부 근거 툴(⑤ check_fda_label·search_europepmc)이 같이 쓰는 HTTP 조회.

내부 서빙(`_serving.py`)과 달리 '자료 없음'의 모양이 API 마다 달라서(openFDA 는 404,
Europe PMC 는 200 + hitCount=0) no_data 판정은 각 툴이 한다. 여기서는 연결 실패와
응답 파싱까지만 책임지고, (status_code, body) 를 그대로 돌려준다.

통합 쪽은 status 만 보고 분기하므로(§6) 예외는 전부 ExternalFailure 로 모아서,
각 툴이 error 봉투로 바꾼다.
"""

from __future__ import annotations

from typing import Any, Optional

import httpx


class ExternalFailure(Exception):
    """조회 자체가 실패(연결 불가·타임아웃). status=error 로 간다."""


def get_json(url: str, params: dict, client: Optional[httpx.Client],
             timeout: float) -> tuple[int, Any]:
    """url 을 GET 해서 (status_code, 파싱된 JSON) 를 돌려준다.

    client 가 주어지면(테스트·커넥션 재사용) 그걸 쓰고, 아니면 1회성으로 연다.
    외부 API 는 절대 URL 로 부르므로 client 의 base_url 과 무관하게 이 url 이 쓰인다.
    JSON 이 아니면 body=None (각 툴이 형식 오류로 처리).
    """
    try:
        if client is not None:
            res = client.get(url, params=params)
        else:
            res = httpx.get(url, params=params, timeout=timeout)
    except httpx.HTTPError as exc:
        raise ExternalFailure(f"외부 API 연결 실패: {type(exc).__name__}") from exc
    try:
        body = res.json()
    except ValueError:
        body = None
    return res.status_code, body
