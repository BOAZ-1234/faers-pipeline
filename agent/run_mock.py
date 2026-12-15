"""Mock 전체 흐름 데모 — 신호 3건을 돌려 보고서가 나오는지 본다.

    python -m agent.run_mock

실 툴 없이 통합 흐름(라우팅·조건부 외부·보고서·인용검증)이 끝까지 도는지 확인용.
"""

from __future__ import annotations

from agent.evaluation.verify_citations import verify
from agent.graph.workflow import TOOLS, run_dossier

CASES = [
    ("gadodiamide", "Nephrogenic systemic fibrosis"),  # 강한 신규 후보(리드타임)
    ("acetaminophen", "Nausea"),                        # 유효하지만 흔한 신호
    ("weakdrug", "Headache"),                           # 약한 신호 → 조기 종료
    ("somedrug", "Off label use"),                      # 행정항목 → SKIP
]


def main() -> None:
    for ing, pt in CASES:
        d = run_dossier(ing, pt)
        outs = {n: f(ing, pt) for n, f in TOOLS.items()}
        viol = verify(d, outs)
        print("=" * 70)
        print(f"{ing} × {pt}")
        print(f"  판정 제안 : {d.verdict}  | 약신호단축={d.short_circuited}")
        print(f"  사유      : {d.verdict_reason}")
        print(f"  요약      : {d.signal_summary.body}")
        print(f"  추이      : {d.temporal_trend.body}")
        print(f"  기존인지  : {d.known_and_literature.body}")
        print(f"  인용검증  : {'✅ 통과' if not viol else '❌ ' + '; '.join(viol)}")
    print("=" * 70)


if __name__ == "__main__":
    main()
