"""⑤ check_combination 테스트 — RxNav(rxcui·brands) 응답을 MockTransport 로 흉내 낸다.

봉투 계약(PR#88 협의): data={is_licensed_combination, rxcui, combination},
Source(type='rxnorm', ref='rxcui=<id>').
"""

from __future__ import annotations

import httpx
import pytest

from agent.schemas.tool_output import ToolOutput
from agent.tools.check_combination import check_combination

# 이름 → ingredient rxcui
_RXCUI = {"acetaminophen": "161", "codeine": "2670", "epoetin alfa": "105694",
          "gadodiamide": "92109"}


def _handler(brands_concepts, *, fail_brands=False, unknown=()):
    """rxcui.json / brands.json 을 흉내 내는 핸들러."""
    def h(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/rxcui.json"):
            name = request.url.params.get("name", "").lower()
            if name in unknown or name not in _RXCUI:
                return httpx.Response(200, json={"idGroup": {}})
            return httpx.Response(200, json={"idGroup": {"rxnormId": [_RXCUI[name]]}})
        if path.endswith("/brands.json"):
            if fail_brands:
                return httpx.Response(503, text="down")
            group = {"conceptProperties": brands_concepts} if brands_concepts else {}
            return httpx.Response(200, json={"brandGroup": group})
        return httpx.Response(404, json={})
    return httpx.Client(transport=httpx.MockTransport(h), base_url="http://rxnav")


def test_licensed_combination_found():
    brands = [{"rxcui": "214012", "name": "Tylenol with Codeine", "tty": "SBD"}]
    out = check_combination(["acetaminophen", "codeine"], _handler(brands))
    assert out.status == "success"
    assert out.data["is_licensed_combination"] is True
    assert out.data["rxcui"] == "214012"
    assert set(out.data["combination"]) == {"acetaminophen", "codeine"}
    assert out.sources == [{"type": "rxnorm", "ref": "rxcui=214012"}] or \
        [s.model_dump() for s in out.sources] == [{"type": "rxnorm", "ref": "rxcui=214012"}]


def test_no_brand_means_not_confirmed_combination():
    out = check_combination(["epoetin alfa", "gadodiamide"], _handler([]))
    assert out.status == "success"
    assert out.data["is_licensed_combination"] is False
    assert out.data["rxcui"] is None and out.data["combination"] == []
    assert out.sources == []
    assert any("확인 안 됨" in c for c in out.caveats)


def test_fewer_than_two_ingredients_is_no_data():
    out = check_combination(["acetaminophen"], _handler([]))
    assert out.status == "no_data"
    assert "2개 미만" in out.caveats[0]
    # 중복/빈값은 하나로 접힌다
    assert check_combination(["acetaminophen", " Acetaminophen ", ""], _handler([])).status == "no_data"


def test_unresolved_ingredients_is_no_data():
    out = check_combination(["madeupdrugone", "madeupdrugtwo"],
                            _handler([], unknown=("madeupdrugone", "madeupdrugtwo")))
    assert out.status == "no_data"
    assert "식별" in out.caveats[0]


def test_source_type_rxnorm_validates_against_envelope():
    brands = [{"rxcui": "214012", "name": "X", "tty": "SBD"}]
    out = check_combination(["acetaminophen", "codeine"], _handler(brands))
    # 봉투로 되돌려 파싱돼야 함(통합의 인용검증이 재검증할 때)
    assert ToolOutput(**out.model_dump()).sources[0].type == "rxnorm"


def _refuse(r):
    raise httpx.ConnectError("refused")


@pytest.mark.parametrize("client_factory", [
    lambda: _handler([], fail_brands=True),
    lambda: httpx.Client(transport=httpx.MockTransport(_refuse), base_url="http://rxnav"),
])
def test_rxnav_failure_is_error(client_factory):
    dumped = check_combination(["acetaminophen", "codeine"], client_factory()).model_dump()
    assert dumped["status"] == "error"
    assert dumped["data"] is None and dumped["caveats"] == [] and dumped["error"]
