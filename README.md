<h1 align="center">FAERS Pipeline</h1>

<p align="center"><strong>부작용 신고에서 검토할 신호를 찾고, 근거가 연결된 보고서로 정리합니다.</strong></p>

<p align="center">BOAZ · 약물 안전성 신호 탐지 파이프라인 &amp; 근거조사 에이전트</p>

<p align="center">
  <a href="#프로젝트-한눈에-보기">프로젝트</a> ·
  <a href="#데이터-파이프라인">파이프라인</a> ·
  <a href="#근거조사-에이전트">근거조사</a> ·
  <a href="#로컬-실행">로컬 실행</a> ·
  <a href="#저장소-안내">저장소 안내</a>
</p>

<p align="center">
  <img src="docs/assets/faers-dashboard.png" width="1000" alt="실제 FAERS 대시보드의 성분별 신호 목록과 gadodiamide 신호의 근거조사 보고서">
</p>

## 프로젝트 한눈에 보기

FDA의 FAERS 자발보고에서 같은 약물이 제품명, 성분명, 여러 언어로 들어옵니다. 이 프로젝트는 이름을 성분 기준으로 통일하고 **성분 × 이상반응** 조합의 공동보고를 집계해 검토 우선순위를 매깁니다. 담당자가 대시보드에서 후보를 열면 에이전트가 내부 통계와 필요한 외부 근거를 모아 **출처가 연결된 검토 보고서**를 작성합니다.

| 산출물 | 확인할 수 있는 것 |
| --- | --- |
| **신호 순위표** | 성분별 공동보고 건수, IC025·ROR·PRR, 우선순위 점수. 검증에 사용한 v6 스냅샷은 성분 × 이상반응 조합 약 380만 행을 서빙합니다. |
| **검토 대시보드** | 한·영 약물명 검색, 시간 추이, 개별 신고 목록. 관계 그래프는 샘플 신고에서 함께 나온 다른 성분과 반응을 보여줍니다. |
| **근거조사 보고서** | 신호 요약, 시간 추이, 비교 맥락, 신고 사례 특성, 기존 인지·문헌, 종합 평가 및 판정 제안. 수치 인용은 도구 출력과 대조합니다. |

> FAERS 자발보고는 발생률이나 인과관계를 확정하는 자료가 아닙니다. 최종 판정과 조치는 담당자가 내립니다.

## 데이터 파이프라인

```mermaid
flowchart LR
    FDA["FDA 분기별 신고"] --> A["A · 원본 적재"]
    A --> C["C · 약물명 표준화"]
    C --> B["B · 성분 × 반응 집계"]
    B --> D["D · 채점과 백테스트"]
    D --> S3["S3 · 서빙 산출물"]
    S3 --> API["DuckDB + FastAPI"]
    API --> UI["신호 검토 대시보드"]
```

| 단계 | 처리 | 코드 |
| --- | --- | --- |
| **A · 적재** | 분기별 신고 파일에서 DEMO·DRUG·REAC·OUTC를 읽어 Iceberg에 적재하고 신고 버전을 관리합니다. | [`bronze/`](bronze/) |
| **C · 표준화** | 제품명과 원문 표기를 성분 사전으로 해소합니다. 성분을 확정한 뒤 집계하기 때문에 B보다 먼저 실행합니다. | [`silver/`](silver/) |
| **B · 집계** | 표준화된 성분과 이상반응의 공동보고를 집계하고 IC025 등 불균형 지표를 계산합니다. | [`gold/`](gold/) · [`contracts/dbt/`](contracts/dbt/) |
| **D · 채점** | 검토 우선순위를 산출하고 FDA 참조 신호로 Recall@K, Lift, 시점 재현(PIT) 리드타임을 평가합니다. | [`scoring/`](scoring/) · [`labelset/`](labelset/) |

GitHub Actions가 신규 분기 공개를 확인하면 EC2의 Airflow가 적재부터 품질·분포 점검, S3 발행, 서빙 갱신까지 실행합니다. 자세한 흐름은 [분기 자동화 가이드](dags/README.md)에서 확인할 수 있습니다.

## 근거조사 에이전트

1. **조사 범위를 결정합니다.** 행정·사용 오류 등 제외 대상은 평가를 생략합니다. 공동보고가 3건 미만이거나 IC025가 0 이하인 신호는 핵심 통계만 정리합니다.
2. **근거를 조회합니다.** 유효 신호는 연 단위 체크포인트 추이, 같은 반응이 보고된 다른 성분, 사례 특성과 병용약을 확인합니다. 추가 조회 조건을 충족하면 openFDA 라벨, Europe PMC 문헌, RxNorm 복합제 정보를 확인합니다. FDA 조치 시점이 있는 참조 신호는 리드타임을 함께 표시합니다.
3. **보고서를 작성하고 검증합니다.** LangGraph가 실행을 제어하고 Claude가 보고서를 작성합니다. 인용 값과 본문 수치를 도구 출력과 대조해 위반 사항이 있으면 한 번 다시 작성하며, 여전히 검증되지 않는 섹션은 `자료 부족`으로 표시합니다.

**실데이터 검증** · `gadodiamide × Nephrogenic systemic fibrosis`를 실제 S3 데이터로 열었을 때, Claude Sonnet 5.5의 첫 응답에서 6개 섹션 모두 인용 검증을 통과했습니다. 시간 추이 차트와 개별 신고 목록도 브라우저에서 확인했습니다. [통합 PR 및 검증 기록](https://github.com/BOAZ-1234/faers-pipeline/pull/103)

## 로컬 실행

Python, AWS CLI, 프로젝트 S3 버킷의 읽기 권한이 필요합니다. 아래 `faers`는 로컬 AWS 프로필 이름에 맞춰 바꿉니다.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r serving/requirements.txt

AWS_PROFILE=faers python serving/sync_data.py
python -m uvicorn serving.app:app --port 8000
```

[대시보드](http://localhost:8000)에서 신호를 열거나 [API 문서](http://localhost:8000/docs)에서 `POST /dossier`를 확인할 수 있습니다. Claude를 사용하려면 서버 환경에 `FAERS_DOSSIER_MODEL`과 `ANTHROPIC_API_KEY` 또는 `ANTHROPIC_AUTH_TOKEN`을 설정합니다. 모델 설정 없이 실행하면 조회한 근거로 템플릿 보고서를 작성합니다. Docker 및 세부 설정은 [서빙 가이드](serving/README.md) · [Docker 가이드](docker/README.md)를 참고하세요.

## 저장소 안내

| 하고 싶은 일 | 먼저 볼 곳 |
| --- | --- |
| 순위 산정과 평가 지표 이해하기 | [채점·백테스트](scoring/README.md) · [순위표 계약](contracts/ranking.md) |
| 대시보드/API를 실행하고 응답 확인하기 | [서빙 가이드](serving/README.md) · [대시보드 코드](serving/ui/index.html) |
| 에이전트의 분기와 인용 검증 읽기 | [워크플로](agent/graph/workflow.py) · [인용 검증](agent/evaluation/verify_citations.py) |
| 분기 갱신과 운영 흐름 살펴보기 | [분기 자동화](dags/README.md) · [데이터 모니터링](monitoring/README.md) · [인프라](infra/README.md) |
| 개발에 참여하기 | [기여 가이드](CONTRIBUTING.md) · [테스트](tests/) |
