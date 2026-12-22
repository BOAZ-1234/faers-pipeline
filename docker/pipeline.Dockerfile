# 데이터 처리 환경: 적재(Spark) · 정규화 · dbt 집계 · 채점 · 분기 이상 감지 · 테스트.
# GPU 판정(vLLM)과 임베딩 검색(faiss)은 GPU 서버에서 따로 돌리므로 넣지 않았다.
FROM python:3.11-slim-bookworm

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1 PIP_NO_CACHE_DIR=1 DO_NOT_TRACK=1 \
    HOME=/home/app SPARK_CONF_DIR=/opt/spark-conf
WORKDIR /app

# procps: Spark 실행 스크립트가 ps를 쓴다.
RUN apt-get update \
 && apt-get install -y --no-install-recommends openjdk-17-jre-headless procps \
 && rm -rf /var/lib/apt/lists/*

COPY agent/requirements.txt agent/requirements.txt
COPY serving/requirements.txt serving/requirements.txt
COPY tests/requirements.txt tests/requirements.txt
COPY contracts/dbt/requirements.txt contracts/dbt/requirements.txt
COPY monitoring/requirements.txt monitoring/requirements.txt
COPY docker/constraints.txt docker/constraints.txt
RUN pip install -c docker/constraints.txt \
      -r tests/requirements.txt -r contracts/dbt/requirements.txt -r monitoring/requirements.txt \
      pyarrow requests awscli

# 실행할 때마다 받지 않도록 Spark jar와 DuckDB 확장을 미리 넣는다.
COPY bronze/loaders/spark_session.py /tmp/spark_session.py
RUN mkdir -p $HOME $SPARK_CONF_DIR /opt/ivy \
 && echo "spark.jars.ivy /opt/ivy" > $SPARK_CONF_DIR/spark-defaults.conf \
 && cd /tmp && python -c "from spark_session import PACKAGES; from pyspark.sql import SparkSession; SparkSession.builder.master('local[1]').config('spark.jars.packages', PACKAGES).getOrCreate().stop()" \
 && rm /tmp/spark_session.py \
 && python -c "import duckdb; c = duckdb.connect(); [c.install_extension(e) for e in ('httpfs', 'aws', 'avro', 'iceberg')]" \
 && chmod -R a+rwX $HOME /opt/ivy

COPY . .
RUN chmod a+rwX /app /app/contracts/dbt \
 && install -m 755 docker/pipeline-entrypoint.sh /usr/local/bin/pipeline-entrypoint \
 && chmod g+w /etc/passwd

USER 1000
ENTRYPOINT ["pipeline-entrypoint"]
CMD ["bash"]
