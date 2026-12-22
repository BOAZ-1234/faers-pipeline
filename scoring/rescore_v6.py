"""v6 순위표 만들기 — dbt 산출물(fct_signal_ranking_input)에 고정된 v6 모델 점수를 붙인다.

분기가 바뀌어도 모델은 다시 학습하지 않는다. 계수는 scoring/models/v6_loga.json 하나로 고정이다.
  log_a       = ln(1 + a)
  strong_miss = ic025 >= 3 이고 dechal 이 채워진 신고가 3건 미만이면 1
  recency     = 작년 1월 1일 이후 접수된 신고 비율. dbt 의 recency(최근 2년)와 다르다!
                모델이 연말 기준 8분기 창으로 학습돼서, dbt 값을 넣으면 순위가 틀어진다.
  점수        = sigmoid(절편 + Σ 계수 × 피처)
신호 기준(a>=3, ic025>0)을 못 넘은 쌍은 공식 순위표와 똑같이 death·dechal·recency 를 0으로 둔다.
점수가 같으면 a 가 큰 쪽, 그다음 이름 순으로 순위를 매긴다(다시 돌려도 순위가 같게).

실행
  python scoring/rescore_v6.py --db contracts/dbt/dev.duckdb --out serving/data/fct_signal_scores.parquet
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import duckdb

MODEL = Path(__file__).resolve().parent / "models" / "v6_loga.json"
GATE = "a >= 3 and ic025 > 0"


def load_recent_counts(con, schema: str) -> None:
    """쌍마다 최근 창에 접수된 신고 수(recent). 최근 신고만 골라 조인하므로 원본 표를 다 펼치지 않는다."""
    con.execute(
        f"""
        create or replace temp table recent as
        with cut as (
            select make_date(year(max(fda_date))::int - 1, 1, 1) as d from {schema}.int_signal_case
        ), c as (
            select caseid from {schema}.int_signal_case where fda_date >= (select d from cut)
        ), cd as (
            select d.caseid, d.ingredient from {schema}.int_signal_case_drug d join c using (caseid)
        ), cr as (
            select r.caseid, r.pt from {schema}.int_signal_case_reac r join c using (caseid)
        )
        select cd.ingredient, cr.pt, count(*) as n_recent from cd join cr using (caseid) group by all
        """)


def score_sql(model: dict, schema: str) -> str:
    miss = model["strong_miss"]
    z = " + ".join(f"({w!r} * {name})" for name, w in model["coef"].items())
    return f"""
        with f as (
            select ingredient, pt, a, a_plus_b, a_plus_c, n, ic, ic025, ror, prr,
                   solo_case_count, combo_case_count,
                   case when {GATE} then death_frac else 0 end as death_frac,
                   case when {GATE} then dechal_frac else 0 end as dechal_frac,
                   case when {GATE} then coalesce(n_recent, 0) / a else 0 end::double as recency,
                   case when ic025 >= {miss['ic025_min']!r} and dechal_known_n < {miss['dechal_known_max']!r}
                        then 1.0 else 0.0 end::double as strong_miss,
                   ln(1 + a) as log_a
            from {schema}.fct_signal_ranking_input left join recent using (ingredient, pt)
        ), s as (
            select *, 1 / (1 + exp(-({model['intercept']!r} + {z}))) as score_v6 from f
        ), r as (
            select *, row_number() over (order by score_v6 desc, a desc, ingredient, pt) as rank_v6 from s
        )
        select ingredient, pt, a, a_plus_b, a_plus_c, n, ic, ic025, ror, prr, solo_case_count, combo_case_count,
               score_v6 as score_c2, rank_v6 as rank_c2, strong_miss, death_frac, dechal_frac, recency,
               lower(trim(ingredient)) || '||' || lower(trim(pt)) as key,
               log_a, score_v6, rank_v6, '{model['model_version']}' as model_version
        from r
    """


def build(con, schema: str, out: Path, model: dict) -> int:
    load_recent_counts(con, schema)
    con.execute(f"create or replace temp table scored as {score_sql(model, schema)}")
    n, empty = con.execute(
        "select count(*), count(*) filter (where score_v6 is null or isnan(score_v6)) from scored").fetchone()
    if n == 0:
        raise ValueError("fct_signal_ranking_input 에 행이 없습니다.")
    if empty:
        raise ValueError(f"점수를 계산하지 못한 행 {empty:,}개 — 피처가 비어 있습니다.")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    con.execute(f"copy (select * from scored order by rank_v6) to '{tmp.as_posix()}' (format parquet, compression zstd)")
    tmp.replace(out)
    return n


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--db", required=True, type=Path, help="dbt 가 만든 dev.duckdb (읽기 전용으로 연다)")
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--memory", default="10GB")
    p.add_argument("--tmp-dir", type=Path, help="중간 파일 위치 (기본: 출력 폴더)")
    args = p.parse_args()
    if not args.db.exists():
        print(f"파일이 없습니다: {args.db}", file=sys.stderr)
        return 1
    con = duckdb.connect()
    tmp_dir = args.tmp_dir or args.out.parent / "_score_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    con.execute(f"set memory_limit = '{args.memory}'")
    con.execute(f"set temp_directory = '{tmp_dir.as_posix()}'")
    con.execute(f"attach '{args.db.as_posix()}' as src (read_only)")
    try:
        n = build(con, "src", args.out, json.loads(MODEL.read_text(encoding="utf-8")))
    except ValueError as exc:
        print(f"중단: {exc}", file=sys.stderr)
        return 1
    print(f"순위표 {n:,}행 → {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
