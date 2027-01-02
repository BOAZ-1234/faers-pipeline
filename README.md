# FAERS Pipeline

**부작용 신고에서 검토할 신호를 찾고, 근거가 연결된 보고서로 정리합니다.**

BOAZ · 약물 안전성 신호 탐지 파이프라인 & 근거조사 에이전트

[프로젝트](#프로젝트-한눈에-보기) · [데모](#데모) · [파이프라인](#데이터-파이프라인) · [근거조사](#근거조사-에이전트) · [검증](#검증과-운영) · [로컬 실행](#로컬-실행) · [저장소 안내](#저장소-안내)

![실제 FAERS 대시보드의 성분별 신호 목록과 gadodiamide 신호의 근거조사 보고서](docs/assets/faers-dashboard.png)

## 프로젝트 한눈에 보기

FDA의 FAERS 자발보고에서 같은 약물이 제품명, 성분명, 여러 언어로 들어옵니다. 이 프로젝트는 이름을 성분 기준으로 통일하고 **성분 × 이상반응** 조합의 공동보고를 집계해 검토 우선순위를 매깁니다. 담당자가 대시보드에서 후보를 열면 에이전트가 내부 통계와 필요한 외부 근거를 모아 **출처가 연결된 검토 보고서**를 작성합니다.

| 산출물 | 확인할 수 있는 것 |
| --- | --- |
| **신호 순위표** | 성분별 공동보고 건수, IC025·ROR·PRR, 우선순위 점수. 검증에 사용한 v6 스냅샷은 성분 × 이상반응 조합 약 380만 행을 서빙합니다. |
| **검토 대시보드** | 한·영 약물명 검색, 시간 추이, 개별 신고 목록. 관계 그래프는 샘플 신고에서 함께 나온 다른 성분과 반응을 보여줍니다. |
| **근거조사 보고서** | 신호 요약, 시간 추이, 비교 맥락, 신고 사례 특성, 기존 인지·문헌, 종합 평가 및 판정 제안. 수치 인용은 도구 출력과 대조합니다. |

> FAERS 자발보고는 발생률이나 인과관계를 확정하는 자료가 아닙니다. 최종 판정과 조치는 담당자가 내립니다.

## 데모

1. **성분으로 찾기.** 대시보드에서 `gadodiamide`를 검색합니다. 한글 제품명이나 영문 브랜드도 입력할 수 있으며, 검색 API가 순위표의 성분명으로 해소합니다.
2. **신호 열기.** `Nephrogenic systemic fibrosis` 행을 선택하면 보고서 작성을 시작합니다. 상세의 시간 추이 차트에서는 체크포인트별 누적 공동보고 건수를 볼 수 있습니다.
3. **근거 확인하기.** 보고서 섹션의 **인용 근거**를 펼쳐 값과 도구 필드를 확인합니다. **조회 출처 및 한계**에서 문헌 PMID와 조회 결과를 보고, 개별 신고 목록을 별도로 확인합니다.

관계 그래프가 쓰는 데이터는 **25만 건 신고 샘플**입니다. 순위표와 보고서의 전체 공동보고 집계는 각자의 데이터에서 조회하므로, 그래프의 연결 건수와 집계값은 다를 수 있습니다. [관계 그래프 구현과 테스트](https://github.com/BOAZ-1234/faers-pipeline/pull/102)

## 데이터 파이프라인

![FAERS 시스템 아키텍처. 상단은 FDA 분기 신고를 EC2의 Airflow가 처리해 S3에 발행하는 배치 흐름. 하단은 DuckDB와 FastAPI가 데이터를 서빙하고 LangGraph가 외부 근거와 Claude 초안을 연결해 인용을 검증하는 흐름.](docs/assets/faers-architecture.png)

[확대 이미지](docs/assets/faers-architecture.png) · [편집용 SVG](docs/assets/faers-architecture.svg)

| 단계 | 처리 | 코드 |
| --- | --- | --- |
| **A · 적재** | 분기별 신고 파일에서 DEMO·DRUG·REAC·OUTC를 읽어 Iceberg에 적재하고 신고 버전을 관리합니다. | [`bronze/`](bronze/) |
| **C · 표준화** | 제품명과 원문 표기를 성분 사전으로 해소합니다. 성분을 확정한 뒤 집계하기 때문에 B보다 먼저 실행합니다. | [`silver/`](silver/) |
| **B · 집계** | 표준화된 성분과 이상반응의 공동보고를 집계하고 IC025 등 불균형 지표를 계산합니다. | [`gold/`](gold/) · [`contracts/dbt/`](contracts/dbt/) |
| **D · 채점** | 검토 우선순위를 산출하고 FDA 참조 신호로 Recall@K, Lift, 시점 재현(PIT) 리드타임을 평가합니다. | [`scoring/`](scoring/) · [`labelset/`](labelset/) |

GitHub Actions가 신규 분기 공개를 확인하면 EC2의 Airflow가 적재부터 품질·분포 점검, S3 발행, 서빙 갱신까지 실행합니다. 자세한 흐름은 [분기 자동화 가이드](dags/README.md)에서 확인할 수 있습니다.

### 순위표를 읽는 법

- `a`는 성분과 이상반응이 함께 보고된 건수입니다. `IC025`는 불균형 지표 IC의 하한이며, 보고서에는 ROR·PRR도 함께 사용합니다. 대시보드의 우선순위 점수는 검토 순서를 정하는 데 씁니다.
- 서빙은 고정 계수의 **v6 순위 모델**을 사용합니다. 분기가 바뀌면 새 집계에 같은 계수를 적용합니다. [v6 재채점 코드](scoring/rescore_v6.py) · [순위표 계약](contracts/ranking.md)
- 백테스트는 FDA 참조 신호와 같은 성분 × 반응 키로 조인합니다. **Recall@K**는 상위 K개 후보가 참조 신호를 얼마나 포함했는지, **Lift**는 무작위 순위 대비 얼마나 집중됐는지를 봅니다. **PIT 리드타임**은 당시 데이터에서 기준을 처음 통과한 시점과 확인 가능한 FDA 조치 시점의 차이입니다. [채점·백테스트](scoring/README.md)

## 근거조사 에이전트

1. **조사 범위를 결정합니다.** 행정·사용 오류 등 제외 대상은 평가를 생략합니다. 공동보고가 3건 미만이거나 IC025가 0 이하인 신호는 핵심 통계만 정리합니다.
2. **근거를 조회합니다.** 유효 신호는 연 단위 체크포인트 추이, 같은 반응이 보고된 다른 성분, 사례 특성과 병용약을 확인합니다. 추가 조회 조건을 충족하면 openFDA 라벨, Europe PMC 문헌, RxNorm 복합제 정보를 확인합니다. FDA 조치 시점이 있는 참조 신호는 리드타임을 함께 표시합니다.
3. **보고서를 작성하고 검증합니다.** LangGraph가 실행을 제어하고 Claude가 보고서를 작성합니다. 인용 값과 본문 수치를 도구 출력과 대조해 위반 사항이 있으면 한 번 다시 작성하며, 여전히 검증되지 않는 섹션은 `자료 부족`으로 표시합니다.

### 보고서에 들어가는 근거

| 근거 | 보고서에서 쓰는 정보 | 해석 범위 |
| --- | --- | --- |
| **FAERS 내부 집계** | 공동보고 건수, 점수, 시간 추이, 같은 반응을 보고한 다른 성분, 신고 사례 특성 | 타임라인은 연 단위 체크포인트를 사용합니다. 리드타임은 FDA 조치 시점을 연결할 수 있는 신호에 표시합니다. |
| **openFDA** | 약품 라벨의 이상반응·경고 항목에서 대상 용어가 확인되는지 조회 | 이상반응란과 경고란을 구분합니다. 조회한 라벨과 표현 범위 안에서 해석합니다. |
| **Europe PMC** | 검색된 관련 논문과 PMID | 검색 결과를 검토 근거로 연결합니다. |
| **RxNorm 및 병용약 집계** | 함께 보고된 성분과 복합제 구성 확인 | 복합제 구성 정보와 개별 신고에서 실제 사용한 제품은 다를 수 있습니다. |

인용은 도구 이름, 필드, 값으로 구성합니다. 시계열은 분기명으로, 병용약은 성분명으로 행을 가리킬 수 있으며, 검증기는 해당 행의 값과 비교합니다. 근거가 비어 있는 항목은 `자료 부족`으로 표시합니다. [보고서 스키마](agent/schemas/report.py) · [인용 검증 코드](agent/evaluation/verify_citations.py)

## 검증과 운영

| 무엇을 검증하나 | 확인 방법 |
| --- | --- |
| **순위 품질** | FDA 참조 신호를 기준으로 Recall@K, Lift, 시점 재현 리드타임을 평가합니다. |
| **신규 분기 데이터** | Airflow에서 적재 건수와 dbt 계약을 확인하고, Evidently로 직전 분기와 신고·성분 분포를 비교합니다. 실패 판정이면 새 산출물을 서빙으로 넘기지 않습니다. |
| **배포 데이터 버전** | S3에 날짜별 산출물을 먼저 올린 뒤 `serving/current.json`으로 읽을 묶음을 지정합니다. [발행·롤백 코드](pipeline/release.py) |
| **코드와 에이전트** | PR에서 Ruff, pytest, dbt 검사를 실행합니다. 에이전트 테스트는 약한 신호의 조기 종료, API 응답과 보고서 인용의 일치, 잘못된 분기·병용약 인용 거부를 확인합니다. |

**실데이터 검증** · 실제 S3 파일 9개를 동기화해 3,805,363행을 적재했습니다. 위 데모 신호에서 Claude Sonnet 5.5 첫 응답의 인용 위반은 0건이었고, 6개 섹션과 시간 추이 차트, 개별 신고 목록을 브라우저에서 확인했습니다. 통합 시점의 관련 로컬 pytest 146개도 통과했습니다. [통합 PR 및 검증 기록](https://github.com/BOAZ-1234/faers-pipeline/pull/103)

## 로컬 실행

Python 3.11, AWS CLI, 프로젝트 S3 버킷의 읽기 권한이 필요합니다. 아래 `faers`는 로컬 AWS 프로필 이름에 맞춰 바꿉니다.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r serving/requirements.txt

AWS_PROFILE=faers python serving/sync_data.py
python -m uvicorn serving.app:app --port 8000
```

[대시보드](http://localhost:8000)에서 신호를 열거나 [API 문서](http://localhost:8000/docs)에서 `POST /dossier`를 확인할 수 있습니다. Claude를 사용하려면 서버 환경에 `FAERS_DOSSIER_MODEL`과 `ANTHROPIC_API_KEY` 또는 `ANTHROPIC_AUTH_TOKEN`을 설정합니다. 모델 설정 없이 실행하면 조회한 근거로 템플릿 보고서를 작성합니다. Docker 및 세부 설정은 [서빙 가이드](serving/README.md) · [Docker 가이드](docker/README.md)를 참고하세요.

### API에서 같은 신호 조사하기

```bash
curl -X POST http://localhost:8000/dossier \
  -H 'Content-Type: application/json' \
  -d '{"ingredient":"gadodiamide","pt":"Nephrogenic systemic fibrosis"}'
```

| 경로 | 확인할 데이터 |
| --- | --- |
| `GET /resolve?q=...` | 제품명·브랜드명에 대응하는 성분 |
| `GET /top`, `GET /signals/{ingredient}` | 전체 또는 성분별 신호 목록 |
| `GET /pair`, `GET /timeline/pair` | 선택한 성분 × 이상반응의 통계와 시계열 |
| `GET /cases`, `GET /comeds`, `GET /graph` | 개별 신고 목록, 병용약 집계, 공동보고 관계 |
| `POST /dossier` | 보고서, 도구별 근거와 조회 상태, 타임라인 |

## 저장소 안내

| 하고 싶은 일 | 먼저 볼 곳 |
| --- | --- |
| 순위 산정과 평가 지표 이해하기 | [채점·백테스트](scoring/README.md) · [순위표 계약](contracts/ranking.md) |
| 대시보드/API를 실행하고 응답 확인하기 | [서빙 가이드](serving/README.md) · [대시보드 코드](serving/ui/index.html) |
| 에이전트의 분기와 인용 검증 읽기 | [워크플로](agent/graph/workflow.py) · [인용 검증](agent/evaluation/verify_citations.py) |
| 분기 갱신과 운영 흐름 살펴보기 | [분기 자동화](dags/README.md) · [데이터 모니터링](monitoring/README.md) · [인프라](infra/README.md) |
| 개발에 참여하기 | [기여 가이드](CONTRIBUTING.md) · [테스트](tests/) |
