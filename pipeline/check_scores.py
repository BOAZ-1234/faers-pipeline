"""새 순위표와 서빙 파일을 내보내도 되는지 확인한다. 지금 서빙 중인 순위표와 비교한다.

상위 1,000위 겹침 기준(MIN_OVERLAP)은 정상 분기 쌍이 아직 없어 임의로 정한 값이다. 두세 분기 쌓이면 조정한다.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import duckdb

from _common import GateFailed, run
from faers_lib.quarters import parse

ROWS = (0.99, 1.15)    # 누적 집계라 줄지 않아야 하고, 한 분기에 보통 2~3% 는다
CASES = (1.0, 1.10)
MIN_OVERLAP = 0.5


def check(con, new: str, old: str, case_list: str, comeds: str, panel: str, quarter: str) -> dict:
    have = {r[0]: r[1] for r in con.execute(f"describe select * from {new}").fetchall()}
    want = {r[0]: r[1] for r in con.execute(f"describe select * from {old}").fetchall()}
    lost = [c for c in want if c not in have and c not in ("score_v5", "rank_v5")]
    if lost:
        raise GateFailed(f"순위표에 없어진 열: {lost}")
    q = ("select count(*), count(distinct (ingredient, pt)), max(n), count(*) filter (where a >= 3 and ic025 > 0), "
         "count(*) filter (where score_v6 is null or ic025 is null), max(rank_v6), count(distinct rank_v6) from ")
    rows, pairs, cases, gate, empty, last, ranks = con.execute(q + new).fetchone()
    old_rows, _, old_cases, *_ = con.execute(q + old).fetchone()
    k = min(1000, rows, old_rows)
    top = f"select ingredient, pt from {{}} where rank_v6 <= {k}"
    overlap = con.execute(f"select count(*) from ({top.format(new)} intersect {top.format(old)})").fetchone()[0] / k
    listed = con.execute(f"select count(distinct (ingredient, pt)) from {case_list}").fetchone()[0]
    paired = con.execute(f"select count(distinct (ingredient, pt)) from {comeds}").fetchone()[0]
    in_panel = con.execute(f"select count(*) from {panel} where Q = ?", [parse(quarter)[0] * 4 + 3]).fetchone()[0]
    stats = {"rows": rows, "rows_before": old_rows, "cases": cases, "cases_before": old_cases, "gate_pairs": gate,
             "top1000_overlap": round(overlap, 3), "case_list_pairs": listed, "comeds_pairs": paired}
    print(json.dumps(stats, ensure_ascii=False))
    problems = [msg for bad, msg in (
        (pairs != rows, f"중복된 쌍 {rows - pairs:,}개"),
        (empty, f"점수가 빈 행 {empty:,}개"),
        (last != rows or ranks != rows, "순위가 1부터 빠짐없이 매겨지지 않음"),
        (not ROWS[0] <= rows / old_rows <= ROWS[1], f"행 수 {old_rows:,} → {rows:,}"),
        (not CASES[0] <= cases / old_cases <= CASES[1], f"전체 신고 수 {old_cases:,} → {cases:,}"),
        (overlap < MIN_OVERLAP, f"상위 {k}위 중 {overlap:.0%}만 이전과 같음"),
        (listed != gate, f"신고 목록 {listed:,}쌍 ≠ 신호 기준 통과 {gate:,}쌍"),
        (in_panel != gate, f"패널 올해 칸 {in_panel:,}쌍 ≠ 신호 기준 통과 {gate:,}쌍"),
        (not paired, "병용약 집계가 비어 있음"),
    ) if bad]
    if problems:
        raise GateFailed("; ".join(problems))
    return stats


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--dir", required=True, type=Path, help="새 산출물 폴더")
    p.add_argument("--old", required=True, type=Path, help="지금 서빙 중인 순위표")
    p.add_argument("--quarter", required=True)
    args = p.parse_args()

    def pq(path):
        return f"read_parquet('{path.as_posix()}')"
    stats = check(duckdb.connect(), pq(args.dir / "fct_signal_scores.parquet"), pq(args.old),
                  *(pq(args.dir / f) for f in ("case_list.parquet", "comeds.parquet", "panel_all.parquet")),
                  args.quarter)
    (args.dir / "check_scores.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    run(main)
