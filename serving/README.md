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
`pit_timeline.json`(PIT 타임라인). S3 레이아웃·업로드 위치는 아래 "S3" 절 참고.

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
| `FAERS_PIT_TIMELINE_SOURCE` | `serving/data/pit_timeline.json` | `/timeline` 집계 JSON |
| `FAERS_S3_BUCKET` / `FAERS_S3_PREFIX` | `boaz-…-an` / `serving` | `sync_data.py`가 받아올 버킷·프리픽스 |
| `FAERS_S3_REGION` | `ap-northeast-2` | S3 소스일 때 DuckDB 리전 |

## 엔드포인트

| 메서드 | 경로 | 설명 |
|---|---|---|
| GET | `/health` | 헬스체크 |
| GET | `/stats` | 행수·성분수·PT수·소스 |
| GET | `/signals/{ingredient}` | 한 성분의 PT별 신호 (정렬·필터) |
| GET | `/pt/{pt}/top` | 한 PT에 대해 신호 강한 성분 상위 |
| GET | `/pair?ingredient=&pt=` | 성분×PT 단일 쌍 |
| GET | `/top` | 전체 상위 신호 (기본 `min_a=3`) |
| GET | `/resolve?q=` | 약물명(성분·영문 브랜드·**한글 제품명**) → 순위표에 실재하는 성분 해소 |
| GET | `/i18n/reactions` | 리액션 PT 영문(소문자)→한글 맵 (순위목록 PT 병기용). MedDRA 29.0 조인 91,082행(커버리지 99.9%). 사전 없으면 `{}`(영문 폴백) |
| GET | `/bubbles?theme=&n=` | "살아있는 대시보드" 버블 — 주제별 상위 PT 풀에서 매번 랜덤 샘플. `theme`=top·death·recent·multi·random |
| GET | `/timeline` | 시점재현(PIT) 타임라인 — 분기별 신호지형 크기 + gold 탐지/FDA조치/선제포착 누적(미리 집계한 JSON) |

공통 쿼리 파라미터: `order`(ic025·ic·ror·prr·a), `min_a`, `min_ic025`, `limit`(≤500), `offset`.
`/signals`·`/top`은 `include_non_ae=true`로 비이상반응 PT 필터를 끌 수 있다(기본 필터 ON).

### 비(非)이상반응 PT 필터 (denylist)

FAERS 상위를 점령하지만 임상적 이상반응이 **아닌** PT(효능부족·허가외사용·투약오류·제품/기기 이슈·노출/비특이)를
버블·목록·전체상위에서 기본 제외한다. 예: **Off label use**(전체 2위, 168만건·4,336성분), **Drug ineffective**(1위, 249만건),
Product use issue 등. `app.py`의 `NON_AE_PT` 집합(소문자 PT) → `_DENY_SQL`로 WHERE에 주입. 버블 풀은 startup 집계 시 필터 적용.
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

### 살아있는 대시보드 — 버블 차트 (`/bubbles`)

메인 페이지 상단에 방문할 때마다 조합이 바뀌는 이상반응 버블 차트. **주제별 상위 PT 풀(startup 1회 집계, 상위 80)**에서 매번 10~15개를 랜덤 샘플, 원 크기 = 집계값에 비례, 위치는 충돌회피 랜덤 배치. **원에 마우스 올리면(hover)** 그 원이 커지고 주변 원은 작아지며(원 안에 이름+보고건수 표시), 동시에 **인사이트 카드**가 그 자리에 뜬다(PT명 + 총 FAERS 보고건수 + 함께 보고된 성분). 카드의 **성분 클릭 → 상세 보고서**(성분×PT). 즉 메인=구경/발견, 상세=근거 검토로 역할 분리. "다른 버블 보기" 버튼으로 주제·조합 재추첨. (각 버블 payload에 `count`=PT 총 보고건수 포함, 카드 TOP3는 `/pt/{pt}/top?order=a`.)

