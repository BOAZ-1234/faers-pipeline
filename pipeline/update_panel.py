"""분기 추이 패널(panel_all.parquet)에 이번 결과를 반영한다.

패널은 연 1회 체크포인트(그 해 4분기, Q = 연도*4+3)이고, 올해 칸은 "지금까지 쌓인 결과"다. 실제로 기존 패널의
2026년 칸은 공식 순위표의 신호 기준 통과 쌍과 완전히 같다. 그래서 올해 칸만 새 순위표로 바꿔 끼우면 된다.
지난 해 칸은 그대로 둔다.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import duckdb

from _common import GateFailed, run
from faers_lib.quarters import parse

COLUMNS = "ingredient, pt, Q, a, ic025, death_frac, serious_frac, dechal_frac, rechal_frac, recency"


def update(con, panel: Path, scores: Path, features: str, quarter: str, out: Path) -> int:
    q = parse(quarter)[0] * 4 + 3
    con.execute(
        f"""
        create or replace temp table now_q as
        select s.ingredient, s.pt, {q}::int as Q, s.a::double as a, s.ic025, s.death_frac, f.serious_frac,
               s.dechal_frac, f.rechal_frac, s.recency
        from read_parquet('{scores.as_posix()}') s
        left join {features} f using (ingredient, pt)
        where s.a >= 3 and s.ic025 > 0
        """)
    n, missing = con.execute("select count(*), count(*) filter (where serious_frac is null) from now_q").fetchone()
    if not n or missing:
        raise GateFailed(f"패널에 넣을 쌍 {n:,}개 중 {missing:,}개의 피처가 비어 있습니다.")
    old = f"read_parquet('{panel.as_posix()}')"
    newest = con.execute(f"select max(Q) from {old}").fetchone()[0]
    if newest > q:
        raise GateFailed(f"패널에 더 뒤의 칸({newest})이 이미 있습니다.")
    tmp = out.with_suffix(".tmp")
    con.execute(f"copy (select {COLUMNS} from {old} where Q <> {q} union all select {COLUMNS} from now_q "
                f"order by ingredient, pt, Q) to '{tmp.as_posix()}' (format parquet, compression zstd)")
    tmp.replace(out)
    return n


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--db", required=True, type=Path)
    p.add_argument("--panel", required=True, type=Path, help="지금 서빙 중인 panel_all.parquet")
    p.add_argument("--scores", required=True, type=Path, help="새 순위표")
    p.add_argument("--quarter", required=True)
    p.add_argument("--out", required=True, type=Path)
    args = p.parse_args()
    con = duckdb.connect()
    con.execute("set memory_limit = '8GB'")
    con.execute(f"set temp_directory = '{(args.out.parent / '_panel_tmp').as_posix()}'")
    con.execute(f"attach '{args.db.as_posix()}' as src (read_only)")
    n = update(con, args.panel, args.scores, "src.fct_signal_ranking_input", args.quarter, args.out)
    print(f"패널 올해 칸 {n:,}쌍 → {args.out}")
    return 0


if __name__ == "__main__":
    run(main)
