#!/usr/bin/env bash
# faers-work 에서 파이프라인 실행 준비. run_dag.sh 가 매번 부른다(여러 번 실행해도 안전).
# Spark 는 기존 /opt/faers-venv, 나머지는 이 폴더 옆의 venv 를 쓴다. 다른 사람 폴더는 건드리지 않는다.
set -euo pipefail
cd "$(dirname "$0")/.."
VENV=../venv
[ -x "$VENV/bin/python" ] || python3.11 -m venv "$VENV"
"$VENV/bin/pip" install -q --disable-pip-version-check -r pipeline/requirements.txt
# Airflow 는 다른 패키지와 버전이 부딪혀 따로 둔다.
AIRFLOW=2.10.5
if [ "$(../airflow-venv/bin/python -c 'from importlib.metadata import version; print(version("apache-airflow"))' 2>/dev/null)" != "$AIRFLOW" ]; then
  python3.11 -m venv ../airflow-venv
  ../airflow-venv/bin/pip install -q --disable-pip-version-check "apache-airflow==$AIRFLOW" \
    -c "https://raw.githubusercontent.com/apache/airflow/constraints-$AIRFLOW/constraints-3.11.txt"
fi
[ -f serving/build_comeds.py ] || { echo 'serving/build_comeds.py 가 없습니다. PR #89 를 먼저 머지하세요.' >&2; exit 1; }

MAP=silver/drug_dict/drug_ingredient_map.csv
SHA=27e5c551d9dec450575f3b506e0768c4b2874e0fa59c6b81c8352c0ae814ccbb
if ! echo "$SHA  $MAP" | sha256sum -c --status 2>/dev/null; then
  curl -sSL --fail -o "$MAP.part" https://github.com/BOAZ-1234/faers-pipeline/releases/download/dict-2026-09-22/drug_ingredient_map.csv
  echo "$SHA  $MAP.part" | sha256sum -c --status || { echo "성분 사전 파일이 예상과 다릅니다" >&2; exit 1; }
  mv "$MAP.part" "$MAP"
fi

# 지난 실행의 DB(약 16GB)는 새로 만들 것이므로 지운다. 이 폴더 안의 것만 지운다.
rm -rf contracts/dbt/dev.duckdb contracts/dbt/dev.duckdb.wal contracts/dbt/dev.duckdb.tmp
FREE=$(df --output=avail -BG . | tail -1 | tr -dc 0-9)
echo "디스크 여유 ${FREE}GB"
[ "$FREE" -ge 35 ] || { echo "디스크 여유가 35GB 보다 적습니다" >&2; exit 1; }
