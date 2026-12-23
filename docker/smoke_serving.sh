#!/usr/bin/env bash
# faers-serving 이미지가 실제로 뜨고 응답하는지 가짜 데이터로 확인한다 (CI와 로컬 공통).
#   bash docker/smoke_serving.sh [이미지 이름]
set -euo pipefail
export MSYS_NO_PATHCONV=1   # Windows Git Bash가 /app 경로를 바꾸지 않게
IMAGE=${1:-faers-serving}
NAME=faers-smoke-$$
trap 'docker rm -f "$NAME" >/dev/null 2>&1 || true; docker volume rm "$NAME" >/dev/null 2>&1 || true' EXIT

docker volume create "$NAME" >/dev/null
docker run --rm -i -v "$NAME:/app/serving/data" "$IMAGE" python - <<'PY'
import duckdb
duckdb.sql("""
COPY (SELECT 'drug'||i AS ingredient, 'Nausea' AS pt, 10+i AS a, 100 AS a_plus_b, 500 AS a_plus_c, 100000 AS n,
             1.0 AS ic, i/10.0 AS ic025, 1.5 AS ror, 1.4 AS prr, 90 AS solo_case_count, 10 AS combo_case_count,
             i/10.0 AS score_c2, 10-i AS rank_c2, 0.1 AS death_frac, 0.2 AS dechal_frac, 0.3 AS recency
      FROM range(1, 6) t(i)) TO 'serving/data/fct_signal_scores.parquet' (FORMAT parquet)
""")
PY

docker run -d --name "$NAME" -v "$NAME:/app/serving/data" "$IMAGE" >/dev/null
for _ in $(seq 60); do
  state=$(docker inspect -f '{{.State.Status}}/{{.State.Health.Status}}' "$NAME")
  case $state in running/healthy) break ;; exited/*|*/unhealthy) break ;; esac
  sleep 1
done
if [ "$state" != running/healthy ]; then
  echo "서버가 뜨지 않았습니다: $state"; docker logs "$NAME"; exit 1
fi

docker exec -i "$NAME" python - <<'PY'
import json, urllib.request
get = lambda p: urllib.request.urlopen("http://127.0.0.1:8000" + p, timeout=5).read()
assert json.loads(get("/stats"))["rows"] == 5
assert json.loads(get("/pair?ingredient=drug5&pt=Nausea"))["a"] == 15
assert len(json.loads(get("/top"))) == 5
assert b"<html" in get("/").lower()
print("faers-serving 정상: 헬스체크, 조회 API, 대시보드 화면")
PY
