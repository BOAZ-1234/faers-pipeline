#!/usr/bin/env bash
# 서버 안에서 Airflow 를 띄워 분기 DAG 을 한 번 돌리고, 끝나면 Airflow 도 내린다. DAG 이 성공하면 종료 코드 0.
#   bash pipeline/run_dag.sh 2026Q3 true
# 평소에는 GitHub Actions 가 SSM 으로 부른다(pipeline/actions.py).
set -euo pipefail
QUARTER=$1 PUBLISH=${2:-true}
cd "$(dirname "$0")/.."
WORK=$(cd .. && pwd)
DAG=faers_quarterly
exec 9>"$WORK/pipeline.lock"
flock -n 9 || { echo "이미 실행 중입니다" >&2; exit 1; }

bash pipeline/setup_server.sh

export AIRFLOW_HOME=$WORK/airflow-home AIRFLOW__CORE__DAGS_FOLDER=$PWD/dags AIRFLOW__CORE__LOAD_EXAMPLES=False
# 스케줄이 없는 DAG 이라 켜 두어도 저절로 돌지 않는다. unpause 명령은 등록 전에 부르면 조용히 아무 일도 안 한다.
export AIRFLOW__CORE__DAGS_ARE_PAUSED_AT_CREATION=False
export PATH=$PATH:$WORK/airflow-venv/bin  # 스케줄러가 단계마다 airflow 명령을 이름으로 부른다
AF=$WORK/airflow-venv/bin/airflow
LOG=$AIRFLOW_HOME/scheduler.log
mkdir -p "$AIRFLOW_HOME"
"$AF" db migrate >"$LOG" 2>&1 || { tail -20 "$LOG"; exit 1; }
"$AF" scheduler >>"$LOG" 2>&1 9>&- &
SCHEDULER=$!
trap 'kill $SCHEDULER 2>/dev/null; wait $SCHEDULER 2>/dev/null || true' EXIT

query() {
  "$WORK/airflow-venv/bin/python" - "$AIRFLOW_HOME/airflow.db" "$1" "$RUN_ID" <<'P'
import sqlite3, sys
db = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True, timeout=30)
for row in db.execute(sys.argv[2], (sys.argv[3],)):
    print(*row)
P
}

RUN_ID=${QUARTER}_$(date -u +%Y%m%dT%H%M%S)
for _ in $(seq 30); do  # 스케줄러가 DAG 파일을 읽을 때까지
  "$AF" dags trigger "$DAG" --run-id "$RUN_ID" \
    --conf "{\"quarter\": \"$QUARTER\", \"publish\": $PUBLISH}" >/dev/null 2>&1 && break
  sleep 5
done
STATE=$(query "select state from dag_run where run_id = ?")
[ -n "$STATE" ] || { echo "DAG 을 시작하지 못했습니다"; tail -20 "$LOG"; exit 1; }
echo "시작: $RUN_ID (publish=$PUBLISH)"
DEADLINE=$((SECONDS + 600))

while STATE=$(query "select state from dag_run where run_id = ?"); [ "$STATE" = queued ] || [ "$STATE" = running ]; do
  if [ "$STATE" = queued ] && [ $SECONDS -gt $DEADLINE ]; then
    echo "10분이 지나도 DAG 이 시작되지 않았습니다"; tail -20 "$LOG"; exit 1
  fi
  kill -0 $SCHEDULER 2>/dev/null || { echo "Airflow 스케줄러가 죽었습니다"; tail -20 "$LOG"; exit 1; }
  sleep "${POLL_SECONDS:-30}"
done

query "select task_id, coalesce(state, '-'), coalesce(cast(round(duration) as int), 0) || '초' from task_instance
       where run_id = ? order by coalesce(start_date, '9999')"
echo "결과: $STATE"
[ "$STATE" = success ] && exit 0
for t in $(query "select task_id from task_instance where run_id = ? and state = 'failed'"); do
  echo "── $t 로그 끝부분"
  FILE=$(ls -t "$AIRFLOW_HOME/logs/dag_id=$DAG/run_id=$RUN_ID/task_id=$t/"*.log | head -1)
  # 단계가 직접 출력한 줄만. 하나도 없으면(시간 초과 등) Airflow 기록을 보여 준다.
  { grep -F '{subprocess.py:' "$FILE" || cat "$FILE"; } | tail -n 40 | cut -c1-300
done
exit 1
