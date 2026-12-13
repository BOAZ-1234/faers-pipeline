"""에이전트 공통 설정. 값은 환경변수로 덮어쓴다."""

from __future__ import annotations

import os

# 서빙 API 주소 (uvicorn serving.app:app)
API_BASE = os.environ.get("FAERS_API_BASE", "http://localhost:8000")
API_TIMEOUT = float(os.environ.get("FAERS_API_TIMEOUT", "10"))

# 내부 근거의 출처 표기에 쓰는 순위표 버전.
# serving/sync_data.py 가 받는 순위표(scoring_v6_loga/dt=20261205)와 같아야 한다 — 같이 바꿀 것.
RUN_ID = os.environ.get("FAERS_RUN_ID", "v6_20261205")
