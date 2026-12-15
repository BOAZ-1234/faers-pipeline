"""인용 검증 — 기획서 §2-⑤ / §6. LLM 이 아니라 코드가 강제한다.

보고서(SignalDossier)의 모든 Citation(tool, field, value) 가 실제로 그 툴의 ToolOutput.data
(또는 sources) 에 존재하는 값인지 대조한다. 하나라도 없으면 환각 → 실패 → 보고서 재생성.

핵심 규칙: '근거 없는 수치/PMID 는 보고서에 못 들어간다.'
"""

from __future__ import annotations

from agent.schemas.report import SignalDossier
from agent.schemas.tool_output import ToolOutput


def _values_of(out: ToolOutput) -> dict[str, set[str]]:
    """한 툴 출력에서 (field -> 허용 값 집합). 전부 문자열화해서 비교.

    중첩 값은 LLM 이 쓰는 여러 경로 표기로 모두 등록한다 — 예: hits[0].year 의 2007 은
      "hits"(최상위), "hits[0].year"(정확 경로), "hits.year"(인덱스 생략), "year"(말단 키)
    어느 field 로 인용해도 통과. 값은 반드시 그 툴 출력에 실재해야 한다는 규칙은 그대로.
    """
    allowed: dict[str, set[str]] = {}
    if out.status == "success" and out.data:
        for k, v in out.data.items():
            _index(v, top=k, path=k, loose=k, leaf=k, allowed=allowed)
    # sources 의 ref 도 인용 가능(PMID, effective_time 등)
    src_vals = {_norm(s.ref) for s in out.sources}
    for s in out.sources:
        # "PMID:123" 에서 123 도 매칭되게
        if ":" in s.ref:
            src_vals.add(_norm(s.ref.split(":", 1)[1]))
    allowed["__sources__"] = src_vals
    return allowed


def _index(v, *, top: str, path: str, loose: str, leaf: str,
           allowed: dict[str, set[str]]) -> None:
    if isinstance(v, dict):
        for k, x in v.items():
            _index(x, top=top, path=f"{path}.{k}", loose=f"{loose}.{k}", leaf=k, allowed=allowed)
    elif isinstance(v, (list, tuple)):
        for i, x in enumerate(v):
            _index(x, top=top, path=f"{path}[{i}]", loose=loose, leaf=leaf, allowed=allowed)
    elif v is not None:
        n = _norm(v)
        for key in {top, path, loose, leaf}:
            allowed.setdefault(key, set()).add(n)


def _norm(v) -> str:
    """값 표기 흔들림 흡수 — 비교 양쪽이 타입이 달라도(한쪽 float, 한쪽 str) 같게.

    0.84 == '0.84' == 0.840,  True == 'True' == 'true',  88.0 == '88.0' == 88.
    """
    if isinstance(v, bool):
        return str(v).lower()
    if isinstance(v, str):
        # 숫자 문자열이면 숫자로, 불리언 문자열이면 소문자로 — 타입 교차 비교 대응
        s = v.strip()
        low = s.lower()
        if low in ("true", "false"):
            return low
        try:
            return _norm(float(s)) if ("." in s or "e" in low) else str(int(s))
        except ValueError:
            return s
    if isinstance(v, float):
        if v.is_integer():
            return str(int(v))
        return ("%.6f" % v).rstrip("0").rstrip(".")
    return str(v).strip()


class CitationError(BaseException):
    """verify 실패. graph 는 이걸 잡아 보고서 재생성으로 돌아간다."""


def verify(dossier: SignalDossier, tool_outputs: dict[str, ToolOutput]) -> list[str]:
    """위반 목록을 돌려준다(빈 리스트 = 통과). 통합에서 비면 emit, 아니면 재생성."""
    # 툴별 허용값 미리 계산
    allowed = {name: _values_of(out) for name, out in tool_outputs.items()}
    violations: list[str] = []

    sections = [
        dossier.signal_summary, dossier.temporal_trend, dossier.comparison_context,
        dossier.case_characteristics, dossier.known_and_literature, dossier.assessment,
    ]
    for sec in sections:
        for c in sec.cited:
            tool_vals = allowed.get(c.tool)
            if tool_vals is None:
                violations.append(f"[{c.tool}] 출력 자체가 없음 — 인용 {c.field}={c.value}")
                continue
            want = _norm(c.value)
            field_set = tool_vals.get(c.field, set())
            if want in field_set or want in tool_vals.get("__sources__", set()):
                continue
            violations.append(f"[{c.tool}.{c.field}] 보고서 값 '{c.value}' 가 툴 출력에 없음")
    return violations
