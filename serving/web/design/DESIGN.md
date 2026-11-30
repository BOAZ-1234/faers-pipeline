# FAERS 대시보드 디자인 시스템

데모 대시보드의 **구조 원칙·토큰·부품**. 화면 내용이 바뀌어도 이 규칙과 CSS를 그대로 쓴다.

```
serving/web/
  index.html       ← 화면 뼈대(앱 막대 · 약 프로필 · 전체 성과). 위쪽 테마 비교 막대는 테마가 정해지면 지운다
  app.js           ← 그리기. data.js 가 준 값만 그리고, 없는 값(null)은 그 칸을 뺀다
  data.js          ← 데이터 층. 예시 모드 / API 모드(?api=주소)
  design/
    DESIGN.md      ← 이 문서
    base.css       ← 구조·부품(fx-*). 수치는 전부 테마 변수에서 받음 — 테마가 바뀌어도 안 고침
    themes/        ← report.css(A) · console.css(B) · editorial.css(C)
```

보는 법: `python3 -m http.server 8765 --directory serving/web` → `http://localhost:8765/`
- 테마 고정해서 열기: `?theme=console`
- 실제 API로 열기: `?api=http://localhost:8000` (아래 §6)

---

## 1. 구조 — 왜 이렇게 생겼나

이건 보고서가 아니라 **도구**다. 사람이 하는 일은 "약 하나를 찾아서, 그 약의 위험 신호를 보는 것"이고, 화면은 그 순서를 그대로 따른다.

| 결정 | 이유 |
|---|---|
| **검색창은 앱 막대에 항상** | 어느 화면에서든 다음 약을 바로 찾는다. 검색이 페이지 한가운데 있으면 한 번 쓰고 끝나는 데모처럼 보인다 |
| **약 하나 = 페이지 하나 (약 프로필)** | 주식 앱의 종목 페이지처럼. 머리에 이름 · 같은 성분으로 묶인 다른 이름들 · 숫자 셋(신고·신호·첫 신호) |
| **다른 이름들은 칩으로** | "이름 통일"을 문장으로 설명하지 않고 보여준다. 검색한 이름이 강조 칩으로 들어가 있다 |
| **주인공은 분포도 하나** | 그 약의 모든 부작용을 점으로(가로 = 함께 신고 건수, 세로 = 신호 강도). 신호 기준을 넘는 구역을 칠해서, 기준 설명 없이 "칠한 데 들어온 게 신호"로 읽힌다 |
| **점을 고르면 오른쪽에 상세** | 목록 → 상세 화면 전환 없이, 같은 화면에서 비교하며 본다 |
| **상세는 그림 셋** | 실제 vs 우연이면(막대 두 줄 + 배수) / 우리 첫 탐지 → FDA 조치(시간 띠 하나) / 사망·호전 비율 |
| **목록은 아래에, 짧게** | 분포도가 주인공이라 표는 보조. 상위 8개만 |
| **전체 성과는 별도 탭** | 약 하나가 아니라 프로젝트 전체의 답. 큰 숫자 하나(3.5년) + 근거 셋 + 점 분포 하나 |

### 원칙
1. **화면마다 주인공 하나.** 같은 크기의 카드를 나란히 깔지 않는다. 가장 중요한 것이 가장 크다.
2. **글로 설명하지 않는다.** 설명 문단·리드 문장 없음. 그림이 할 수 있으면 그림으로, 꼭 필요한 설명은 ⓘ 툴팁(`.fx-tip`)으로.
3. **라벨은 짧게.** "함께 신고", "우연이면", "언제 잡았나" — 명사구, 3~5자.
4. **카드 대신 선.** 영역은 굵은 선 하나(본문 시작)와 가는 선(칸 나눔)으로. 둥근 카드 상자를 쓰지 않는다.
5. **색은 의미로만.** 강조색 = 우리 탐지·선택. 신호색 = 위험 신호(칠한 구역·신호 점·막대). 그 외는 회색.
6. **숫자는 고정폭, 오른쪽 정렬.** 표에서 자릿수가 세로로 맞아야 비교된다.
7. **한계는 숨기지 않되 길게 쓰지 않는다.** ⓘ 하나로 결과 옆에.

