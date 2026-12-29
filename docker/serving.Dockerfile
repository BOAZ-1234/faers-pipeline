# 대시보드 + API 서버. 데이터는 이미지에 넣지 않고 serving/data를 연결해서 쓴다.
#   docker compose run --rm serving python serving/sync_data.py   # S3에서 데이터 받기(처음 1회)
#   docker compose up -d serving                                  # http://localhost:8000
FROM python:3.11-slim-bookworm

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 HOME=/home/app
WORKDIR /app

COPY serving/requirements.txt serving/requirements.txt
COPY agent/requirements.txt agent/requirements.txt
COPY docker/constraints.txt docker/constraints.txt
# awscli는 sync_data.py가 쓴다.
RUN pip install -c docker/constraints.txt -r serving/requirements.txt awscli \
 && mkdir -p $HOME serving/data \
 && python -c "import duckdb; c = duckdb.connect(); [c.install_extension(e) for e in ('httpfs', 'aws')]" \
 && chmod -R a+rwX $HOME serving

COPY serving serving
COPY agent agent

USER 1000
EXPOSE 8000
# 순위표를 메모리에 올리는 동안은 아직 준비 중이므로 start-period를 넉넉히 둔다.
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD ["python", "-c", "import json, urllib.request as u; assert json.load(u.urlopen('http://127.0.0.1:8000/health', timeout=4))['status'] == 'ok'"]
CMD ["uvicorn", "serving.app:app", "--host", "0.0.0.0", "--port", "8000"]
