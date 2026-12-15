"""에이전트 내부 툴(①③④⑥⑦)을 실제 데이터로 검증한다.

서빙 앱을 이 프로세스 안에서 띄우므로 uvicorn 이 따로 필요 없다. 비교 기준값은 API 를 거치지 않고
순위표 파일에서 직접 계산한다. 먼저 `python serving/sync_data.py` 로 데이터를 받아 둘 것.

  python scripts/check_agent_tools.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import duckdb
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.tools.case_features import case_features  # noqa: E402
from agent.tools.case_list import case_list  # noqa: E402
from agent.tools.compare_context import compare_context  # noqa: E402
from agent.tools.drug_profile import drug_profile  # noqa: E402
from agent.tools.signal_detail import signal_detail  # noqa: E402
from serving import app as serving_app  # noqa: E402

KNOWN = ("gadodiamide", "Nephrogenic systemic fibrosis")
KR_SAMPLES = {"acetaminophen": "타이레놀", "ibuprofen": "애드빌", "atorvastatin": "리피토",
              "metformin": "글루코파지", "amlodipine": "노바스크"}
failed = 0


def check(label: str, ok: bool, detail: str = "") -> None:
    global failed
    failed += not ok
    print(f"  {'통과' if ok else '실패'}  {label}" + (f"  ({detail})" if detail else ""))


def same(x, y) -> bool:
    if x is None or y is None:
        return x is None and (y is None or y != y or y in (float("inf"), float("-inf")))
    x, y = float(x), float(y)
    return abs(x - y) <= 1e-9 * max(1, abs(x))


def main() -> int:
    con = duckdb.connect()
    scores = serving_app.SOURCE
    cur = con.execute("select * from read_parquet(?) limit 0", [scores])
    cols = [d[0] for d in cur.description]
    print("순위표에 없는 컬럼:", [c for c in ("death_frac", "dechal_frac", "rechal_frac", "recency", "score_c2",
                                          "rank_c2", "solo_case_count", "combo_case_count") if c not in cols] or "없음")
    pairs = [KNOWN] + con.execute(
        "select ingredient, pt from read_parquet(?) where a >= 3 and ic025 > 0 "
        "order by hash(ingredient || '|' || pt) limit 8", [scores]).fetchall()
    pairs += con.execute(
        "select ingredient, pt from read_parquet(?) where ic025 > 0 order by a desc, 1, 2 limit 1", [scores]).fetchall()
    below = con.execute(
        "select ingredient, pt from read_parquet(?) where a < 3 order by hash(ingredient || '|' || pt) limit 1",
        [scores]).fetchone()
    has_cases = serving_app.CASE_LIST_SOURCE.startswith("s3://") or Path(serving_app.CASE_LIST_SOURCE).exists()

    with TestClient(serving_app.app) as client:
        for ing, pt in pairs:
            print(f"\n{ing} × {pt}")
            t0 = time.perf_counter()
            # 같은 PT 전체를 파일에서 읽어 파이썬으로 따로 계산
            rows = [dict(zip(cols, r)) for r in con.execute(
                "select * from read_parquet(?) where pt = ?", [scores, pt]).fetchall()]
            me = [r for r in rows if r["ingredient"] == ing]
            check("순위표에 한 행만 있음", len(me) == 1, f"{len(me)}행")
            if len(me) != 1:
                continue
            me = me[0]
            s = signal_detail(ing, pt, client)
            check("① signal_detail 값 일치", s.status == "success" and all(same(v, me.get(k)) for k, v in s.data.items()),
                  f"a={me['a']:,}, ic025={me['ic025']:.2f}")
            f = case_features(ing, pt, client)
            check("④ case_features 값 일치", f.status == "success" and all(same(v, me.get(k)) for k, v in f.data.items()),
                  f"death_frac={f.data and f.data['death_frac']}")
            c = compare_context(ing, pt, client)
            want = {
                "n_drugs": len(rows),
                "n_signal_drugs": sum(r["a"] >= 3 and r["ic025"] > 0 for r in rows),
                "rank": 1 + sum(r["a"] > me["a"] for r in rows),
                "rank_ic025": 1 + sum(r["ic025"] > me["ic025"] for r in rows),
            }
            check("③ compare_context 값 일치", c.status == "success" and all(c.data[k] == v for k, v in want.items()),
                  f"{want['n_drugs']:,}개 약 중 건수 {want['rank']:,}위, ic025 {want['rank_ic025']:,}위")
            if has_cases:
                t1 = time.perf_counter()
                o = case_list(ing, pt, client)
                ms = (time.perf_counter() - t1) * 1000
                ok = o.status == "success" and o.data["total_cases"] == me["a"] \
                    and len(o.data["cases"]) == min(me["a"], 100) \
                    and len({x["caseid"] for x in o.data["cases"]}) == len(o.data["cases"])
                check("⑦ case_list 건수 = a", ok, f"{o.data['total_cases']:,}건, {ms:.0f}ms" if o.data else str(o.error))

        print("\n자료 없음 처리")
        check("없는 쌍 → no_data", signal_detail("no-such-drug", "Nausea", client).status == "no_data")
        if has_cases and below:
            check("기준 미달 쌍 → no_data", case_list(*below, client).status == "no_data")

        print("\n⑥ drug_profile — 제품명이 성분과 맞는지 눈으로 확인")
        sets = dict(con.execute("select trim(raw_drug_name), lower(resolved_ingredient_set) from read_csv_auto(?, "
                                "header=true, all_varchar=true)", [serving_app.KFDA_SOURCE]).fetchall())
        for ing, brand in KR_SAMPLES.items():
            d = drug_profile(ing, client)
            if not d.data:
                check(ing, False, str(d.caveats or d.error))
                continue
            # 대표로 나온 이름마다, 성분이 전부 이 성분(또는 그 염)인 제품이 실제로 있어야 한다
            ok = all(any(p.startswith(name) and all((x.strip() + " ").startswith(ing + " ") for x in s.split("|"))
                         for p, s in sets.items() if s) for name in d.data["kr_products"])
            check(f"{ing} 단일제만 나옴", ok, f"{d.data['n_kr_products']:,}품목: {', '.join(d.data['kr_products'])}"
                  f" / {brand} {'있음' if any(brand in n for n in d.data['kr_products']) else '없음'}")

        if has_cases:
            print("\n⑦ 개별 신고 예시 —", " × ".join(KNOWN))
            o = case_list(*KNOWN, client, limit=3)
            for x in (o.data or {}).get("cases", []):
                print("  ", x)

    if not has_cases:
        print("\n⑦ case_list.parquet 이 없어 건너뜀")
    print(f"\n결과: {'모두 통과' if not failed else f'실패 {failed}건'}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
