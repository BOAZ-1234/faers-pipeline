"""⑤ check_fda_label — openFDA 의약품 라벨로 '기존 인지' 여부 + 약 기본정보.

이 PT 가 라벨의 '이상반응(adverse_reactions)' 에 이미 적혀 있나(있으면 기존 인지, 없으면
신규 후보). 적응증·약물계열도 같은 라벨에서 가져와 보고서 도입에 쓴다(⑥ drug_profile 과 역할 분담).

주의: 라벨에 없다고 새 부작용으로 '확정' 못 하고, 등재돼 있다고 인과관계가 확정된 것도 아니다.
"""

from __future__ import annotations

from typing import Optional

import httpx
from pydantic import BaseModel

from agent import config
from agent.schemas.tool_output import Source, ToolOutput, error, no_data, success
from agent.tools._external import ExternalFailure, get_json


class FdaLabel(BaseModel):
    on_label: bool                      # 이 PT 가 라벨 이상반응란에 있나(문자열 포함 매칭)
    effective_time: Optional[str]       # 라벨 발효일(YYYYMMDD)
    indication: Optional[str]           # 적응증(indications_and_usage 첫 단락, 길면 자름)
    pharm_class: list[str]              # 약물계열(openfda.pharm_class_epc)


# openFDA 가 '매칭 없음'을 알리는 404 본문. 그 외 비200 은 조회 실패로 본다.
_NOT_FOUND = "NOT_FOUND"
_MAX_INDICATION = 500


def _first_text(block) -> Optional[str]:
    """openFDA 라벨 필드는 거의 문자열 배열이다. 첫 원소를 쓰되 없으면 None."""
    if isinstance(block, list) and block and isinstance(block[0], str):
        return block[0]
    if isinstance(block, str):
        return block
    return None


def _pt_on_label(pt: str, adverse: object) -> bool:
    """PT 가 이상반응 본문에 문자열로 들어 있나. 대소문자 무시, 단순 포함 매칭."""
    if isinstance(adverse, list):
        text = " ".join(x for x in adverse if isinstance(x, str))
    elif isinstance(adverse, str):
        text = adverse
    else:
        return False
    return pt.strip().lower() in text.lower()


def _caveats(on_label: bool) -> list[str]:
    out = [
        "라벨 미등재(on_label=false)가 '부작용 아님'을 뜻하지 않음; 등재도 인과관계 확정이 아님",
        "on_label 은 PT 문자열을 라벨 이상반응란에서 단순 포함 검색한 결과 — 동의어·표현 차이로 놓칠 수 있음",
        "가장 최근 라벨 1건만 조회(limit=1)",
    ]
    return out


def check_fda_label(ingredient: str, pt: str,
                    client: Optional[httpx.Client] = None) -> ToolOutput:
    tool = "check_fda_label"
    params = {"search": f'openfda.generic_name:"{ingredient}"', "limit": 1}
    try:
        status, body = get_json(config.OPENFDA_LABEL_URL, params, client, config.EXTERNAL_TIMEOUT)
    except ExternalFailure as exc:
        return error(tool, str(exc))

    if status == 404 and isinstance(body, dict) \
            and (body.get("error") or {}).get("code") == _NOT_FOUND:
        return no_data(tool, f"openFDA 라벨에 없는 성분: {ingredient}")
    if status != 200:
        return error(tool, f"openFDA {status}")
    if not isinstance(body, dict):
        return error(tool, "openFDA 응답 형식 오류")

    results = body.get("results")
    if not isinstance(results, list) or not results or not isinstance(results[0], dict):
        return no_data(tool, f"openFDA 라벨 결과 없음: {ingredient}")

    label = results[0]
    openfda = label.get("openfda") if isinstance(label.get("openfda"), dict) else {}
    on_label = _pt_on_label(pt, label.get("adverse_reactions"))
    indication = _first_text(label.get("indications_and_usage"))
    if indication and len(indication) > _MAX_INDICATION:
        indication = indication[:_MAX_INDICATION].rstrip() + "…"
    pharm_class = [x for x in (openfda.get("pharm_class_epc") or []) if isinstance(x, str)]
    effective_time = _first_text(label.get("effective_time"))

    data = FdaLabel(on_label=on_label, effective_time=effective_time,
                    indication=indication, pharm_class=pharm_class)
    source = Source(type="openfda_label",
                    ref=f"openfda.generic_name={ingredient} / effective_time={effective_time}")
    return success(tool, data, [source], _caveats(on_label))
