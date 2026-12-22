"""FAERS 분기 파이프라인: 적재(A) → 약 이름 통일(C) → 집계(B) → 순위표(D) → 서빙 파일 교체.

faers-work 서버 안에서 돈다. 언제 시작할지와 서버를 켜고 끄는 일은 GitHub Actions 가 맡는다
(.github/workflows/faers-quarterly.yml → pipeline/run_dag.sh → 이 DAG). 설명은 dags/README.md.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from airflow.decorators import dag, task
from airflow.models.param import Param
from airflow.operators.bash import BashOperator

from faers_lib import quarters

ROOT = Path(__file__).resolve().parents[1]
Q = "{{ ti.xcom_pull(task_ids='pick_quarter')['quarter'] }}"
PREV = "{{ ti.xcom_pull(task_ids='pick_quarter')['previous'] }}"
DT = "{{ ti.xcom_pull(task_ids='pick_quarter')['dt'] }}"

ENV = f"""set -euo pipefail
export PYTHONUTF8=1 PYTHONUNBUFFERED=1
cd '{ROOT}'
PY=$PWD/../venv/bin/python
SPARK_PY={os.environ.get("FAERS_SPARK_PYTHON", "/opt/faers-venv/bin/python")}
MONITOR_PY={os.environ.get("FAERS_MONITOR_PYTHON", "/home/ssm-user/jihun/agent-venv/bin/python")}
DB=$PWD/contracts/dbt/dev.duckdb
OUT=$PWD/out/quarterly/{Q}
mkdir -p "$OUT"
"""

INGEST = f"""$PY pipeline/check_bronze.py before --quarter {Q}
$PY pipeline/fetch_quarter.py --quarter {Q}
cd bronze
$SPARK_PY loaders/load_faers_master.py --types DEMO,DRUG,REAC,OUTC --zip-dir data/quarterly/{Q} --chunk-size 100000"""

# 종료 코드 99 는 실패가 아니라 "건너뜀"이다(BashOperator 기본값).
DRIFT = f"""[ -f monitoring/drift_report.py ] || {{ echo 'monitoring/ 이 아직 없어 건너뜁니다(PR #94).'; exit 99; }}
$MONITOR_PY monitoring/extract_quarter.py --db "$DB" --quarter {PREV} {Q}
$MONITOR_PY monitoring/drift_report.py --reference monitoring/data/{PREV}.parquet \\
  --current monitoring/data/{Q}.parquet --out-dir "$OUT/drift\""""

ARTIFACTS = f"""S="$OUT/fct_signal_scores.parquet"
$PY serving/build_case_list.py --db "$DB" --scores "$S" --out "$OUT/case_list.parquet" --work-dir "$OUT/_work/cases"
rm -rf "$OUT/_work"
$PY serving/build_comeds.py --db "$DB" --scores "$S" --out "$OUT/comeds.parquet" --work-dir "$OUT/_work/comeds" --top 3000
rm -rf "$OUT/_work"
$PY pipeline/update_panel.py --db "$DB" --panel out/quarterly/current/panel_all.parquet \\
  --scores "$S" --quarter {Q} --out "$OUT/panel_all.parquet\""""


def stage(task_id: str, script: str, hours: float, **kwargs) -> BashOperator:
    return BashOperator(task_id=task_id, bash_command=ENV + script + "\n", append_env=True,
                        execution_timeout=timedelta(hours=hours), **kwargs)


@dag(
    dag_id="faers_quarterly",
    schedule=None,
    start_date=datetime(2026, 10, 1, tzinfo=timezone.utc),
    catchup=False,
    max_active_runs=1,  # Iceberg hadoop 카탈로그는 동시 쓰기에 안전하지 않다
    default_args={"retries": 0},
    params={
        "quarter": Param(type="string", pattern=r"^\d{4}Q[1-4]$", description="예: 2026Q3"),
        "publish": Param(True, type="boolean", description="끄면 검증까지만 하고 서빙은 바꾸지 않는다"),
    },
    tags=["faers"],
    doc_md=__doc__,
)
def faers_quarterly():
    @task
    def pick_quarter(params=None) -> dict:
        # 날짜를 여기서 한 번만 정해 두어야 뒤 단계를 다시 돌려도 같은 S3 폴더에 올라간다.
        return {"quarter": params["quarter"], "previous": quarters.shift(params["quarter"], -1),
                "dt": datetime.now(timezone.utc).strftime("%Y%m%d")}

    ingest = stage("ingest_bronze", INGEST, 4)
    dq_bronze = stage("dq_gate", f"$PY pipeline/check_bronze.py after --quarter {Q}", 0.5)
    silver = stage("build_silver", f"$PY pipeline/release.py pull\n$PY pipeline/update_drug_dict.py --quarter {Q}", 2)
    # 모델을 하나씩 만든다 — 동시에 돌리면 16GB 메모리가 모자란다.
    gold = stage("build_gold", "cd contracts/dbt\n../../../venv/bin/dbt build --profiles-dir . --threads 1", 6)
    drift = stage("drift_report", DRIFT, 1)
    score = stage("score", '$PY scoring/rescore_v6.py --db "$DB" --out "$OUT/fct_signal_scores.parquet"', 1,
                  trigger_rule="none_failed")
    artifacts = stage("build_serving_artifacts", ARTIFACTS, 4)
    dq_scores = stage("dq_gate_scores", '$PY pipeline/check_scores.py --dir "$OUT" '
                      f"--old out/quarterly/current/fct_signal_scores.parquet --quarter {Q}", 0.5)
    publish = stage("publish_s3", "[ '{{ params.publish }}' = True ] || { echo 'publish=false 라 올리지 않습니다.'; exit 99; }\n"
                    f"$PY pipeline/release.py publish --quarter {Q} --dt {DT}", 1)
    refresh = stage("refresh_serving", "$PY serving/sync_data.py\n$PY pipeline/smoke_serving.py", 1)

    # 드리프트가 fail 이면 순위표·서빙으로 넘기지 않는다(monitoring/README.md).
    pick_quarter() >> ingest >> dq_bronze >> silver >> gold >> drift >> score
    score >> artifacts >> dq_scores >> publish >> refresh


faers_quarterly()