**주제별 집계 기준(정확히 구분):**
| theme | 라벨 | 집계 |
|---|---|---|
| `top` | 가장 많이 보고된 | `sum(a)` by pt |
| `death` | 사망 보고에 많이 동반된 | `sum(a*death_frac)` by pt |
| `recent` | 최근 데이터에서 많은 | `sum(a*recency)` by pt |
| `multi` | 여러 성분에서 공통 | `count(distinct ingredient)` (게이트 a≥3·ic025>0) by pt |

### 시점재현(PIT) 타임라인 — `/timeline` + 슬라이더 (히어로 "타임라인" 탭)

"우리 게이트가 FDA 조치보다 먼저 신호를 잡는가"를 분기 슬라이더로 보여준다. 패널(분기 스냅샷)+gold을
**오프라인 집계**(`build_pit_timeline.py`)해 작은 JSON(`inputs/pit_timeline.json`, 수 KB)으로 서빙 —
158MB 패널을 API에 올리지 않는다. 분기 4개 시계열:
| 시계열 | 집계 |
|---|---|
| `landscape` | MHRA 게이트(a≥3 & ic025>0) 통과 쌍 수 = 신호 지형 크기(배경 area) |
| `detected` | detectable gold 가 게이트 **최초통과**한 누적 (우리 탐지) |
| `action` | 그 gold 들의 **FDA 조치** 누적 |
| `preempt` | FDA 조치 **前** 게이트통과(선제포착) 누적 |

detectable=게이트를 한 번이라도 통과한 gold(347/648). 슬라이더가 분기를 이동하면 그 시점까지는 진한 실선,
이후는 흐린 점선으로 reveal + readout 갱신. 중간 연도에서 **탐지 곡선이 조치 곡선 위**(예 2015Q4 탐지154 vs 조치96)
= 선제포착 198건. env `FAERS_PIT_TIMELINE_SOURCE`(기본 `inputs/pit_timeline.json`), 없으면 `{}`·탭 비활성.
```bash
python serving/inputs/build_pit_timeline.py            # 기본 _probe/new/v5_pit_out/{panel_all.parquet,gold_cases.csv}
python serving/inputs/build_pit_timeline.py PANEL.parquet GOLD.csv
```

예:
```bash
curl "localhost:8000/signals/gadodiamide?limit=5"
curl "localhost:8000/pt/Keratopathy/top?min_a=3&limit=5"
curl "localhost:8000/pair?ingredient=gadodiamide&pt=Nephrogenic%20systemic%20fibrosis"
curl "localhost:8000/top?min_ic025=0&order=ic025&limit=20"   # MHRA 게이트(ic025>0) 상위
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
  inputs/pit_timeline.json            # /timeline 집계 (수KB)
  inputs/panel_all.parquet            # 에이전트 2번 signal_timeline 원천 (158MB, 서빙 런타임엔 불필요)
  inputs/{raw_name_entity_map,candidate_merged}.csv   # dbt 재현용 입력
```
서빙 런타임이 쓰는 건 `scoring_v6_loga/…parquet` + `inputs/`의 `resolution_merged`·`kfda_product_ingredient`·`reaction_kor`·`pit_timeline` 4개뿐이며, `sync_data.py`가 이들을 `serving/data/`로 내려받는다.
`reaction_kor.csv`는 MedDRA(MSSO) 파생물 → **git 커밋·공개 금지**(그래서 `serving/data/`·`inputs/`의 데이터는 `.gitignore`의 `data/`·`*.csv`로 제외). 구독자 사설 버킷·사설 캐시에서만 사용.
**v6 = 공식(현행) 순위표.** 서빙·대시보드는 v6를 쓰고 v5는 비교·복구용으로만 둔다.
log(a) 홀드아웃 최종 확정(깨끗한 1회)·EC2 full 재채점 공식수치는 아래 백테스트 문서의 TODO 참조.
구 `serving/fct_signal_scores.parquet`(v0)는 2026-12-05 제거(버전관리로 복구 가능).
C단계 실험 산출물은 `iceberg_warehouse/stage_c_silver/stage3/d_stage/`로 정리됨(기존 `_claude_tmp` 대체).
