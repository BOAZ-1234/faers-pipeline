"""모델 비교 — Opus 5.5 vs Sonnet 5.5 로 보고서를 쓰게 하고 품질·비용·속도 비교.

    ANTHROPIC_API_KEY=... python -m agent.compare_models
    (또는 `ant auth login` 후 그냥 실행)

채점 축:
  schema_ok   : SignalDossier 구조화 출력이 파싱됐나 (parse 성공 = 스키마 준수)
  citations   : verify_citations 통과? (위반 0 = 환각 0) ← 이 작업의 핵심 지표
  verdict     : 판정 제안이 라우팅과 합치하나 (간이 확인)
  $, latency  : 토큰×단가, 응답 시간

실 API 호출 → 비용 발생. 신호 2건 × 2모델 = 4콜(+ 재생성 시 더).
"""

from __future__ import annotations

import time

from agent.draft_llm import make_llm_draft
from agent.evaluation.verify_citations import verify
from agent.graph.workflow import TOOLS, run_dossier

# 캐시 2026-11-03 가격 ($/1M)
PRICE = {
    "claude-opus-5-5":   (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
}
CASES = [
    ("gadodiamide", "Nephrogenic systemic fibrosis"),
    ("acetaminophen", "Nausea"),
]


def _cost(model: str, usage) -> float:
    pin, pout = PRICE[model]
    return (usage.input_tokens * pin + usage.output_tokens * pout) / 1_000_000


def run_one(model: str, ing: str, pt: str) -> dict:
    raw = make_llm_draft(model)
    attempts: list[list[str]] = []   # 회차별 인용검증 위반 (최종본은 strip 으로 가려지므로 원본을 잰다)
    usages = []

    def draft(i, p, outs, route, reason, feedback=None):
        d = raw(i, p, outs, route, reason, feedback=feedback)
        attempts.append(verify(d, outs))
        usages.append(getattr(d, "_usage", None))
        return d

    t0 = time.time()
    try:
        d = run_dossier(ing, pt, draft_fn=draft)
    except Exception as exc:  # parse 실패(스키마 위반)·API 오류 등
        return {"schema_ok": False, "err": f"{type(exc).__name__}: {exc}"}
    dt = time.time() - t0
    us = [u for u in usages if u]
    return {
        "schema_ok": True,
        "first_ok": bool(attempts) and not attempts[0],
        "n_drafts": len(attempts),
        "stripped": bool(attempts) and bool(attempts[-1]),
        "violations": attempts[0] if attempts else [],
        "verdict": d.verdict,
        "latency_s": round(dt, 1),
        "cost_usd": round(sum(_cost(model, u) for u in us), 5),
        "in_tok": sum(u.input_tokens for u in us),
        "out_tok": sum(u.output_tokens for u in us),
    }


def main() -> None:
    for model in PRICE:
        print("#" * 72)
        print(f"# {model}")
        tot_cost = 0.0
        for ing, pt in CASES:
            r = run_one(model, ing, pt)
            print(f"\n  {ing} × {pt}")
            if not r["schema_ok"]:
                print(f"    ❌ 스키마 실패: {r['err']}")
                continue
            print(f"    스키마   : ✅ 파싱됨")
            print(f"    1회차 인용: {'✅ 통과(환각0)' if r['first_ok'] else '❌ ' + '; '.join(r['violations'][:6])}")
            print(f"    작성 횟수: {r['n_drafts']}  | 최종 strip: {'예(자료 부족 처리)' if r['stripped'] else '아니오'}")
            print(f"    판정     : {r['verdict']}")
            print(f"    비용/속도: ${r['cost_usd']} ({r['in_tok']}+{r['out_tok']}tok) / {r['latency_s']}s")
            tot_cost += r["cost_usd"] or 0
        print(f"\n  → {model} 합계 비용: ${round(tot_cost, 5)}")
    print("#" * 72)
    print("판단: 1회차 인용검증(환각0) 이 둘 다 통과하면 → 싼 쪽(Sonnet) 채택. "
          "Sonnet 이 인용검증/판정에서 밀리면 → Opus.")


if __name__ == "__main__":
    main()
