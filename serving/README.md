# FAERS Signal Scores — 서빙 계층

`fct_signal_scores` 순위표(성분×PT별 신호 통계, 3.8M 행 / 163MB)를 저지연 REST API로 서빙한다.

## 왜 DuckDB + FastAPI (Trino 아님)

이 데이터 규모(163MB)에선 Trino가 과설계다. Trino는 데이터레이크 위 대화형/페더레이션 분석 엔진이라
쿼리 플래닝 오버헤드·파일 스캔·코디네이터/카탈로그 인프라가 저지연 API 백엔드엔 맞지 않는다.

DuckDB를 인메모리로 상주시키면:
- 인프라 0 (단일 프로세스, 코디네이터·카탈로그·워커 불필요)
- startup ~5s 적재 + ART 인덱스, 점 조회 **~20ms**
- S3의 파케이도 httpfs로 직접 read 가능

Trino는 "여러 소스 페더레이션 + TB급 애드혹 분석" 레이어로 분리하는 게 맞다.

## 신호 검토 보고서

대시보드에서 신호를 열면 `POST /dossier`가 성분과 PT를 받아 평가생략·약한 신호·유효 신호로 분기한다.
유효 신호는 내부 조회와 필요한 외부 조회를 거쳐 6개 항목, 인용, 판정 제안으로 표시된다.
개별 신고는 별도로 `/cases`에서 조회한다.

Claude 보고서를 쓰려면 서버 환경에 `FAERS_DOSSIER_MODEL`(예: 팀에서 쓰는 `claude-sonnet-5-5`)과
`ANTHROPIC_API_KEY` 또는 `ANTHROPIC_AUTH_TOKEN`을 설정한다. 팀 게이트웨이 사용 시 `ANTHROPIC_BASE_URL`도 설정한다.
모델을 지정하지 않거나 모델 응답을 사용할 수 없을 때는 같은 조회 근거로 템플릿 보고서를 작성한다.
Langfuse 추적에는 `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`와 필요한 경우 `LANGFUSE_BASE_URL`을 설정한다.

## 실행 (재현)

런타임 데이터는 **S3(원본) → `serving/data/`(로컬 캐시, git 제외)**로 내려받아 읽는다.
깨끗한 체크아웃에서 두 줄이면 된다:

```bash
pip install -r serving/requirements.txt

# ① S3 → serving/data 캐시 채우기(멱등, 이미 있으면 skip)
#    자격증명은 AWS 기본 체인: 로컬 AWS_PROFILE=faers, EC2는 인스턴스 Role(faers-ec2-role)
AWS_PROFILE=faers python serving/sync_data.py        # --force 로 재다운로드

# ② 기동 — 기본 경로가 serving/data/ 라 env 불필요
uvicorn serving.app:app --host 0.0.0.0 --port 8000
```

`serving/data/`가 받는 파일(= S3 원본): `fct_signal_scores.parquet`(순위표 v6 log(a)),
`resolution_merged.csv`+`kfda_product_ingredient.csv`(약명해소), `reaction_kor.csv`(MedDRA 한글, 라이선스),
`coreport_clusters.json`(공동보고 그룹). S3 레이아웃·업로드 위치는 아래 "S3" 절 참고.

분기 파이프라인([`dags/`](../dags/README.md))이 새 묶음을 올리면 S3의 `serving/current.json`이 바뀐다. `sync_data.py`는 이 파일을 먼저 보고
**바뀐 파일만** 다시 받으므로, 새 분기가 나오면 `sync_data.py`를 한 번 더 돌리고 서버를 재시작하면 된다.

**부팅 때마다 S3에서 직접 읽고 싶으면**(캐시 없이) 각 env에 `s3://...`를 주면 DuckDB `aws` 확장의
credential_chain으로 직접 읽는다(단 매 기동 다운로드):

```bash
AWS_PROFILE=faers \
FAERS_SIGNALS_SOURCE=s3://boaz-1234-825494477740-ap-northeast-2-an/serving/scoring_v6_loga/dt=20261205/fct_signal_scores.parquet \
uvicorn serving.app:app --port 8000
```

v5 C2(이전·frozen 보관)는 `.../serving/scoring_v2/dt=20261125/fct_signal_scores.parquet`.
리전 기본값 `ap-northeast-2`(`FAERS_S3_REGION`로 변경). 대화형 문서: `http://localhost:8000/docs`

## 환경변수

모든 기본값은 `serving/data/`(로컬 캐시). 값이 `s3://`면 signals·resolution은 직접 읽는다.

