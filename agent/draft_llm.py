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
from typing import Callable, Optional

import anthropic

from agent import tracing

from agent.schemas.report import SignalDossier
from agent.schemas.tool_output import ToolOutput

_SYSTEM = """\
너는 의약품 안전성 신호 검토 보고서를 쓰는 어시스턴트다. 아래 '툴 출력'(JSON)에 담긴
값만 근거로 쓴다. 규칙:
- 모든 수치·PMID 는 반드시 제공된 툴 출력 안에 실제로 있는 값이어야 한다. 없는 값은 쓰지 마라.
- 각 섹션의 cited[] 에는 그 문장이 쓴 (tool, field, value) 를 정확히 적는다. value 는 툴 출력의 값 그대로.
- body 에 쓴 숫자는 전부 툴 출력 값 그대로(반올림·% 변환 금지) 쓰고, 그 섹션 cited[] 에 넣는다.
  종합 평가에도 동일한 규칙을 적용한다. 다른 섹션에서 쓴 수치를 다시 쓰면 해당 섹션에도 인용한다.
  verdict_reason에는 숫자를 쓰지 마라.
- 시계열 행은 series[0].a 또는 series[분기라벨].a처럼 배열 인덱스나 실제 quarter_label로 인용한다.
  본문에서 시점을 쓸 때는 해당 행에 붙은 quarter_label을 그대로 사용한다. 별도 시점을 인용할 때는
  first_quarter_label 또는 series[0].quarter_label과 같이 정확한 필드명을 쓴다.
- 병용약 행은 top_comeds[0].co_count 또는 top_comeds[성분명].co_count처럼 정확한 행과 필드를 인용한다.
- '해석 주의사항'(caveats)에 적힌 범위·분모 제약을 어기는 해석을 하지 마라(예: 성분 전체 집계를
  이 PT 쌍의 값처럼 쓰지 말 것). 관련 섹션 body에 그 제약을 함께 적되, 주의사항에만 있는 숫자는
  옮기지 말고 서술로 설명한다(예: 연 단위 체크포인트이며 포착 시점과 리드타임은 근사치다).
- 라벨 등재 여부가 null이면 확인 불가로 쓴다. 경고란의 일치는 이상반응란 등재와 구분한다.
- 병용약 근거는 도구 키의 성분을 확인하고 대상 성분의 근거와 구분한다.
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


def make_llm_draft(model: str, effort: str = "medium", *, timeout: Optional[float] = None) -> Callable:
    options = {"timeout": timeout, "max_retries": 0} if timeout is not None else {}
    client = anthropic.Anthropic(**options)

    def draft(ingredient: str, pt: str, outs: dict[str, ToolOutput],
              route: str, reason: str, feedback: Optional[list[str]] = None) -> SignalDossier:
        tool_json = {name: (o.data or {}) for name, o in outs.items() if o.status == "success"}
        sources = {name: [s.model_dump() for s in o.sources] for name, o in outs.items()
                   if o.status == "success"}
        # caveats = 값의 범위·분모 같은 해석 제약. 빠지면 숫자만 보고 잘못 해석해도 인용검증은 통과한다.
        # no_data/error 툴도 사유를 넘겨 '자료 부족'의 이유를 쓸 수 있게 한다.
        caveats = {name: {"status": o.status, "caveats": o.caveats,
                          **({"error": o.error} if getattr(o, "error", None) else {})}
                   for name, o in outs.items() if o.caveats or o.status != "success"}
        prompt = (
            f"검토 대상: {ingredient} × {pt}\n"
            f"라우팅: {route} ({reason})\n\n"
            f"[툴 출력 JSON]\n{json.dumps(tool_json, ensure_ascii=False, indent=2)}\n\n"
            f"[출처]\n{json.dumps(sources, ensure_ascii=False, indent=2)}\n\n"
            f"[해석 주의사항(caveats) — 반드시 반영]\n{json.dumps(caveats, ensure_ascii=False, indent=2)}\n\n"
            "위 값만 근거로 6항목 보고서를 작성하라. ingredient·pt 는 위 값을 그대로.\n"
            "반드시 submit_dossier 툴을 호출해 제출하라. 다른 텍스트는 쓰지 마라."
        )
        if feedback:
            prompt += ("\n\n[직전 작성본의 인용검증 위반 — 이것들을 고쳐서 다시 작성]\n"
                       + "\n".join(f"- {v}" for v in feedback))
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
