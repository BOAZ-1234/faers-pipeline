"""run_dag.sh 로 진짜 Airflow 를 띄워 DAG 을 끝까지 돌린다. 각 단계의 파이썬 스크립트만 가짜다.

Airflow 가 설치된 Linux 에서만: pytest dags/tests
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("airflow")
ROOT = Path(__file__).resolve().parents[2]
STUB = """#!/bin/sh
echo "$@" >> "$CALLS"
case "$*" in *"$FAIL_AT"*) echo "일부러 낸 오류"; exit 1;; esac
"""


def go(tmp_path, publish="true", fail_at="@none@"):
    repo = tmp_path / "faers-pipeline"
    shutil.copytree(ROOT / "dags", repo / "dags", ignore=shutil.ignore_patterns("tests", "__pycache__"))
    (repo / "pipeline").mkdir()
    shutil.copy(ROOT / "pipeline" / "run_dag.sh", repo / "pipeline")
    (repo / "pipeline" / "setup_server.sh").write_text("true\n")
    for d in ("bronze", "contracts/dbt"):
        (repo / d).mkdir(parents=True)
    (tmp_path / "airflow-venv").symlink_to(sys.prefix)
    (tmp_path / "venv" / "bin").mkdir(parents=True)
    for name in ("python", "dbt"):
        (tmp_path / "venv" / "bin" / name).write_text(STUB)
        (tmp_path / "venv" / "bin" / name).chmod(0o755)
    calls = tmp_path / "calls"
    r = subprocess.run(["timeout", "240", "bash", "pipeline/run_dag.sh", "2026Q3", publish], cwd=repo,
                       capture_output=True, text=True,
                       env={**os.environ, "CALLS": str(calls), "FAIL_AT": fail_at, "POLL_SECONDS": "2",
                            "FAERS_SPARK_PYTHON": str(tmp_path / "venv/bin/python")})
    print(r.stdout, r.stderr)
    return r, calls.read_text()


def order(calls, *names):
    at = [calls.index(n) for n in names]
    assert at == sorted(at), calls


def test_success(tmp_path):
    r, calls = go(tmp_path)
    assert r.returncode == 0 and "결과: success" in r.stdout
    order(calls, "check_bronze.py before --quarter 2026Q3", "fetch_quarter.py",
          "load_faers_master.py --types DEMO,DRUG,REAC,OUTC --zip-dir data/quarterly/2026Q3", "check_bronze.py after",
          "release.py pull", "update_drug_dict.py", "build --profiles-dir",
          "extract_quarter.py --db", "drift_report.py --reference monitoring/data/2026Q2.parquet", "rescore_v6.py", "build_case_list.py",
          "build_comeds.py", "update_panel.py", "check_scores.py", "release.py publish --quarter 2026Q3 --dt 20",
          "sync_data.py", "smoke_serving.py")
    assert "{{" not in calls


def test_failed_drift_stops_scoring(tmp_path):
    r, calls = go(tmp_path, fail_at="drift_report.py")
    assert r.returncode == 1 and "rescore_v6.py" not in calls


def test_publish_false_leaves_serving_alone(tmp_path):
    r, calls = go(tmp_path, publish="false")
    assert r.returncode == 0 and "check_scores.py" in calls
    assert "release.py publish" not in calls and "sync_data.py" not in calls


def test_failed_gate_stops_pipeline_and_shows_log(tmp_path):
    r, calls = go(tmp_path, fail_at="check_bronze.py after")
    assert r.returncode == 1 and "결과: failed" in r.stdout and "일부러 낸 오류" in r.stdout
    assert "release.py" not in calls and "rescore_v6.py" not in calls