| 변수 | 기본값 | 설명 |
|---|---|---|
| `FAERS_SIGNALS_SOURCE` | `serving/data/fct_signal_scores.parquet` | 순위표. 로컬 경로 또는 `s3://...`. **공식 = v6 log(a)** |
| `FAERS_RESOLUTION_SOURCE` | `serving/data/resolution_merged.csv,serving/data/kfda_product_ingredient.csv` | 약명→성분 해소 사전. 콤마로 여러 파일(영문 + 식약처 한글) |
| `FAERS_REACTION_KOR_SOURCE` | `serving/data/reaction_kor.csv` | MedDRA PT 영문→한글 사전(라이선스). 없으면 PT 영문 폴백 |
| `FAERS_COREPORT_SOURCE` | `serving/data/coreport_clusters.json` | 공동보고 성분 그룹화 JSON (`/coreport`) |
| `FAERS_PANEL_SOURCE` | `serving/data/panel_all.parquet` | 에이전트 ② signal_timeline 원천(분기 추이). 없으면 `/timeline/pair` 503 |
| `FAERS_GOLD_SOURCE` | `serving/data/gold_cases.csv` | FDA 조치 정답(action_q). 없으면 `lead_quarters` 항상 null(그 외 영향 없음) |
| `FAERS_KFDA_SOURCE` | `serving/data/kfda_product_ingredient.csv` | 식약처 제품명→성분 (`/drug/{ingredient}/profile`) |
| `FAERS_CASE_LIST_SOURCE` | `serving/data/case_list.parquet` | 개별 신고 목록 (`/cases`) |
| `FAERS_S3_BUCKET` / `FAERS_S3_PREFIX` | `boaz-…-an` / `serving` | `sync_data.py`가 받아올 버킷·프리픽스 |
| `FAERS_S3_REGION` | `ap-northeast-2` | S3 소스일 때 DuckDB 리전 |

## 엔드포인트

| 메서드 | 경로 | 설명 |
|---|---|---|
| GET | `/health` | 헬스체크 |
| GET | `/stats` | 행수·성분수·PT수·소스 |
| GET | `/signals/{ingredient}` | 한 성분의 PT별 신호 (정렬·필터) |
| GET | `/pair?ingredient=&pt=` | 성분×PT 단일 쌍 |
| GET | `/pt/context?ingredient=&pt=` | 같은 PT가 보고된 전체 성분 속에서 이 성분의 순위(건수·ic025) |
| GET | `/cases?ingredient=&pt=&limit=` | 개별 신고 목록(최근 접수 순, ≤100). 신호 기준(a≥3, ic025>0) 통과 쌍만 |
| GET | `/graph?ingredient=&pt=&limit=` | 성분×PT 관계 그래프 — 같은 신고에 함께 보고된 다른 약물·반응(≤50개씩). `kg_case_event`/`kg_drug_case`(25만 건 샘플 케이스 우주) 기반이라 `/comeds` 전체 집계와 수치가 다를 수 있음 |
| GET | `/drug/{ingredient}/profile` | 성분의 한국 허가 제품명(식약처) |
| GET | `/timeline/pair?ingredient=&pt=` | 분기별 추이 + 최초 게이트 통과 시점 + (gold 양성이면) FDA 조치 대비 리드타임 |
| GET | `/top` | 전체 상위 신호 (기본 `min_a=3`) |
| GET | `/resolve?q=` | 약물명(성분·영문 브랜드·**한글 제품명**) → 순위표에 실재하는 성분 해소 |
| GET | `/i18n/reactions` | 리액션 PT 영문(소문자)→한글 맵 (순위목록 PT 병기용). MedDRA 29.0 조인 91,082행(커버리지 99.9%). 사전 없으면 `{}`(영문 폴백) |
| GET | `/coreport` | 공동보고 성분 그룹화 (case-overlap Jaccard+containment 클러스터; 표시 레이어) |

공통 쿼리 파라미터: `order`(ic025·ic·ror·prr·a), `min_a`, `min_ic025`, `limit`(≤500), `offset`.
`/signals`·`/top`은 `include_non_ae=true`로 비이상반응 PT 필터를 끌 수 있다(기본 필터 ON).

### 비(非)이상반응 PT 필터 (denylist)

