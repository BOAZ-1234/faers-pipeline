"""적재 전후 확인.

  before: 이 분기를 적재해도 되는지. 손으로 적재한 분기(BASELINE 이하)와, 사이에 빠진 분기가 있는 경우를 막는다.
  after : load_manifest 가 네 종류 모두 완료인지, 실제 표의 행 수가 기록과 같은지(중복 적재면 여기서 걸린다).

표에서는 이 분기 파티션(source_zip)만 센다 — 전체 스캔이 아니다.
"""
from __future__ import annotations

import argparse

from _common import RAW, GateFailed, connect_s3, run
from faers_lib.quarters import BASELINE, parse, shift, zip_name

# 최근 분기 규모(신고 38만~44만 건)의 절반쯤. 파일이 잘려 온 경우를 잡는 하한이다.
MIN_ROWS = {"DEMO": 200_000, "DRUG": 800_000, "REAC": 600_000, "OUTC": 100_000}
MAX_REJECT_RATE = 0.001


def read_manifest(con, manifest: str) -> dict[tuple[str, str], tuple]:
    rows = con.execute(f"select source_zip, file_type, status, row_count, rejected_count from {manifest} "
                       "where pipeline = 'faers'").fetchall()
    return {(z, t): (s, n or 0, r or 0) for z, t, s, n, r in rows}


def is_loaded(manifest: dict, quarter: str) -> bool:
    return all(manifest.get((zip_name(quarter), t), ("",))[0] == "complete" for t in MIN_ROWS)


def check_before(manifest: dict, quarter: str) -> None:
    if parse(quarter) <= parse(BASELINE):
        raise GateFailed(f"{quarter} 는 이미 손으로 적재한 분기입니다(~{BASELINE}). 다시 넣으면 DRUG·REAC 이 중복됩니다.")
    q = shift(BASELINE, 1)
    while q != quarter:
        if not is_loaded(manifest, q):
            raise GateFailed(f"{q} 가 아직 적재되지 않았습니다. 앞 분기부터 순서대로 실행하세요.")
        q = shift(q, 1)


def check_after(manifest: dict, quarter: str, counts: dict[str, int]) -> None:
    problems = []
    for t, low in MIN_ROWS.items():
        status, n, rejected = manifest.get((zip_name(quarter), t), ("기록 없음", 0, 0))
        got = counts.get(t, 0)
        if status != "complete":
            problems.append(f"{t}: 상태 {status}")
        elif n < low:
            problems.append(f"{t}: {n:,}행 (최소 {low:,})")
        elif rejected > n * MAX_REJECT_RATE:
            problems.append(f"{t}: 격리 {rejected:,}행 (전체 {n:,})")
        # DEMO 는 MERGE 라 분기 안의 중복 신고만큼 적을 수 있다. 나머지는 정확히 같아야 한다.
        elif not (n * 0.99 <= got <= n if t == "DEMO" else got == n):
            problems.append(f"{t}: 기록 {n:,}행인데 표에는 {got:,}행")
        else:
            print(f"{t}: {got:,}행 (격리 {rejected:,})")
    if problems:
        raise GateFailed("; ".join(problems))


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("when", choices=["before", "after"])
    p.add_argument("--quarter", required=True)
    args = p.parse_args()
    con = connect_s3()
    manifest = read_manifest(con, f"iceberg_scan('{RAW}/load_manifest')")
    if args.when == "before":
        check_before(manifest, args.quarter)
        print(f"{args.quarter} 적재 가능")
        return 0
    counts = {t: con.execute(f"select count(*) from iceberg_scan('{RAW}/faers_{t.lower()}') where source_zip = ?",
                             [zip_name(args.quarter)]).fetchone()[0] for t in MIN_ROWS}
    check_after(manifest, args.quarter, counts)
    return 0


if __name__ == "__main__":
    run(main)
