"""에이전트 공통 설정. 값은 환경변수로 덮어쓴다."""

from __future__ import annotations

import os

# 서빙 API 주소 (uvicorn serving.app:app)
API_BASE = os.environ.get("FAERS_API_BASE", "http://localhost:8000")
API_TIMEOUT = float(os.environ.get("FAERS_API_TIMEOUT", "10"))

# 내부 근거의 출처 표기에 쓰는 순위표 버전.
# serving/sync_data.py 가 받는 순위표(scoring_v6_loga/dt=20261205)와 같아야 한다 — 같이 바꿀 것.
RUN_ID = os.environ.get("FAERS_RUN_ID", "v6_20261205")

# 외부 근거 API (키 불필요). 호출량이 적어 재시도·캐시는 아직 안 붙인다.
OPENFDA_LABEL_URL = os.environ.get("FAERS_OPENFDA_URL", "https://api.fda.gov/drug/label.json")
EUROPEPMC_SEARCH_URL = os.environ.get(
    "FAERS_EUROPEPMC_URL", "https://www.ebi.ac.uk/europepmc/webservices/rest/search")
# RxNorm(RxNav) — 병용약 집합이 실제 허가 복합제인지(check_combination)
RXNAV_BASE = os.environ.get("FAERS_RXNAV_BASE", "https://rxnav.nlm.nih.gov/REST")
EXTERNAL_TIMEOUT = float(os.environ.get("FAERS_EXTERNAL_TIMEOUT", "15"))