### 하지 말 것 (템플릿처럼 보이는 것)
- 번호 붙은 구역 제목 + 설명 문단의 반복("01 / 제목 / 리드")
- 같은 크기 숫자 카드 3~4개 나란히
- 모든 것을 둥근 카드에 담기
- 이모지, 그라디언트, 그림자
- 장식용 손글씨·형광펜 (구조가 해결할 문제를 장식으로 덮지 않는다)

---

## 2. 토큰 (테마가 채우는 변수)

새 테마 = 아래 변수를 채운 CSS 파일 하나. 화면 HTML에 색 코드나 px 글자 크기를 직접 쓰지 않는다.

| 분류 | 변수 |
|---|---|
| 바탕 | `--bg` `--surface` `--surface-2` |
| 글자 | `--ink` `--ink-2` `--ink-3` |
| 선 | `--rule` `--rule-strong` `--rule-w` `--rule-w-strong` `--panel-border` |
| 강조 | `--accent` `--accent-ink` `--accent-wash` `--on-accent` |
| 신호 | `--signal` `--signal-ink` `--signal-wash` |
| 주의 | `--watch-ink` `--watch-wash` |
| 표·막대 | `--row-hover` `--row-selected` `--row-pad` `--meter-track` `--meter-h` |
| 글꼴 | `--font-ui` `--font-display` `--font-num` `--font-kpi` · `--display-weight` `--display-tracking` `--label-weight` `--label-tracking` `--kicker-tracking` `--kicker-case` `--kpi-weight` `--kpi-tracking` |
| 크기 | `--fs-micro` `--fs-small` `--fs-body` `--fs-lead` `--fs-h3` `--fs-h2` `--fs-title`(약 이름) `--fs-stat`(머리 숫자·배수) `--fs-kpi` `--fs-hero`(전체 성과 큰 숫자) |
| 간격 | `--sp-1` … `--sp-8` `--gutter` `--page-max` |
| 모양 | `--radius` `--badge-radius` |

## 3. 테마 세 가지

구조·부품은 같고 **글꼴·색·밀도·모서리**만 다르다.

| | A 규제 보고서 | B 분석 콘솔 | C 데이터 저널리즘 |
|---|---|---|---|
| 느낌 | FDA 안전성 서한 | 관제실·리서치 툴 | 신문 인터랙티브 |
| 바탕 | 종이색 | 어두움 | 흰색 |
| 제목 | 세리프(Noto Serif KR) | 고딕(Pretendard) | 아주 굵은 고딕 |
| 강조 / 신호 | 짙은 청록 / 산화 적색 | 형광 청록 / 주홍 | 주홍 하나 |
| 밀도 | 보통 | 촘촘 | 넉넉 |
| 어울리는 자리 | 심사·전문가 발표 | 노트북 라이브 시연 | 최종 발표·포스터 |
| 약점 | 다소 딱딱 | 프로젝터에서 뭉개질 수 있음 | 강조=신호라 의미 구분이 약함 |

## 4. 부품

