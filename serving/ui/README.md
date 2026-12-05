# 신호 검토 메일함 UI (HTML 프론트)

기획 §4·§8(`_probe/new/기획_최종.md`)의 검토 메일함 화면. Linear 톤 단일 페이지
(`index.html`, 바닐라 HTML/CSS/JS)로, FastAPI(`serving/app.py`)가 **같은 오리진**에서 서빙한다.
그래서 페이지 JS 의 `fetch('/top')`·`fetch('/pair')` 에 CORS 설정이 필요 없다.

W1 수직 슬라이스: **메일함 목록(상태별 그룹) → 후보 상세 → Activity(툴콜 로그) → 상태 판정.**

## 실행

```bash
pip install -r serving/requirements.txt

uvicorn serving.app:app --port 8000
# 브라우저로 http://localhost:8000/  (API 와 UI 가 한 포트)
```

- API 가 뜨면 페이지 상단에 `Triage · live API`, 목록이 실데이터로 채워진다.
- API 를 못 잡으면(`fetch` 실패) 페이지는 `· mock` 으로 **내장 목업**을 보여준다(디자인 확인용).

## 데이터 소스

- 프론트는 API 만 호출한다(`index.html` 안에서 직접 fetch). 별도 데이터 레이어 없음.
- API 소스는 `FAERS_SIGNALS_SOURCE` 환경변수로 교체:
  - 기본(로컬): `_probe/data/fct_signal_scores.parquet` — **구버전 scoring_v0**(stats만,
    `rank_c2`·`death_frac` 없음 → 순위는 IC025 내림차순, Death/Lead/Label 은 `미연결` 표시).
  - **v5 C2(S3)**: `FAERS_SIGNALS_SOURCE=s3://.../serving/scoring_v2/dt=20261125/fct_signal_scores.parquet`
    (`AWS_PROFILE=faers`). → `rank_c2`/`score_c2`/`death_frac` 채워짐.

## 현재 범위 / TODO

| 영역 | 상태 |
|---|---|
| 메일함 목록·상태 그룹(Unreviewed/In review/Accepted/On hold/Rejected) | ✅ 실 API `/top` |
| 후보 상세·Properties 레일(IC025·a·ROR·PRR) | ✅ 실 API `/pair` |
| 서술 초안 + Activity 툴콜 로그 | ✅ 실 수치 인용 (search_signals·signal_detail) |
| 상태 판정·코멘트 | ✅ 클릭 동작 (세션 메모리) |
| 우선순위 | ⚠ IC025 버킷에서 파생(UI 휴리스틱, 임상 우선순위 아님) |
| Death frac.·Lead time·FDA label·Labels·Assignee | ⬜ 소스/에이전트 미연결 → `미연결` 표기 (W2~) |
| 문헌 근거(PubMed)·근거 패널 | ⬜ 에이전트 미연결 (W2~) |
| verify_citations(환각 차단) | ⬜ 코드 검증 노드 (W4) |
| 판정·의견 영구 저장 | ⬜ 현재 세션 메모리 (W4 SQLite) |

> 디자인 원본: 아티팩트 "Signal Triage"(Linear 클론). 그 하드코딩 데이터를 `/top`·`/pair`
> fetch 로 교체한 것이 이 파일. 없는 필드는 날조하지 않고 `미연결` 로 둔다.
