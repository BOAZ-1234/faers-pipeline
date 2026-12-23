"""⑤ check_fda_label — openFDA 의약품 라벨로 '기존 인지' 여부 + 약 기본정보.

이 PT 가 라벨의 이상반응란이나 경고란에 이미 적혀 있나(있으면 기존 인지, 없으면 신규 후보).
이상반응란이 있는 라벨 중 가장 최근 것을 본다. 그런 라벨이 없는 약(일반의약품 등)은 경고란만
확인하고, 거기에도 없으면 미등재가 아니라 확인 불가(on_label=None)로 둔다.
적응증·약물계열도 같은 라벨에서 가져와 보고서 도입에 쓴다(⑥ drug_profile 과 역할 분담).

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
    on_label: Optional[bool]            # 이 PT 가 라벨에 있나(문자열 포함 매칭). None=확인 불가
    matched_section: Optional[str]      # PT 를 찾은 라벨 항목(SECTIONS 중 하나)
    effective_time: Optional[str]       # 라벨 발효일(YYYYMMDD)
    indication: Optional[str]           # 적응증(indications_and_usage 첫 단락, 길면 자름)
    pharm_class: list[str]              # 약물계열(openfda.pharm_class_epc)


# openFDA 가 '매칭 없음'을 알리는 404 본문. 그 외 비200 은 조회 실패로 본다.
_NOT_FOUND = "NOT_FOUND"
_MAX_INDICATION = 500
# PT 를 찾아볼 라벨 항목. 이상반응란을 먼저 본다.
SECTIONS = ("adverse_reactions", "boxed_warning", "warnings_and_cautions", "warnings")


def _first_text(block) -> Optional[str]:
    """openFDA 라벨 필드는 거의 문자열 배열이다. 첫 원소를 쓰되 없으면 None."""
    if isinstance(block, list) and block and isinstance(block[0], str):
        return block[0]
    if isinstance(block, str):
        return block
    return None


def _text(block) -> str:
    if isinstance(block, list):
        return " ".join(x for x in block if isinstance(x, str))
    return block if isinstance(block, str) else ""


def _find_pt(pt: str, label: dict) -> tuple[Optional[bool], Optional[str]]:
    """(등재 여부, 찾은 항목). 대소문자 무시, 단순 포함 매칭."""
    needle = pt.strip().lower()
    for section in SECTIONS:
        if needle in _text(label.get(section)).lower():
            return True, section
    # 이상반응란이 없는 라벨은 PT 가 없어도 '미등재'라고 말할 근거가 못 된다.
    return (False if _text(label.get("adverse_reactions")).strip() else None), None


def _caveats(on_label: Optional[bool], section: Optional[str], name: Optional[str]) -> list[str]:
    out = [
        "라벨 미등재(on_label=false)가 '부작용 아님'을 뜻하지 않음; 등재도 인과관계 확정이 아님",
        "on_label 은 PT 문자열을 라벨 이상반응란·경고란에서 단순 포함 검색한 결과 — 동의어·표현 차이로 놓칠 수 있음",
        f"가장 최근 라벨 1건만 조회(라벨 성분명: {name or '표기 없음'}) — 복합제 라벨이면 다른 성분의 부작용일 수 있음",
    ]
    if on_label is None:
        out.append("이상반응란이 있는 라벨이 없어 등재 여부 확인 불가(on_label=null) — '미등재'로 해석하지 말 것")
    elif section and section != "adverse_reactions":
        out.append(f"이상반응란이 아니라 경고란({section})에서 찾음 — 부작용이 아니라 복용 전 주의 증상일 수 있음")
    return out


def _get_label(ingredient: str, client: Optional[httpx.Client], with_adverse: bool) -> Optional[dict]:
    """가장 최근 라벨 1건. 없으면 None, 조회 실패는 ExternalFailure."""
    search = f'openfda.generic_name:"{ingredient}"'
    if with_adverse:
        search += " AND _exists_:adverse_reactions"
    status, body = get_json(config.OPENFDA_LABEL_URL,
                            {"search": search, "sort": "effective_time:desc", "limit": 1},
                            client, config.EXTERNAL_TIMEOUT)
    if status == 404 and isinstance(body, dict) \
            and (body.get("error") or {}).get("code") == _NOT_FOUND:
        return None
    if status != 200:
        raise ExternalFailure(f"openFDA {status}")
    if not isinstance(body, dict):
        raise ExternalFailure("openFDA 응답 형식 오류")
    results = body.get("results")
    if not isinstance(results, list) or not results or not isinstance(results[0], dict):
        return None
    return results[0]


def check_fda_label(ingredient: str, pt: str,
                    client: Optional[httpx.Client] = None) -> ToolOutput:
    tool = "check_fda_label"
    try:
        label = _get_label(ingredient, client, True) or _get_label(ingredient, client, False)
    except ExternalFailure as exc:
        return error(tool, str(exc))

    if label is None:
        return no_data(tool, f"openFDA 라벨에 없는 성분: {ingredient}")

    openfda = label.get("openfda") if isinstance(label.get("openfda"), dict) else {}
    on_label, section = _find_pt(pt, label)
    indication = _first_text(label.get("indications_and_usage"))
    if indication and len(indication) > _MAX_INDICATION:
        indication = indication[:_MAX_INDICATION].rstrip() + "…"
    pharm_class = [x for x in (openfda.get("pharm_class_epc") or []) if isinstance(x, str)]
    effective_time = _first_text(label.get("effective_time"))

    data = FdaLabel(on_label=on_label, matched_section=section, effective_time=effective_time,
                    indication=indication, pharm_class=pharm_class)
    source = Source(type="openfda_label",
                    ref=f"openfda.generic_name={ingredient} / effective_time={effective_time}")
    return success(tool, data, [source], _caveats(on_label, section, _first_text(openfda.get("generic_name"))))