| 부품 | 클래스 |
|---|---|
| 앱 막대 | `.fx-bar` > `.fx-brand` · `.fx-find`(검색) · `.fx-tabs` |
| 페이지 | `.fx-page` |
| 약 머리 | `.fx-head` > `.fx-head__name` · `.fx-aliases` > `.fx-chip`(`--hit` `--more`) · `.fx-stats` > `.fx-stat__v/__k`(`.fx-stat--sig`) |
| 본문 2단 | `.fx-main` (그림 \| 상세, 900px 아래에서 쌓임) |
| 작은 라벨 | `.fx-label` |
| 툴팁 | `.fx-tip > span` |
| 분포도 | `svg.fx-scatter` (`.zone` `.zone-line` `.pt` `.pt--sig` `.sel` `.plab` `.grid` `.axis-t` `.axis-l`) |
| 상세 | `.fx-d__top` `.fx-d__title` `.fx-d__en` `.fx-block` |
| 실제 vs 우연 | `.fx-vs` (`__k` `__bar` `__bar--exp` `__v` `__x`) |
| 시간 띠 | `.fx-strip` (`__line` `__gap` `__us` `__fda` `__t` `__ends`) + `.fx-lead` |
| 비율 둘 | `.fx-facts` |
| 목록 | `.fx-listhead` · `.fx-table` · `.fx-meter` · `.fx-badge--signal/--watch/--none` |
| 전체 성과 | `.fx-over` > `.fx-big` · `.fx-trio` · `svg.fx-dots` |

## 5. 데이터 규칙

- 판정: 기준 미달 = `IC025 ≤ 0` 또는 `a < 3` / 신호 = 통과 / 강한 신호 = 통과 + `IC025 ≥ 2`(표시용 구분)
- 분포도 축 고정: 가로 `a` 1~1,000 로그, 세로 IC025 −2~6. 약마다 축이 바뀌면 비교가 안 된다
- 목록 막대 범위 고정 [−1, 6], 0 기준선
- 점 분포(전체 성과): 오른쪽 끝 = FDA 조치, 왼쪽일수록 더 먼저, 눈금 "N년 전"
- 예시 데이터는 화면 어딘가에 "예시"로 표시

## 6. 데이터 연결

화면은 `data.js` 의 세 함수만 부른다. 실제 데이터로 바꿀 때 **app.js 는 손대지 않는다.**

| 함수 | 돌려주는 것 | 예시 모드 | API 모드(`?api=`) |
|---|---|---|---|
| `resolve(입력)` | `{ ingredient, matchedFrom, aliases }` | 예시 이름표 | 이름→성분 API 없음 → 입력을 성분명으로, `aliases: null` |
| `drug(성분)` | 부작용 배열 `{ pt, ko, a, ic025, expected, reports, us, fda, death, dechal }` | 예시 38개 | `GET /signals/{성분}?limit=500` (장수연 `feat/serving-duckdb-api`). `expected = a_plus_b × a_plus_c / n` 으로 계산, 나머지 부가 정보는 `null` |
| `overview()` | `{ gold, early, medianQ, maxQ, leadsQ }` | 11/24 실측 숫자 + 예시 분포 | 아직 예시(엔드포인트 없음) |

**없는 값은 칸째 빠진다** (확인함): `aliases` 없으면 이름 칩 없음 · `us` 없으면 "첫 신호" 숫자와 시간 띠 없음 · `death` 없으면 비율 칸 없음. 연결 실패 / 성분 없음은 문구를 나눠 보여준다.

API 모드 전제: 화면(8765)과 API(8000)가 포트가 달라 **API에 CORS 허용**(`fastapi.middleware.cors.CORSMiddleware`)이 필요하다. 아니면 FastAPI가 `serving/web` 을 정적 파일로 같이 서빙하면 된다 — 장수연과 정할 것.

채워야 할 것:

| 화면 요소 | 필요한 것 | 지금 |
|---|---|---|
| 분포도·목록·우연이면 | `/signals/{ingredient}` | 있음 |
| 다른 이름 칩, 브랜드명 검색 | 이름→성분 API (`raw_name_entity_map` + `resolution_merged`) | 없음 |
| 사망·호전 비율 | `fct_signal_ranking_input` 서빙(#78 피처) | 서빙은 `fct_signal_scores`만 |
| 첫 탐지·FDA 조치 시점 | `first_detection.csv` + 정답지 | 릴리즈에 있음, API 없음 |
| 전체 성과 점 분포 | `leadtime_rows.csv` → `overview().leadsQ` | 릴리즈에 있음, 지금은 예시 분포 |
