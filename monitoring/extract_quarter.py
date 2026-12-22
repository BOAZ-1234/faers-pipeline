"""분기 요약 파일 만들기 — 분기 비교(drift_report.py)의 입력.

dbt가 만든 dev.duckdb에서 한 분기에 접수된 신고를 "신고 1건(primaryid) = 1행"으로 줄인다.
분기는 FDA 접수일(fda_dt) 기준이다. 버전이 갱신된 신고도 접수된 분기에 그대로 센다
(최신판만 남기면 과거 분기일수록 신고가 빠져나가 분기끼리 비교할 수 없다).

  python monitoring/extract_quarter.py --db contracts/dbt/dev.duckdb --quarter 2026Q1 2026Q2
  python monitoring/extract_quarter.py ... --with-raw   # 나이·성별·국가·결과까지 (S3 원본을 읽음, 서버에서만)
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import duckdb

OUT_DIR = Path(__file__).resolve().parent / "data"
RAW = "s3://boaz-1234-825494477740-ap-northeast-2-an/iceberg_warehouse/stage_a_raw"


class EmptyQuarter(Exception):
    """그 분기에 접수된 신고가 하나도 없음."""


def quarter_range(quarter: str) -> tuple[str, str]:
    """'2026Q2' → ('20260401', '20260631'). fda_dt가 YYYYMMDD 문자열이라 문자열로 비교한다."""
    m = re.fullmatch(r"(\d{4})Q([1-4])", quarter)
    if not m:
        raise ValueError(f"분기는 2026Q2 형식이어야 합니다: {quarter}")
    first = (int(m[2]) - 1) * 3 + 1
    return f"{m[1]}{first:02d}01", f"{m[1]}{first + 2:02d}31"


def extract(con, quarter: str, out: Path, demo: str | None = None, outc: str | None = None) -> int:
    """src(dev.duckdb)에서 한 분기를 뽑아 out에 저장하고 신고 수를 돌려준다."""
    lo, hi = quarter_range(quarter)
    con.execute(
        """
        create or replace temp table f as
        select primaryid, drug_seq, role_cod, drugname, coalesce(ingredient_set, '') as ingredient_set, pt
        from src.fct_case_drug_reaction where fda_dt between ? and ?
        """, [lo, hi])
    # fct는 약물 × 반응으로 펼쳐져 있으므로 약물과 반응을 따로 되돌려 센다.
    con.execute(
        """
        create or replace temp table report as
        with drug as (
            select distinct primaryid, drug_seq, role_cod, drugname, ingredient_set from f
        ), d as (
            select primaryid, count(*) as n_drugs,
                   avg(case when ingredient_set = '' then 1.0 else 0.0 end) as unresolved_frac
            from drug group by primaryid
        ), i as (
            select primaryid, list(distinct trim(ing) order by trim(ing)) as ingredients
            from drug, unnest(string_split(ingredient_set, '|')) as t(ing)
            where role_cod in ('PS', 'SS') and trim(ing) <> '' group by primaryid
        ), r as (
            select primaryid, list(distinct pt order by pt) as reactions from f where pt <> '' group by primaryid
        )
        select d.primaryid, d.n_drugs, coalesce(len(r.reactions), 0) as n_reactions, d.unresolved_frac,
               coalesce(i.ingredients, []) as ingredients, coalesce(r.reactions, []) as reactions
        from d left join i using (primaryid) left join r using (primaryid)
        """)
    n = con.execute("select count(*) from report").fetchone()[0]
    if n == 0:
        raise EmptyQuarter(f"{quarter}에 접수된 신고가 없습니다. 적재가 끝났는지 확인하세요.")

    if demo and outc:
        # 나이는 연 단위로 환산하고, 단위가 없거나 0~120 밖이면 비운다(build_case_list.py와 같은 규칙).
        con.execute(
            f"""
            create or replace temp table report as
            with dm as (
                select cast(primaryid as varchar) as primaryid,
                       any_value(try_cast(age as double) * case upper(trim(age_cod))
                           when 'DEC' then 10 when 'YR' then 1 when 'MON' then 1/12.0 when 'WK' then 7/365.25
                           when 'DY' then 1/365.25 when 'HR' then 1/8766.0 end) as yrs,
                       any_value(case when upper(trim(sex)) in ('M', 'F') then upper(trim(sex)) end) as sex,
                       any_value(coalesce(nullif(trim(occr_country), ''), nullif(trim(reporter_country), ''))) as country
                from {demo} where cast(fda_dt as varchar) between '{lo}' and '{hi}' group by 1
            ), oc as (
                select cast(primaryid as varchar) as primaryid,
                       bool_or(upper(trim(outc_cod)) = 'DE') as is_death,
                       bool_or(upper(trim(outc_cod)) in ('DE', 'LT', 'HO', 'DS', 'CA', 'RI')) as is_serious
                from {outc} where cast(primaryid as varchar) in (select primaryid from report) group by 1
            )
            select r.*, case when dm.yrs between 0 and 120 then round(dm.yrs, 1) end as age, dm.sex, dm.country,
                   coalesce(oc.is_serious, false) as is_serious, coalesce(oc.is_death, false) as is_death
            from report r left join dm using (primaryid) left join oc using (primaryid)
            """)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    con.execute(f"copy (select '{quarter}' as quarter, * from report order by primaryid) "
                f"to '{tmp.as_posix()}' (format parquet, compression zstd)")
    tmp.replace(out)
    return n


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--db", required=True, help="dbt가 만든 dev.duckdb 경로 (읽기 전용으로 연다)")
    p.add_argument("--quarter", required=True, nargs="+", help="예: 2026Q1 2026Q2")
    p.add_argument("--out-dir", type=Path, default=OUT_DIR)
    p.add_argument("--with-raw", action="store_true", help="S3 원본에서 나이·성별·국가·결과를 붙인다")
    p.add_argument("--memory", default="8GB")
    p.add_argument("--threads", type=int, default=4)
    args = p.parse_args()

    if not Path(args.db).exists():
        print(f"파일이 없습니다: {args.db}", file=sys.stderr)
        return 1
    con = duckdb.connect()
    con.execute(f"set memory_limit = '{args.memory}'")
    con.execute(f"set threads = {args.threads}")
    con.execute("set preserve_insertion_order = false")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    con.execute(f"set temp_directory = '{(args.out_dir / '_tmp').as_posix()}'")
    con.execute(f"attach '{Path(args.db).as_posix()}' as src (read_only)")
    demo = outc = None
    if args.with_raw:
        con.execute("install httpfs; load httpfs; install aws; load aws; install iceberg; load iceberg")
        con.execute("create secret s (type s3, provider credential_chain, region 'ap-northeast-2')")
        con.execute("set unsafe_enable_version_guessing = true")
        demo, outc = (f"iceberg_scan('{RAW}/{t}')" for t in ("faers_demo", "faers_outc"))

    for q in args.quarter:
        out = args.out_dir / f"{q}.parquet"
        try:
            n = extract(con, q, out, demo, outc)
        except (EmptyQuarter, ValueError) as exc:
            print(exc, file=sys.stderr)
            return 1
        print(f"{q}: 신고 {n:,}건 → {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
