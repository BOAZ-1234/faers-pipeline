# docker — 실행 환경 이미지

누구의 PC나 서버에서도 같은 버전으로 돌게 한다. 이미지는 두 개다.

| 이미지 | 용도 | 크기 |
|---|---|---|
| `faers-serving` | 대시보드 + API 서버 | 약 0.65GB |
| `faers-pipeline` | 적재(Spark) · 정규화 · dbt 집계 · 채점 · 분기 이상 감지 · 테스트 | 약 4GB |

GPU 판정(vLLM)과 임베딩 검색(faiss)은 GPU 서버에서 따로 돌리므로 들어 있지 않다([`../infra/gpu/README.md`](../infra/gpu/README.md)).

## 대시보드 띄우기

```bash
docker compose build serving
docker compose run --rm serving python serving/sync_data.py   # S3에서 데이터 받기 (처음 1회)
docker compose up -d serving                                  # http://localhost:8000
docker compose down                                           # 끄기
```

- 데이터는 이미지가 아니라 `serving/data/`에 있다. 데이터만 바뀌면 다시 받고 `docker compose restart serving`.
- `docker compose ps`에 `healthy`가 보이면 정상이다.
- 데이터 없이 이미지만 확인하려면 `bash docker/smoke_serving.sh`.

## 파이프라인 명령 실행

레포 폴더를 컨테이너의 `/app`에 연결하므로, 코드·사전·`dev.duckdb`는 지금 쓰는 폴더 그대로다.

```bash
docker compose build pipeline
docker compose run --rm pipeline python contracts/dbt/ci_build.py                   # 가짜 데이터로 dbt 확인
docker compose run --rm pipeline python -m pytest tests -q
```

### faers-work(서버)에서

`docker compose`가 설치돼 있지 않아 `docker build`·`docker run`을 직접 쓴다. 레포 폴더에서 실행한다.

```bash
sudo dnf install -y docker && sudo systemctl start docker      # 처음 1회
sudo docker build -f docker/pipeline.Dockerfile -t faers-pipeline .
sudo docker run --rm --user $(id -u) -v "$PWD":/app faers-pipeline python -m pytest tests -q
```

`--user $(id -u)`를 빼면 결과 파일의 주인이 달라져 나중에 고치거나 지우지 못할 수 있다. 레포 밖의 `dev.duckdb`를 읽을 때는 그 폴더를 `-v <폴더>:/db:ro`로 연결한다.

## AWS 인증

- **서버(EC2)**: 인스턴스 역할을 쓰므로 키를 넣지 않는다. 인증이 안 되면 인스턴스의 메타데이터 응답 홉 제한이 2인지 확인한다(1이면 컨테이너에서 역할을 못 읽는다).
- **로컬**: `~/.aws`를 이미지에 넣지 말고 실행할 때만 연결한다.
  `docker compose run --rm -v ~/.aws:/home/app/.aws:ro -e AWS_PROFILE=faers serving python serving/sync_data.py`

리눅스에서 파일 권한 오류가 나면 폴더 주인 번호를 넘긴다: `FAERS_UID=$(id -u) docker compose ...`

## 넣으면 안 되는 것

공개 레포라 이미지도 공개될 수 있다. `.dockerignore`는 **전부 막고 코드 폴더만 연다**.
키(`.env`), 데이터, MedDRA 라이선스 파일(`reaction_kor.csv`)은 이미지에 들어가지 않는다. 새 폴더를 이미지에 넣으려면 그 파일에 추가한다.

## 패키지 버전

`constraints.txt`가 두 이미지의 고정 버전이다. `requirements.txt`에 패키지를 추가했으면 여기에도 버전을 적는다.
