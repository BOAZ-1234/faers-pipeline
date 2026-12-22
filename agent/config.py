"""에이전트 공통 설정. 값은 환경변수로 덮어쓴다."""

from __future__ import annotations

import json
import os
from pathlib import Path

# 서빙 API 주소 (uvicorn serving.app:app)
API_BASE = os.environ.get("FAERS_API_BASE", "http://localhost:8000")
API_TIMEOUT = float(os.environ.get("FAERS_API_TIMEOUT", "10"))


def _synced_run_id() -> str:
    """serving/sync_data.py 가 받은 순위표 버전. 분기 파이프라인이 순위표를 바꾸면 여기도 따라간다."""
    path = Path(__file__).resolve().parents[1] / "serving" / "data" / "current.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))["run_id"]
    except FileNotFoundError:
        return "v6_20261205"  # current.json 이 생기기 전의 순위표(scoring_v6_loga/dt=20261205)


# 내부 근거의 출처 표기에 쓰는 순위표 버전.
RUN_ID = os.environ.get("FAERS_RUN_ID") or _synced_run_id()
