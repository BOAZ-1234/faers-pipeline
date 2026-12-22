# dags — 분기 자동화 (Airflow)

FDA 가 새 분기 파일을 올리면 적재부터 서빙 파일 교체까지 한 번에 돈다.

```
GitHub Actions (.github/workflows/faers-quarterly.yml, 1·4·7·10월 20일 ~ 다음 달 말, 매일 12:17)
  check   서빙 중인 분기의 다음 분기 파일이 FDA 에 있나 ── 없으면 끝
  start   faers-work 켜기 → SSM 으로 pipeline/run_dag.sh 실행
  wait    끝날 때까지 대기 (최대 약 17시간)
  stop    성공·실패와 상관없이 서버 끄기
  report  실패하면 이슈 등록

faers-work 안의 Airflow (실행할 때만 떴다가 내려간다)
  pick_quarter → ingest_bronze(A) → dq_gate → build_silver(C) → build_gold(B) → drift_report
    → score(D) → build_serving_artifacts → dq_gate_scores → publish_s3 → refresh_serving
```

| 단계 | 하는 일 | 멈추는 조건 |
|---|---|---|
| `ingest_bronze` | zip 을 받아 그 분기만 적재 (DEMO·DRUG·REAC·OUTC) | 이미 손으로 적재한 분기, 건너뛴 분기, 덜 받은 zip |
| `dq_gate` | `load_manifest` 기록과 실제 행 수 비교 | 중복 적재, 부분 적재 |
| `build_silver` | S3 의 최종 사전을 받아 **처음 나온 약 이름만** 추가 | 새 이름이 기존의 20% 초과 |
| `build_gold` | `dbt build` (계약·테스트 포함) | dbt 테스트 실패 |
| `drift_report` | 직전 분기와 비교 (`monitoring/`, PR #94) | `fail` 판정. 코드가 아직 없으면 건너뜀 |
| `score` | 고정된 v6 모델로 순위표 생성 | 점수가 빈 행 |
| `build_serving_artifacts` | `case_list` · `comeds` · `panel_all` | 신고 수가 순위표와 다름 |
| `dq_gate_scores` | 지금 서빙 중인 순위표와 비교 | 행 수·신고 수 급변, 상위 1,000위 절반 이상 교체 |
| `publish_s3` | 새 날짜 폴더(`dt=`)에 올리고 마지막에 `serving/current.json` 교체 | 업로드 실패 (서빙은 이전 묶음 유지) |
| `refresh_serving` | `sync_data.py` 로 다시 받아 앱을 띄워 응답 확인 | 응답 이상 |

## 처음 한 번 설정

AWS 관리자 권한이 있는 사람이 만든다.

1. IAM → 자격 증명 공급자(OIDC) 추가: `https://token.actions.githubusercontent.com`, 대상 `sts.amazonaws.com`
2. 역할 `faers-github-actions` 생성
   - 신뢰 정책 `infra/policies/faers-github-actions-trust.json` (이 레포의 main 브랜치에서만 쓸 수 있다)
   - 권한 정책 `infra/policies/faers-github-actions.json`
   - **최대 세션 시간 6시간** (기본 1시간이면 기다리는 도중 권한이 끊긴다)
3. 레포 Settings → Secrets and variables → Actions → Variables 에 `FAERS_AWS_ROLE_ARN` 으로 역할 ARN 등록

**ARN 을 등록하는 순간 예약 실행이 켜진다.** 등록 전에는 워크플로가 떠도 아무것도 하지 않는다.

## 실행

- 처음에는 Actions → `FAERS 분기 적재` → Run workflow 에서 `publish` 를 끈 채 돌려 결과를 확인한다. 예약 실행은 서빙까지 바꾼다.
- `publish` 를 꺼도 **bronze 적재는 실제로 된다.** 안 바뀌는 것은 서빙 파일뿐이다.
- 실패하면 `[운영] 분기 적재 실패` 이슈가 생기고, **이슈가 열려 있는 동안 예약 실행은 쉰다.** 고친 뒤 닫으면 다음 날 처음부터 다시 돈다. 이미 적재한 파일은 건너뛴다.
- 서버가 원래 켜져 있었거나 접속한 사람이 있으면 끄지 않는다. 유휴 2시간 경보가 나중에 끈다.
- 전체 로그는 서버의 `~/airflow/airflow-home/logs/` 에 있다. Actions 화면에는 실패한 단계의 끝부분만 나온다.
- 서버에 접속해 직접 돌리기: `cd ~/airflow/faers-pipeline && bash pipeline/run_dag.sh 2026Q3 false` (서버는 직접 끈다)
- 이전 묶음으로 되돌리기: 같은 폴더에서 `../venv/bin/python pipeline/release.py rollback`, 그다음 각자 `sync_data.py`. 되돌린 분기는 자동으로 다시 돌지 않는다.
- 공개 레포에 60일 동안 활동이 없으면 GitHub 이 예약을 끈다. Actions 화면에서 다시 켠다.

## 알아 둘 것

- **2026Q2 까지는 다시 적재할 수 없게 막아 두었다.** 손으로 적재한 행은 `source_zip` 이 비어 있고 `load_manifest` 기록도 거의 없어서, 다시 넣으면 중복을 알아챌 방법이 없다 (`faers_lib/quarters.py` 의 `BASELINE`).
- AEMS 로 바뀐 뒤에도 분기 파일은 주소·구조가 그대로다(2026Q3 확인). 이름이 바뀌면 `URL_TEMPLATES` 에 추가한다. 없는 분기는 404 나 500 이 온다.
- 끝까지 성분을 못 찾은 새 이름은 비워 두고 `serving/inputs/dt=…/new_unmatched.csv` 로 남긴다. LLM 판정(3단계)은 GPU 와 사람 검토가 필요해 자동화하지 않았다.
- `score` 의 `recency` 는 dbt 의 `recency` 와 정의가 다르다. 이유는 `scoring/rescore_v6.py` 첫머리에 있다.
- `coreport_clusters.json` 은 만드는 코드가 레포에 없어 갱신하지 않는다.
- Airflow 가 도는 동안 서버 메모리(16GB)를 집계와 나눠 쓴다.

## 테스트

```bash
pytest tests/test_quarterly_pipeline.py   # 판단 로직 (Airflow 불필요, CI 에서 돈다)
pytest dags/tests                         # 가짜 스크립트로 run_dag.sh 를 실제 Airflow 에서 실행 (Linux, Airflow 필요)
```
