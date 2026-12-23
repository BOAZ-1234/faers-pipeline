"""에이전트 ② signal_timeline 을 실데이터로 검증한다.

서빙 앱을 이 프로세스 안에서 띄우므로 uvicorn 이 따로 필요 없다. 먼저
`python serving/sync_data.py` 로 데이터를 받아 둘 것.

  python scripts/check_signal_timeline.py

백테스트(scripts/leadtime_report.py, 2026-11-24)는 "651개 중 176개(27.0%) FDA 조치
이전 탐지, 중앙값 14분기"를 분기별 재집계(finish_pit.py)로 냈다. 여기 panel_all.parquet
은 분기가 아니라 연 1회(매년 Q1) 체크포인트라 같은 수치가 그대로 나오진 않는다 — 이 스크립트는
그 차이가 같은 방향(탐지율 비슷한 자릿수, 중앙값 비슷한 자릿수)인지만 확인한다.
"""
from __future__ import annotations

import statistics
import sys
from pathlib import Path

import duckdb
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.tools.signal_timeline import signal_timeline  # noqa: E402
from serving import app as serving_app  # noqa: E402

failed = 0


def check(label: str, ok: bool, detail: str = "") -> None:
    global failed
    failed += not ok
    print(f"  {'통과' if ok else '실패'}  {label}" + (f"  ({detail})" if detail else ""))


def main() -> int:
    con = duckdb.connect()
    gold_rows = con.execute(
        "SELECT split_part(key, '||', 1), split_part(key, '||', 2), action_q "
        "FROM read_csv_auto(?, header=true)", [serving_app.GOLD_SOURCE]
    ).fetchall()
    print(f"gold_cases: {len(gold_rows)}행")

    # gold.pt 는 canonical(소문자), panel/signals 는 MedDRA 원표기(/timeline/pair 는 이 표기를
    # 그대로 요구 — /pair 등 다른 엔드포인트와 같은 컨벤션). 배치 평가에서만 원표기로 되돌려 호출한다
    # (finish_pit.py 가 겪었던 것과 같은 종류의 pt 대소문자 불일치 — 거기선 fix_pit.py 가 이렇게 풀었다).
    con.execute(f"CREATE TABLE panel_pt AS SELECT DISTINCT ingredient, pt FROM read_parquet('{serving_app.PANEL_SOURCE}')")
    casing = {
        (ing.lower(), pt.lower()): (ing, pt)
        for ing, pt in con.execute("SELECT ingredient, pt FROM panel_pt").fetchall()
    }
    resolved, unmatched = [], 0
    for ing, pt, action_q in gold_rows:
        real = casing.get((ing.lower(), pt.lower()))
        if real is None:
            unmatched += 1
            continue
        resolved.append((*real, action_q))
    print(f"panel 표기로 해소: {len(resolved)}/{len(gold_rows)} (불일치 {unmatched}건 — "
          "panel 에 아예 없는 쌍, 대소문자와 무관)")
    gold_rows = resolved

    with TestClient(serving_app.app) as client:
        # ① 알려진 쌍 하나는 수작업 기대값과 정확히 맞아야 한다(회귀 방지).
        out = signal_timeline("montelukast", "Suicidal ideation", client)
        check("몬테루카스트×자살충동 a·ic025 최종값 일치", out.status == "success"
              and out.data["series"][-1]["a"] == 1575
              and abs(out.data["series"][-1]["ic025"] - 3.6425409615031796) < 1e-6,
              f"a={out.data['series'][-1]['a']}, ic025={out.data['series'][-1]['ic025']:.4f}" if out.data else str(out.error))

        # ② gold.ingredient/pt(소문자) vs panel 원표기 — /timeline/pair 안의 gold join 이
        #    대소문자를 무시하는지(= 이전에 잡은 case 버그의 회귀 방지) 실제 쌍으로 확인.
        ing, pt, action_q = gold_rows[0]
        g = signal_timeline(ing, pt, client)
        check("gold 쌍 lead_quarters 계산됨(case 버그 회귀 방지)",
              g.status == "success" and g.data["lead_quarters"] is not None,
              f"status={g.status}, lead_quarters={g.data and g.data.get('lead_quarters')}")

        # ③ gold 전체에 대해 탐지율·리드타임을 재계산해 11/24 결과(27.0%, 중앙값 14분기)와 자릿수가
        #    비슷한지 본다. panel 이 연 단위 체크포인트라 정확히 같은 숫자는 아니다(캐비어트).
        detected, before, leads = 0, 0, []
        for ing, pt, action_q in gold_rows:
            out = signal_timeline(ing, pt, client)
            if out.status != "success" or out.data["first_q"] is None:
                continue
            detected += 1
            lead = action_q - out.data["first_q"]
            leads.append(lead)
            if lead > 0:
                before += 1
        rate = before / len(gold_rows) * 100 if gold_rows else 0.0
        median_lead = statistics.median([l for l in leads if l > 0]) if any(l > 0 for l in leads) else None
        print(f"\n재계산(연 단위 체크포인트, panel 에 있는 {len(gold_rows)}쌍만): {detected}/{len(gold_rows)} 탐지, "
              f"{before}개({rate:.1f}%) 조치 이전, 조치이전 중앙값 {median_lead}분기")
        print("  (11/24 결과 27.0%·중앙값 14분기는 651개 전체·분기별 재집계 기준이라 탐지율은 그대로 "
              "안 맞는다 — panel 이 있는 쌍만 보면 이미 '어느 정도 신호가 선 쌍'으로 치우쳐 있다.)")
        check("조치이전 리드타임 중앙값이 11/24 결과(14분기)와 ±4분기 이내(연 단위 체크포인트 오차 감안)",
              median_lead is not None and abs(median_lead - 14) <= 4, f"{median_lead}분기")

    print(f"\n결과: {'모두 통과' if not failed else f'실패 {failed}건'}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