FAERS 상위를 점령하지만 임상적 이상반응이 **아닌** PT(효능부족·허가외사용·투약오류·제품/기기 이슈·노출/비특이)를
목록·전체상위에서 기본 제외한다. 예: **Off label use**(전체 2위, 168만건·4,336성분), **Drug ineffective**(1위, 249만건),
Product use issue 등. `app.py`의 `NON_AE_PT` 집합(소문자 PT) → `_DENY_SQL`로 WHERE에 주입.
중독·자해·용량초과(toxicity)·질병경과·의존 등 **임상적으로 유의한 건 의도적으로 남김**(Overdose·Drug dependence는 상위 유지).
전량을 보려면 `?include_non_ae=true`.

UI 상단 `이상반응만/전체` 버튼 = `include_non_ae` 토글(목록·검색 공통 적용). (좌측 사이드바는 제거 — 기본 뷰는 `/top` ic025 상위 1개면 충분.)

### 약물명 검색 (한/영) — `/resolve` + UI 검색창

UI 상단 검색창에 약물명을 입력하면 `/resolve`로 성분을 해소한 뒤 그 성분의 신호만 리스트에 필터링한다.
- **성분/영문 브랜드**: `tylenol`→acetaminophen, `advil`→ibuprofen (영문 `resolution_merged` 경유, 주성분이 1순위).
- **한글 제품명**: `타이레놀`→acetaminophen (식약처 허가정보 사전 `kfda_product_ingredient.csv` 경유).
- 반환 성분은 **순위표 철자(소문자)**로 통일 → 그대로 `/signals/{ingredient}` 호출 가능.

```bash
FAERS_SIGNALS_SOURCE=.../scoring_v6_loga/.../fct_signal_scores.parquet \
FAERS_RESOLUTION_SOURCE="serving/inputs/resolution_merged.csv,serving/inputs/kfda_product_ingredient.csv" \
uvicorn serving.app:app --port 8000
curl "localhost:8000/resolve?q=acetaminophen"
curl "localhost:8000/resolve?q=%ED%83%80%EC%9D%B4%EB%A0%88%EB%86%80"   # 타이레놀 (UTF-8 퍼센트인코딩)
```

식약처 한글사전 생성: `DrugPrdtPrmsnInfoService08/getDrugPrdtPrmsnInq08`(제품명 ITEM_NAME + 영문성분 ITEM_INGR_NAME, 42,695품목)를 전수 수확 → `raw_drug_name,resolved_ingredient_set` 스키마로 저장(공공데이터포털 인증키 필요).

### 순위목록 리액션 PT 한글 병기 (`/i18n/reactions`)

UI 순위목록 각 행의 PT에 한글을 병기한다("Rhabdomyolysis (횡문근융해)"). 소스는 **MedDRA 한국어판**
(MFDS 번역, MSSO 무료 제공, meddra.org 로그인 후 버전·언어별 ZIP 다운로드 — 공개 오픈다운로드 없음).
MedDRA **영문·한국어판** `MedAscii/pt.asc` 두 개를 받아:
```bash
python serving/inputs/build_reaction_kor.py EN/pt.asc KR/pt.asc path/to/v6_table.parquet
# → serving/inputs/reaction_kor.csv (pt_canon,pt,kor). 영문PT→pt_code→한글 100% 매핑.
```
파일이 없으면 `/i18n/reactions`는 `{}`를 반환하고 PT는 영문으로만 표시된다(비활성·무해).

### 공동 보고 성분 그룹화 (`/coreport`)

같은 PT를 공유하는 성분쌍의 case-overlap(Jaccard+containment) 클러스터를 미리 집계한 JSON으로 서빙한다.
표시 레이어일 뿐 탐지·순위·점수에는 영향이 없다(global-latest 스냅샷 기준). 데이터 없으면 `{}`.

예:
```bash
curl "localhost:8000/signals/gadodiamide?limit=5"
curl "localhost:8000/pair?ingredient=gadodiamide&pt=Nephrogenic%20systemic%20fibrosis"
curl "localhost:8000/top?min_ic025=0&order=ic025&limit=20"   # MHRA 게이트(ic025>0) 상위
```

### 개별 신고 목록 (`/cases`)

`build_case_list.py`가 EC2에서 dbt 중간 표(`int_signal_*`)로 미리 뽑아 둔 `case_list.parquet`을 조회한다.
세는 기준이 순위표와 같아 `total_cases`는 `a`와 같다(다르면 파일을 만들지 않고 멈춘다).
```bash
python serving/build_case_list.py --db contracts/dbt/dev.duckdb --check   # 표본 200쌍 비교
python serving/build_case_list.py --db contracts/dbt/dev.duckdb           # 전체 생성
```
`outcomes`: DE 사망 · LT 생명위협 · HO 입원 · DS 장애 · CA 선천기형 · RI 처치필요 · OT 기타.

