"""인용 검증 — 기획서 §2-⑤ / §6. LLM 이 아니라 코드가 강제한다.

보고서(SignalDossier)의 모든 Citation(tool, field, value) 가 실제로 그 툴의 ToolOutput.data
(또는 sources) 에 존재하는 값인지 대조한다. 하나라도 없으면 환각 → 실패 → 보고서 재생성.

또 섹션 본문(body)에 적힌 숫자는 전부 그 섹션의 cited[] 값과 맞아야 한다 — 인용을 빼먹거나,
맞는 인용을 달고 본문엔 다른 숫자를 쓰는 경우도 위반이다.

핵심 규칙: '근거 없는 수치/PMID 는 보고서에 못 들어간다.'
"""

from __future__ import annotations

import re
from collections import Counter

from agent.schemas.report import Citation, Section, SignalDossier
from agent.schemas.tool_output import ToolOutput


_ROW_KEYS = {
    ("signal_timeline", "series"): "quarter_label",
    ("comedication", "top_comeds"): "ingredient",
}
_SERIES_ROW = re.compile(r"^(series\[[^\]]+\])\.")


def _values_of(out: ToolOutput) -> dict[str, set[str]]:
    """한 툴 출력에서 (field -> 허용 값 집합). 전부 문자열화해서 비교.

    중첩 값은 LLM 이 쓰는 여러 경로 표기로 모두 등록한다 — 예: hits[0].year 의 2007 은
      "hits"(최상위), "hits[0].year"(정확 경로), "hits.year"(인덱스 생략), "year"(말단 키)
    어느 field 로 인용해도 통과. 값은 반드시 그 툴 출력에 실재해야 한다는 규칙은 그대로.
    """
    allowed: dict[str, set[str]] = {}
    if out.status == "success" and out.data:
        for k, v in out.data.items():
            _index(v, top=k, path=k, loose=k, leaf=k, allowed=allowed,
                   row_key=_ROW_KEYS.get((out.tool, k)))
    # sources 의 ref 도 인용 가능(PMID, effective_time 등)
    src_vals = {_norm(s.ref) for s in out.sources}
    for s in out.sources:
        # "PMID:123" 에서 123 도 매칭되게
        if ":" in s.ref:
            src_vals.add(_norm(s.ref.split(":", 1)[1]))
    allowed["__sources__"] = src_vals
    return allowed


def _index(v, *, top: str, path: str, loose: str, leaf: str,
           allowed: dict[str, set[str]], row_key: str | None = None) -> None:
    if isinstance(v, dict):
        for k, x in v.items():
            _index(x, top=top, path=f"{path}.{k}", loose=f"{loose}.{k}", leaf=k, allowed=allowed)
    elif isinstance(v, (list, tuple)):
        labels = [x.get(row_key) if row_key and isinstance(x, dict) else None for x in v]
        counts = Counter(label for label in labels if isinstance(label, str) and label)
        for i, (x, label) in enumerate(zip(v, labels)):
            _index(x, top=top, path=f"{path}[{i}]", loose=loose, leaf=leaf, allowed=allowed)
            if isinstance(label, str) and counts[label] == 1:
                _index(x, top=top, path=f"{path}[{label}]", loose=loose, leaf=leaf, allowed=allowed)
    else:
        # None 은 "null" 로 인용 가능(값이 비어 있다는 사실 자체가 툴 출력에 있음)
        n = "null" if v is None else _norm(v)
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
        if low in ("null", "none"):
            return "null"
        try:
            return _norm(float(s)) if ("." in s or "e" in low) else str(int(s))
        except ValueError:
            return s
    if isinstance(v, float):
        if v.is_integer():
            return str(int(v))
        return ("%.6f" % v).rstrip("0").rstrip(".")
    return str(v).strip()


# 분기 표기는 수치 근거로 검증한다. 지표명·식별자(IC025, v6)에 붙은 숫자는 제외한다.
_NUM = re.compile(r"(?<![A-Za-z0-9_.])(?:\d{4}Q[1-4]|[-−]?\d+(?:[.,]\d+)*)(?![A-Za-z0-9_])")


# 인용 없이 써도 되는 숫자 — **비교 문맥의 판정 기준값만** 허용한다("IC025가 0을 넘는", "a ≥ 3").
# 예전엔 0·1을 문맥 없이 통째로 면제해서 "사망 1건", "순위 1위" 같은 실제 값이 검증을 빠져나갔다(PR#88 리뷰).
_THRESHOLDS = {"0", "1", "3"}          # ic025>0, a>=3 게이트 등의 기준값
_CMP_BEFORE = re.compile(r"(>=?|<=?|≥|≤)\s*$")   # "=" 는 값 단언이라 제외
_CMP_AFTER = re.compile(r"^\s*(을|를|보다|이|가)?\s*(넘|초과|이상|이하|미만|over|above|below|or more)")


