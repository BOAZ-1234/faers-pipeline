"""pipeline/ 스크립트가 같이 쓰는 것."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "dags"))

BUCKET = "boaz-1234-825494477740-ap-northeast-2-an"
RAW = f"s3://{BUCKET}/iceberg_warehouse/stage_a_raw"
ZIP_DIR = ROOT / "bronze" / "data" / "quarterly"


class GateFailed(Exception):
    """품질 기준을 못 넘었다 — 다음 단계로 넘기지 않는다."""


def out_dir(quarter: str) -> Path:
    return ROOT / "out" / "quarterly" / quarter


def connect_s3():
    import duckdb

    con = duckdb.connect()
    con.execute("install httpfs; load httpfs; install aws; load aws; install iceberg; load iceberg")
    con.execute("create secret s (type s3, provider credential_chain, region 'ap-northeast-2')")
    con.execute("set unsafe_enable_version_guessing = true")
    return con


def run(main) -> None:
    """GateFailed·ValueError 는 이유 한 줄만 남기고 종료 코드 1."""
    try:
        code = main() or 0
    except (GateFailed, ValueError) as exc:
        print(f"중단: {exc}", file=sys.stderr)
        code = 1
    raise SystemExit(code)
