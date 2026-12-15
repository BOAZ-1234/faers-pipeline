"""개별 신고 목록(case_list.parquet) 사전 집계 — 에이전트 ⑦ case_list / GET /cases 의 원천.

클릭할 때마다 fct_case_drug_reaction(6억 행)을 읽을 수 없어서, 신호 기준을 통과한 쌍
(a>=3, ic025>0)마다 최근 접수 신고를 최대 N건 미리 뽑아 둔다.

세는 기준은 순위표와 같다: caseid별 최신 caseversion, role_cod PS/SS, 성분 단위, 고유 caseid.
그래서 쌍마다 센 신고 수(total_cases)가 순위표의 a 와 같아야 하고, 하나라도 다르면 파일을
만들지 않고 멈춘다(순위표와 DB의 사전 버전이 다르다는 뜻).

필요한 것 (dbt 로 만든 표, 원본 DB는 읽기 전용으로만 연다)
  fct_case_drug_reaction, int_signal_latest_version, int_signal_case,
  int_signal_case_drug, int_signal_case_reac

실행 (EC2)
  python serving/build_case_list.py --db contracts/dbt/dev.duckdb --check   # 표본 200쌍만 비교, S3 안 읽음
  python serving/build_case_list.py --db contracts/dbt/dev.duckdb           # 전체
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import duckdb

DATA_DIR = Path(__file__).resolve().parent / "data"
RAW = "s3://boaz-1234-825494477740-ap-northeast-2-an/iceberg_warehouse/stage_a_raw"
SRC_TABLES = ["fct_case_drug_reaction", "int_signal_latest_version", "int_signal_case",
              "int_signal_case_drug", "int_signal_case_reac"]
MAX_NAMES = 20  # 신고 1건에 약이 수백 개인 경우가 있어 이름은 여기까지만, 전체 수는 n_* 로 남긴다


class Mismatch(Exception):
    """순위표의 a 와 DB에서 센 신고 수가 다름."""


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def load_gate(con, scores: str, buckets: int) -> int:
    """신호 기준 통과 쌍. 성분 순서대로, 신고 수가 비슷하도록 buckets 개로 나눈다."""
    con.execute(
        """
        create or replace table gate as
        select ingredient, pt, a,
               least(floor((sum(a) over (order by ingredient)) * ? / (sum(a) over ())), ? - 1)::int as bucket
        from read_parquet(?) where a >= 3 and ic025 > 0
        """, [buckets, buckets, scores])
    return con.execute("select count(*) from gate").fetchone()[0]


def count_and_pick(con, where: str, per_pair: int) -> None:
    """where 에 해당하는 쌍마다 전체 신고 수와 최근 접수 per_pair 건을 picked 에 쌓는다."""
    con.execute(f"create or replace temp table g as select * from gate where {where}")
    con.execute(
        """
        create or replace temp table cd as
        select d.ingredient, d.caseid,
               coalesce(strftime(c.fda_date, '%Y%m%d'), '00000000') || d.caseid as k
        from src.int_signal_case_drug d
        join src.int_signal_case c on c.caseid = d.caseid
        where d.ingredient in (select ingredient from g)
        """)
    # 성분으로 먼저 묶으면 (신고 × 그 성분의 모든 PT)로 폭증한다 → 적힌 순서(caseid 먼저)로 조인.
    con.execute("set disabled_optimizers = 'join_order'")
    try:
        con.execute(
            f"""
            insert into picked
            select g.bucket, g.ingredient, g.pt, count(*) as total_cases, max(cd.k, {int(per_pair)}) as ks
            from src.int_signal_case_reac r
            join cd on cd.caseid = r.caseid
            join g on g.ingredient = cd.ingredient and g.pt = r.pt
            group by all
            """)
    finally:
        con.execute("reset disabled_optimizers")


def reset_picked(con) -> None:
    con.execute("create or replace table picked("
                "bucket int, ingredient varchar, pt varchar, total_cases bigint, ks varchar[])")


def compare_with_scores(con, where: str = "true") -> int:
    """picked 의 신고 수가 순위표 a 와 전부 같은지. 다르면 예시를 보여주고 Mismatch."""
    joined = (f"from (select * from gate where {where}) g "
              "left join picked p on p.ingredient = g.ingredient and p.pt = g.pt")
    total, bad = con.execute(
        f"select count(*), count(*) filter (where coalesce(p.total_cases, 0) <> g.a) {joined}").fetchone()
    if bad:
        log(f"순위표 a 와 다른 쌍: {total:,}쌍 중 {bad:,}쌍")
        for row in con.execute(
                f"select g.ingredient, g.pt, g.a, coalesce(p.total_cases, 0) {joined} "
                "where coalesce(p.total_cases, 0) <> g.a order by g.a desc, 1, 2 limit 10").fetchall():
            print(f"    {row[0]} × {row[1]}: 순위표 {row[2]:,} / DB {row[3]:,}")
        raise Mismatch(f"{bad:,}/{total:,}쌍 불일치")
    return total


def collect_case_details(con, demo: str, outc: str, buckets: int) -> None:
    """뽑힌 신고에 대해서만 환자·결과·약물 정보를 모은다."""
    con.execute(
        """
        create or replace table need as
        select lv.caseid, lv.caseversion, min(r.pt) as one_pt
        from src.int_signal_latest_version lv
        join src.int_signal_case_reac r on r.caseid = lv.caseid
        where lv.caseid in (select distinct substr(k, 9) from picked, unnest(ks) as t(k))
        group by all
        """)
    log(f"상세 정보가 필요한 신고 {con.execute('select count(*) from need').fetchone()[0]:,}건")

    # 나이는 단위(age_cod)를 연 단위로 환산. 단위가 없거나 0~120 밖이면 비운다.
    con.execute(
        f"""
        create or replace table dm as
        with raw as (
            select n.caseid, arg_max(struct_pack(
                       primaryid := cast(d.primaryid as varchar), age := try_cast(d.age as double),
                       age_cod := upper(trim(d.age_cod)), sex := upper(trim(d.sex)),
                       country := coalesce(nullif(trim(d.occr_country), ''), nullif(trim(d.reporter_country), '')),
                       event_dt := trim(d.event_dt)), coalesce(cast(d.fda_dt as varchar), '')) as r
            from {demo} d
            join need n on n.caseid = cast(d.caseid as varchar)
                       and n.caseversion = try_cast(d.caseversion as integer)
            group by n.caseid
        ), conv as (
            select caseid, r, r.age * case r.age_cod when 'DEC' then 10 when 'YR' then 1 when 'MON' then 1/12.0
                when 'WK' then 7/365.25 when 'DY' then 1/365.25 when 'HR' then 1/8766.0 end as yrs
            from raw
        )
        select caseid, r.primaryid as primaryid,
               case when yrs between 0 and 120 then round(yrs, 1) end as age,
               case when r.sex in ('M', 'F') then r.sex end as sex,
               r.country as country,
               case when regexp_matches(r.event_dt, '^[0-9]{{4}}(0[1-9]|1[0-2])')
                    then substr(r.event_dt, 1, 4) || 'Q' || ((cast(substr(r.event_dt, 5, 2) as int) + 2) // 3)
               end as event_q
        from conv
        """)
    con.execute(
        f"""
        create or replace table oc as
        select dm.caseid, list_sort(list(distinct upper(trim(o.outc_cod)))) as outcomes
        from {outc} o join dm on dm.primaryid = cast(o.primaryid as varchar)
        where trim(o.outc_cod) <> ''
        group by dm.caseid
        """)
    log("환자·결과 정보 완료")

    # 원본 표는 (약물 × 반응)이라 같은 약이 반응 수만큼 반복된다 → 반응 하나만 골라 읽는다.
    # 사전에서 성분을 못 찾은 약은 원본 표기를 그대로 남긴다.
    con.execute(
        """
        create or replace table case_drugs as
        select f.caseid, f.role_cod, coalesce(f.ingredient_set, '') as ings,
               case when coalesce(f.ingredient_set, '') = '' then f.drugname end as raw
        from src.fct_case_drug_reaction f
        join need n on n.caseid = f.caseid and n.caseversion = f.caseversion and n.one_pt = f.pt
        """)
    log("약물 행 읽기 완료")
    con.execute("create or replace table dr(caseid varchar, ps varchar[], suspects varchar[], concomitants varchar[])")
    for b in range(buckets):
        con.execute(
            """
            insert into dr
            with d as (
                select distinct * from case_drugs where hash(caseid) % ? = ?
            ), x as (
                select caseid, role_cod, trim(ing) as name from d, unnest(string_split(ings, '|')) as t(ing)
                union all
                select caseid, role_cod, trim(raw) from d where raw is not null
            )
            select caseid,
                   list(distinct name) filter (where role_cod = 'PS'),
                   list_sort(list(distinct name) filter (where role_cod in ('PS', 'SS', 'I'))),
                   list_sort(list(distinct name) filter (where role_cod = 'C'))
            from x where name <> '' group by caseid
            """, [buckets, b])
    log("약물 목록 완료")


def write_output(con, out: Path, buckets: int, per_pair: int) -> tuple[int, int]:
    """성분·PT 순으로 정렬해 저장(조회할 때 해당 구간만 읽게)."""
    select = f"""
        with r as (
            select p.ingredient, p.pt, p.total_cases, t.k, substr(t.k, 9) as caseid
            from picked p, unnest(p.ks) as t(k) where p.bucket = {{b}}
        ), j as (
            select r.*, dm.age, dm.sex, dm.country, dm.event_q, oc.outcomes,
                   case when list_contains(dr.ps, r.ingredient) then 'PS' else 'SS' end as role,
                   list_filter(coalesce(dr.suspects, []), lambda x: x <> r.ingredient) as sus,
                   list_filter(coalesce(dr.concomitants, []), lambda x: x <> r.ingredient) as com
            from r left join dm on dm.caseid = r.caseid
                   left join oc on oc.caseid = r.caseid
                   left join dr on dr.caseid = r.caseid
        )
        select ingredient, pt, total_cases::int as total_cases, caseid,
               strftime(try_strptime(substr(k, 1, 8), '%Y%m%d'), '%Y-%m-%d') as report_dt,
               event_q, age, sex, country, role,
               coalesce(outcomes, []) as outcomes,
               sus[1:{MAX_NAMES}] as other_suspects, len(sus)::int as n_other_suspects,
               com[1:{MAX_NAMES}] as comeds, len(com)::int as n_comeds
        from j order by ingredient, pt, k desc
    """
    con.execute("create or replace table result as " + select.format(b=0) + " limit 0")
    for b in range(buckets):
        con.execute("insert into result " + select.format(b=b))
    pairs, rows = con.execute("select count(distinct (ingredient, pt)), count(*) from result").fetchone()
    expected = con.execute("select sum(least(total_cases, ?)) from picked", [per_pair]).fetchone()[0]
    if rows != expected:
        raise RuntimeError(f"행 수가 맞지 않음: {rows:,} (기대 {expected:,})")
    tmp = out.with_suffix(".tmp")
    con.execute(f"copy result to '{tmp.as_posix()}' (format parquet, compression zstd, row_group_size 100000)")
    tmp.replace(out)
    return pairs, rows


def run_check(con, scores: str) -> int:
    load_gate(con, scores, 1)
    reset_picked(con)
    sample = "(ingredient, pt) in (select (ingredient, pt) from gate order by hash(ingredient || '|' || pt) limit 200)"
    con.execute(f"create or replace table gate as select * from gate where {sample}")
    count_and_pick(con, "true", 1)
    return compare_with_scores(con)


def run_build(con, scores: str, demo: str, outc: str, out: Path, per_pair: int, buckets: int) -> tuple[int, int]:
    log(f"신호 기준 통과 {load_gate(con, scores, buckets):,}쌍")
    reset_picked(con)
    for b in range(buckets):
        count_and_pick(con, f"bucket = {b}", per_pair)
        n = compare_with_scores(con, f"bucket = {b}")  # 다르면 여기서 바로 멈춘다
        log(f"신고 고르기 {b + 1}/{buckets} — {n:,}쌍 a 일치")
    collect_case_details(con, demo, outc, buckets)
    return write_output(con, out, buckets, per_pair)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--db", required=True, help="dbt 가 만든 dev.duckdb 경로")
    p.add_argument("--scores", default=str(DATA_DIR / "fct_signal_scores.parquet"))
    p.add_argument("--out", default=str(DATA_DIR / "case_list.parquet"))
    p.add_argument("--work-dir", default=str(DATA_DIR / "_case_list_work"), help="중간 파일 위치(끝나면 지워도 됨)")
    p.add_argument("--check", action="store_true", help="표본 200쌍만 a 와 비교하고 끝낸다")
    p.add_argument("--per-pair", type=int, default=100)
    p.add_argument("--buckets", type=int, default=16)
    p.add_argument("--memory", default="8GB")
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

    have = {r[0] for r in con.execute(
        "select table_name from duckdb_tables() where database_name = 'src'").fetchall()}
    missing = [t for t in SRC_TABLES if t not in have]
    if missing:
        print("DB에 없는 표: " + ", ".join(missing), file=sys.stderr)
        return 1
    n_db = con.execute("select count(*) from src.int_signal_latest_version").fetchone()[0]
    n_scores = con.execute("select max(n) from read_parquet(?)", [args.scores]).fetchone()[0]
    log(f"전체 신고 수: 순위표 {n_scores:,} / DB {n_db:,}")

    try:
        if args.check:
            log(f"확인 통과: {run_check(con, args.scores):,}쌍 모두 순위표 a 와 일치")
            return 0
        con.execute("install httpfs; load httpfs; install aws; load aws; install iceberg; load iceberg;")
        con.execute("set unsafe_enable_version_guessing = true")
        con.execute("create or replace secret faers_s3 (type s3, provider credential_chain, region 'ap-northeast-2')")
        out = Path(args.out)
        pairs, rows = run_build(con, args.scores, f"iceberg_scan('{RAW}/faers_demo')",
                                f"iceberg_scan('{RAW}/faers_outc')", out, args.per_pair, args.buckets)
    except Mismatch as exc:
        print(f"중단: {exc}. 순위표와 DB가 같은 사전으로 만들어졌는지 확인하세요.", file=sys.stderr)
        return 1
    log(f"완료: {pairs:,}쌍 / {rows:,}행 / {out.stat().st_size / 1e6:,.0f}MB → {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