### 분기별 추이·리드타임 (`/timeline/pair`)

`panel_all.parquet`(전 쌍 분기 스냅샷)을 조회해 추이를 돌려주고, 게이트(a≥3, ic025>0)를 최초로
통과한 분기(`first_q`)를 계산한다. gold(FDA 조치 정답셋, `gold_cases.csv`)에 있는 쌍이면
`lead_quarters = action_q - first_q`(양수 = FDA 조치보다 먼저 탐지)도 함께 내려준다. gold.ingredient/pt는
`canonical()`로 소문자 정규화돼 있어 panel의 MedDRA 원표기와 대소문자가 다를 수 있다 — join은 대소문자
무시(`lower()`)로 한다(그렇지 않으면 리드타임이 항상 null로 나오는 버그가 된다 — `scripts/check_signal_timeline.py`가 이 회귀를 잡는다).

**주의**: `panel_all.parquet`은 분기별이 아니라 **연 1회(현재 패널은 매년 Q4) 체크포인트**라 `first_q`·`lead_quarters`는
최대 3분기 오차를 가질 수 있다. D단계 v2 백테스트(`scripts/finish_pit.py`, 11/24 — 양성 651개 중 176개
27.0% 조치 이전 탐지, 중앙값 14분기)는 분기별로 직접 재집계한 더 정확한 수치이니, 공식 리드타임 통계는
그쪽을 인용할 것 — 여기 엔드포인트는 "이 쌍의 추이를 대화형으로 바로 보여주는" 용도다.

```bash
curl "localhost:8000/timeline/pair?ingredient=montelukast&pt=Suicidal%20ideation"
python scripts/check_signal_timeline.py   # 실데이터 검증(몬테루카스트 수치 일치 + gold join 회귀 체크)
```

## S3 업로드 현황

버킷 `s3://boaz-1234-825494477740-ap-northeast-2-an/` (`--profile faers`, 버전관리 ON):

```
serving/
  scoring_v6_loga/dt=20261205/fct_signal_scores.parquet  # ★ 공식 순위표 v6 log(a) (2026-12-05)
  scoring_v2/dt=20261125/fct_signal_scores.parquet   # 이전 v5 C2 (180MB, 3.8M행, frozen 보관)
  inputs/resolution_merged.csv        # 약명→성분 해소(서빙 /resolve) + dbt 재현용
  inputs/kfda_product_ingredient.csv  # 식약처 한글제품명→영문성분 (한글 검색)
  inputs/reaction_kor.csv             # MedDRA 29.0 영문PT→한글 사전 (★라이선스: 사설 전용, 재배포 금지)
  inputs/coreport_clusters.json       # 공동보고 성분 그룹화 (/coreport)
  inputs/case_list.parquet            # 개별 신고 목록 (/cases, 379MB·83만 쌍·2,626만 행, 2026-12-13)
  inputs/panel_all.parquet            # 에이전트 ② signal_timeline 원천 (158MB, /timeline/pair 가 읽음)
  inputs/{raw_name_entity_map,candidate_merged}.csv   # dbt 재현용 입력

iceberg_warehouse/stage_c_silver/stage3/d_stage/
  gold_cases.csv                      # FDA 조치 정답셋(action_q) — serving/ 프리픽스 밖, /timeline/pair 의 리드타임 계산에 사용
```
서빙 런타임이 쓰는 건 `scoring_v6_loga/…parquet` + `inputs/`의 `resolution_merged`·`kfda_product_ingredient`·`reaction_kor`·`coreport_clusters`·`case_list`·`panel_all` 6개 + `gold_cases.csv` 1개이며, `sync_data.py`가 이들을 `serving/data/`로 내려받는다.
`reaction_kor.csv`는 MedDRA(MSSO) 파생물 → **git 커밋·공개 금지**(그래서 `serving/data/`·`inputs/`의 데이터는 `.gitignore`의 `data/`·`*.csv`로 제외). 구독자 사설 버킷·사설 캐시에서만 사용.
**v6 = 공식(현행) 순위표.** 서빙·대시보드는 v6를 쓰고 v5는 비교·복구용으로만 둔다.
log(a) 홀드아웃 최종 확정(깨끗한 1회)·EC2 full 재채점 공식수치는 아래 백테스트 문서의 TODO 참조.
구 `serving/fct_signal_scores.parquet`(v0)는 2026-12-05 제거(버전관리로 복구 가능).
C단계 실험 산출물은 `iceberg_warehouse/stage_c_silver/stage3/d_stage/`로 정리됨(기존 `_claude_tmp` 대체).
