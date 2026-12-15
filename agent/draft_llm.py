"""실 LLM 보고서 작성기 — workflow.py 의 _draft_mock 자리에 끼우는 draft_fn.

    from agent.draft_llm import make_llm_draft
    run_dossier(ing, pt, draft_fn=make_llm_draft("claude-opus-5-5"))

모델이 §2-④ 6항목 보고서(SignalDossier)를 구조화 출력으로 쓴다. 핵심 제약:
모든 수치·PMID 는 **제공된 툴 출력 JSON 안의 값만** 인용(cited)해야 한다 — 지어내면
verify_citations 가 잡는다(= 환각률 측정).

인증: ANTHROPIC_API_KEY 또는 `ant auth login`. 실 API 호출이라 비용 발생.
"""

from __future__ import annotations

import json
from typing import Callable

import anthropic

from agent import tracing

from agent.schemas.report import SignalDossier
from agent.schemas.tool_output import ToolOutput

_SYSTEM = """\
너는 의약품 안전성 신호 검토 보고서를 쓰는 어시스턴트다. 아래 '툴 출력'(JSON)에 담긴
값만 근거로 쓴다. 규칙:
- 모든 수치·PMID 는 반드시 제공된 툴 출력 안에 실제로 있는 값이어야 한다. 없는 값은 쓰지 마라.
- 각 섹션의 cited[] 에는 그 문장이 쓴 (tool, field, value) 를 정확히 적는다. value 는 툴 출력의 값 그대로.
- 근거가 없는 항목은 body 에 "자료 부족"이라고 쓰고 cited 는 비운다.
- FAERS 는 발생률·인과 확정 자료가 아니다. 통계적 신호를 인과로 단정하지 마라.
- verdict 는 제안일 뿐이며 최종 판정은 담당자가 한다.
한국어로 간결하게 작성한다."""


_DOSSIER_TOOL = {
    "name": "submit_dossier",
    "description": "6항목 안전성 신호 검토 보고서(SignalDossier)를 제출한다.",
    "input_schema": SignalDossier.model_json_schema(),
}


def _extract(resp) -> SignalDossier:
    """tool_use 입력 우선, 없으면 텍스트 속 JSON(``` 펜스 허용)을 검증."""
    for b in resp.content:
        if b.type == "tool_use":
            return SignalDossier.model_validate(b.input)
    text = "".join(b.text for b in resp.content if b.type == "text")
    i, j = text.find("{"), text.rfind("}")
    if i < 0 or j <= i:
        raise ValueError(f"JSON 없음 (stop_reason={resp.stop_reason}): {text[:80]!r}")
    return SignalDossier.model_validate_json(text[i:j + 1])


def make_llm_draft(model: str, effort: str = "medium") -> Callable:
    client = anthropic.Anthropic()

    def draft(ingredient: str, pt: str, outs: dict[str, ToolOutput],
              route: str, reason: str) -> SignalDossier:
        tool_json = {name: (o.data or {}) for name, o in outs.items() if o.status == "success"}
        sources = {name: [s.model_dump() for s in o.sources] for name, o in outs.items()
                   if o.status == "success"}
        prompt = (
            f"검토 대상: {ingredient} × {pt}\n"
            f"라우팅: {route} ({reason})\n\n"
            f"[툴 출력 JSON]\n{json.dumps(tool_json, ensure_ascii=False, indent=2)}\n\n"
            f"[출처]\n{json.dumps(sources, ensure_ascii=False, indent=2)}\n\n"
            "위 값만 근거로 6항목 보고서를 작성하라. ingredient·pt 는 위 값을 그대로.\n"
            "반드시 submit_dossier 툴을 호출해 제출하라. 다른 텍스트는 쓰지 마라."
        )
        # 팀 키는 게이트웨이 경유: output_config.format 은 무시되고(마크다운 반환),
        # 강제 tool_choice 는 400. → submit_dossier 툴 + auto + 텍스트 JSON 폴백 (2026-12-15 확인)
        with tracing.generation("draft", model=model,
                                input=[{"role": "system", "content": _SYSTEM},
                                       {"role": "user", "content": prompt}]) as gen:
            resp = client.messages.create(
                model=model,
                max_tokens=16000,
                output_config={"effort": effort},
                system=_SYSTEM,
                messages=[{"role": "user", "content": prompt}],
                tools=[_DOSSIER_TOOL],
                # 게이트웨이가 강제 tool_choice(tool/any)를 거부 → auto + 지시 + 텍스트 JSON 폴백
                tool_choice={"type": "auto"},
            )
            gen.update(output=[b.model_dump() for b in resp.content],
                       usage_details={"input": resp.usage.input_tokens,
                                      "output": resp.usage.output_tokens},
                       metadata={"effort": effort, "stop_reason": resp.stop_reason})
        d = _extract(resp)
        # usage 를 비교 스크립트가 읽을 수 있게 붙여둔다(스키마 외 속성)
        object.__setattr__(d, "_usage", resp.usage)
        return d

    return draft
