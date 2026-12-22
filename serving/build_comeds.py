"""병용약 집계(comeds.parquet) 사전 생성 — 에이전트 ⑧ comedication / GET /comeds 의 원천.

신호(성분 X × 반응 P)를 클릭할 때마다 6억 행(fct_case_drug_reaction)을 스캔할 수 없어서,
상위 신호마다 "그 신호 사례들에서 함께 보고된 성분 Top n"을 미리 집계해 둔다.

로직(기획서 §4 ⑧)
  C   = X 가 PS/SS 로 보고되고 P 가 함께 보고된 distinct caseid, a = |C|  (순위표 a 와 같아야 함)
  co  = C 안에서 함께 보고된 성분(role PS/SS/C, ingredient_set 분해, 자기 자신 제외)별 distinct caseid
  share       = co_count / a
  containment = co_count / (그 성분이 PS/SS/C 로 보고된 전체 사례 수)  ← 복합제·단짝 의심 신호
  has_signal·co_ic025·co_a = 순위표에서 (co_ingredient, P) 조회

세는 기준은 순위표와 같다: caseid별 최신판, role PS/SS(대상)·PS/SS/C(병용약), 성분 단위, 고유 caseid.
fct(6억 행)는 대상 caseid 로 먼저 semi-join 해 걸러낸 뒤 ingredient_set 을 분해한다(단일 패스).
전체를 분해하고 나서 거르면 6억 행을 다 펼치게 돼 느리다.

실행 (EC2, dev.duckdb 와 같은 사전 버전)
  python serving/build_comeds.py --db contracts/dbt/dev.duckdb --top 2000
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import duckdb

DATA_DIR = Path(__file__).resolve().parent / "data"
CO_ROLES = "('PS','SS','C')"   # 병용약: 의심+병용 전부(containment 분모도 같은 기준)


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def build_targets(con, scores: str, top: int) -> int:
    """집계할 신호 = 신호 기준 통과 쌍 중 rank_v6 상위 top 개 (순위표 parquet 에서)."""
    con.execute(
        """
        create or replace table targets as
        select ingredient, pt, a, rank_v6
        from read_parquet(?)
        where a >= 3 and ic025 > 0
        order by rank_v6
        limit ?
        """, [scores, top])
    return con.execute("select count(*) from targets").fetchone()[0]


def build_target_cases(con) -> tuple[int, int]:
    """대상 쌍마다 C(=caseid 집합). a 가 순위표와 다른 쌍 수도 센다(진단용, 중단은 안 함)."""
    con.execute(
        """
        create or replace table tcase as
        select distinct g.ingredient, g.pt, r.caseid
        from targets g
        join src.int_signal_case_drug d on d.ingredient = g.ingredient
        join src.int_signal_case_reac r on r.caseid = d.caseid and r.pt = g.pt
        """)
    con.execute(
        """
        create or replace table tcase_a as
        select ingredient, pt, count(*) as a_db from tcase group by all
        """)
    total, bad = con.execute(
        """
        select count(*),
               count(*) filter (where coalesce(t.a_db,0) <> g.a)
        from targets g left join tcase_a t using (ingredient, pt)
        """).fetchone()
    return total, bad


def build_co_counts(con) -> None:
    """C 안에서 함께 보고된 성분별 distinct caseid.

    fct 를 대상 caseid 집합으로 먼저 semi-join 해 걸러낸 뒤에만 ingredient_set 을 분해한다
    (전체 6억 행을 분해하지 않게 — 단일 패스)."""
    con.execute(
        f"""
        create or replace table ex as
        with hits as (
            select f.caseid, f.ingredient_set
            from src.fct_case_drug_reaction f
            semi join (select distinct caseid from tcase) tc on tc.caseid = f.caseid
            where f.role_cod in {CO_ROLES} and coalesce(f.ingredient_set, '') <> ''
        )
        select distinct caseid, trim(ing) as co
        from hits, unnest(string_split(ingredient_set, '|')) as t(ing)
        where trim(ing) <> ''
        """)
    con.execute(
        """
        create or replace table co_count as
        select c.ingredient, c.pt, ex.co, count(distinct ex.caseid)::bigint as co_count
        from tcase c join ex on ex.caseid = c.caseid
        where ex.co <> c.ingredient
        group by all
        """)


def pick_top(con, n: int) -> None:
    """쌍마다 co_count 상위 n 개만 남긴다(동률이면 성분 이름 순)."""
    con.execute(
        f"""
        create or replace table co_sel as
        select ingredient, pt, co, co_count from (
            select cc.ingredient, cc.pt, cc.co, cc.co_count,
                   row_number() over (partition by cc.ingredient, cc.pt
                                      order by cc.co_count desc, cc.co) as rk
            from co_count cc
        ) where rk <= {int(n)}
        """)


def build_ing_totals(con) -> None:
    """containment 분모: 병용약이 PS/SS/C 로 보고된 전체 사례 수(분자와 같은 기준).

    결과에 실제 남은 병용약에 대해서만 센다(fct 전체를 성분별로 세면 메모리가 큼).
    """
    con.execute(
        f"""
        create or replace table ing_total as
        with ex as (
            select distinct f.caseid, trim(ing) as co
            from src.fct_case_drug_reaction f,
                 unnest(string_split(f.ingredient_set, '|')) as t(ing)
            where f.role_cod in {CO_ROLES} and coalesce(f.ingredient_set, '') <> ''
              and trim(ing) in (select distinct co from co_sel)
        )
        select co, count(distinct caseid) as co_total_cases
        from ex group by all
        """)


def write_output(con, scores: str, out: Path) -> tuple[int, int]:
    con.execute(
        f"""
        create or replace table result as
        select r.ingredient, r.pt, ta.a_db as a, r.co as co_ingredient, r.co_count,
               round(r.co_count::double / ta.a_db, 4) as share,
               case when it.co_total_cases > 0
                    then round(r.co_count::double / it.co_total_cases, 4) end as containment,
               it.co_total_cases,
               -- 순위표에는 기준 미달 쌍도 들어 있으므로 행이 있는지만 보면 안 된다
               coalesce(s.a >= 3 and s.ic025 > 0, false) as has_signal,
               s.ic025 as co_ic025, s.a as co_a
        from co_sel r
        join tcase_a ta using (ingredient, pt)
        left join ing_total it on it.co = r.co
        left join read_parquet('{scores}') s on s.ingredient = r.co and s.pt = r.pt
        order by r.ingredient, r.pt, r.co_count desc
        """)
    pairs, rows = con.execute(
        "select count(distinct (ingredient, pt)), count(*) from result").fetchone()
    tmp = out.with_suffix(".tmp")
    con.execute(f"copy result to '{tmp.as_posix()}' "
                "(format parquet, compression zstd, row_group_size 100000)")
    tmp.replace(out)
    return pairs, rows


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--db", required=True, help="dbt 가 만든 dev.duckdb 경로")
    p.add_argument("--scores", default=str(DATA_DIR / "fct_signal_scores.parquet"),
                   help="v6 순위표 parquet(rank_v6 포함) — dev.duckdb 와 같은 사전 버전이어야 함")
    p.add_argument("--out", default=str(DATA_DIR / "comeds.parquet"))
    p.add_argument("--work-dir", default=str(DATA_DIR / "_comeds_work"))
    p.add_argument("--top", type=int, default=2000, help="집계할 상위 신호 수(rank_v6)")
    p.add_argument("--n", type=int, default=20, help="쌍마다 저장할 병용약 수")
    p.add_argument("--memory", default="10GB")
    p.add_argument("--threads", type=int, default=4)
    args = p.parse_args()

    for path in (args.db, args.scores):
        if not Path(path).exists():
            print(f"파일이 없습니다: {path}", file=sys.stderr)
            return 1
    work = Path(args.work_dir)
    work.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(work / "work.duckdb"))
    con.execute(f"set memory_limit = '{args.memory}'")
    con.execute(f"set threads = {args.threads}")
    con.execute(f"set temp_directory = '{(work / 'tmp').as_posix()}'")
    con.execute(f"attach '{Path(args.db).as_posix()}' as src (read_only)")

    t0 = time.time()
    log(f"대상 신호 {build_targets(con, args.scores, args.top):,}개(rank_v6 상위 {args.top})")
    total, bad = build_target_cases(con)
    log(f"대상 쌍 {total:,} — 순위표 a 와 다른 쌍 {bad:,} (진단용, 계속 진행)")
    build_co_counts(con)
    log("병용약 집계 완료")
    pick_top(con, args.n)
    build_ing_totals(con)
    log("containment 분모 준비 완료")
    out = Path(args.out)
    pairs, rows = write_output(con, args.scores, out)
    log(f"완료: {pairs:,}쌍 / {rows:,}행 / {out.stat().st_size / 1e6:,.1f}MB "
        f"/ {time.time() - t0:.0f}s → {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