def _num_tokens(text: str):
    """본문 숫자 토큰 (정규화 값, 시작, 끝). 1,234 → 1234, −1.1 → -1.1."""
    for m in _NUM.finditer(text or ""):
        yield _norm(m.group(0).replace("−", "-").replace(",", "")), m.start(), m.end()


def numbers_in(text: str) -> set[str]:
    """본문에 적힌 수치들(정규화)."""
    return {n for n, _, _ in _num_tokens(text)}


def _is_threshold(text: str, n: str, start: int, end: int) -> bool:
    if n not in _THRESHOLDS:
        return False
    return bool(_CMP_BEFORE.search(text[max(0, start - 4):start])
                or _CMP_AFTER.match(text[end:end + 12]))


def uncited_numbers(text: str, cited: set[str]) -> list[str]:
    """본문 숫자 중 인용에 없고, 비교 문맥의 기준값도 아닌 것."""
    return sorted({n for n, a, b in _num_tokens(text)
                   if n not in cited and not _is_threshold(text, n, a, b)})


def _cited_numbers(cited: list[Citation]) -> set[str]:
    """인용 값에서 근거로 쓸 수 있는 숫자 표기와 분기."""
    out = set()
    for c in cited:
        out.add(_norm(c.value))
        out |= {_norm(t) for t in re.findall(r"\d+(?:\.\d+)?", str(c.value))}
    return out



def check_section(name: str, sec: Section, allowed: dict[str, dict[str, set[str]]]) -> list[str]:
    """섹션 하나 검증. ① 인용 값이 툴 출력에 실재 ② 본문 숫자가 전부 그 섹션 인용에 있음."""
    v: list[str] = []
    valid: list[Citation] = []
    referenced_quarters = set()
    for c in sec.cited:
        tool_vals = allowed.get(c.tool)
        if tool_vals is None:
            v.append(f"[{c.tool}] 출력 자체가 없음 — 인용 {c.field}={c.value}")
            continue
        want = _norm(c.value)
        if want in tool_vals.get(c.field, set()):
            valid.append(c)
            row = _SERIES_ROW.match(c.field) if c.tool == "signal_timeline" else None
            if row:
                # 시계열 행의 값이 검증됐으면 해당 행의 라벨로 분기와 연도도 확인한다.
                for label in tool_vals.get(f"{row.group(1)}.quarter_label", ()):
                    referenced_quarters.update((label, label[:4]))
        elif want in tool_vals.get("__sources__", set()):
            valid.append(c)
        else:
            v.append(f"[{c.tool}.{c.field}] 보고서 값 '{c.value}' 가 툴 출력에 없음")
    # 인용 없이 본문에만 쓴 숫자 = 근거 없는 주장 (인용은 맞게 달고 본문에 다른 값을 쓴 경우 포함)
    cited_numbers = _cited_numbers(valid) | referenced_quarters
    for n in uncited_numbers(sec.body, cited_numbers):
        v.append(f"[{name}] 본문 수치 '{n}' 에 대응하는 인용이 없음")
    return v


SECTIONS = ("signal_summary", "temporal_trend", "comparison_context",
            "case_characteristics", "known_and_literature", "assessment")


def build_allowed(tool_outputs: dict[str, ToolOutput]) -> dict[str, dict[str, set[str]]]:
    return {name: _values_of(out) for name, out in tool_outputs.items()}


def check_verdict_reason(dossier: SignalDossier) -> list[str]:
    """판정 문구는 인용 칸이 없으므로, 보고서 섹션 어딘가에 인용된 숫자만 쓸 수 있다."""
    all_cited: set[str] = set()
    for name in SECTIONS:
        all_cited |= _cited_numbers(getattr(dossier, name).cited)
    return [f"[verdict_reason] 본문 수치 '{n}' 에 대응하는 인용이 없음"
            for n in uncited_numbers(dossier.verdict_reason, all_cited)]


def verify(dossier: SignalDossier, tool_outputs: dict[str, ToolOutput]) -> list[str]:
    """위반 목록을 돌려준다(빈 리스트 = 통과). 통합에서 비면 emit, 아니면 재생성."""
    allowed = build_allowed(tool_outputs)
    violations: list[str] = []
    for name in SECTIONS:
        violations += check_section(name, getattr(dossier, name), allowed)
    violations += check_verdict_reason(dossier)
    return violations
