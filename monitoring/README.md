# monitoring — 분기별 데이터 변화 감지

새 분기 데이터가 들어왔을 때 **직전 분기와 비교해서 이상하게 바뀐 게 없는지** 확인한다([Evidently](https://github.com/evidentlyai/evidently) 사용).

```
dev.duckdb ──extract_quarter.py──▶ 2026Q2.parquet ──drift_report.py──▶ summary.json · report.html
             (신고 1건 = 1행)        + 2026Q1.parquet   (두 분기 비교)
```

## 실행

```bash
pip install -r monitoring/requirements.txt

# ① 분기 파일 만들기 (여러 분기를 한 번에 줄 수 있다)
python monitoring/extract_quarter.py --db contracts/dbt/dev.duckdb --quarter 2026Q1 2026Q2

# ② 비교
python monitoring/drift_report.py --reference monitoring/data/2026Q1.parquet \
    --current monitoring/data/2026Q2.parquet --out-dir monitoring/out/2026Q2
```

`--with-raw`를 주면 나이·성별·국가·결과(사망·중대)까지 비교한다. S3 원본(`faers_demo`·`faers_outc`)을 읽으므로 서버에서만 쓴다.

## 파이프라인(Airflow)에서 쓰기

경로 두 개를 넘기고 종료 코드만 보면 된다.

| status | 종료 코드 | 뜻 | 할 일 |
|---|---|---|---|
| `ok` | 0 | 달라진 것 없음 | 그대로 진행 |
| `warn` | 0 | 데이터가 달라짐 | 진행하되 `summary.json`의 `checks`를 알림으로 보내 사람이 확인 |
| `fail` | 1 | 적재·정규화가 잘못됐을 가능성이 큼 | 다음 단계(순위표·서빙 갱신)로 넘기지 않음 |

## 무엇을 보나

| 항목 | `warn` | `fail` |
|---|---|---|
| 입력 파일 (필수 열 없음, 신고 0건, 같은 분기 두 번, 순서 거꾸로, 분기 섞임, 신고 중복) | — | 분포는 보지 않고 바로 `fail` |
| 나이·성별 등이 한쪽 파일에만 있음 | 비교 못 했다고 알림 | — |
| 신고 수 | 20% 이상 변화 | 50% 이상 감소 |
| 성분을 못 찾은 약물 비율 | 3%p 이상 증가 | 10%p 이상 증가 |
| 빈 값 비율 | 10%p 이상 증가 | 전부 빈 값 |
| 분포 (약물 수·부작용 수·나이·성별·국가·결과·성분·부작용 이름) | 거리 0.1 이상 (성분만 0.2) | — |

`summary.json`의 `movers`에는 비율이 크게 바뀐 성분·부작용과 처음 나온 이름이 들어 있다.

### 기준값

`drift_report.py` 위쪽 상수다. 실데이터에서 이어진 분기 9쌍(2024Q1~2026Q2, 분기당 신고 38만~44만 건)을 비교해 정했다.

| 항목 | 평소 범위 | 기준 |
|---|---|---|
| 신고 수 변화 | −12% ~ +12% | 20% |
| 성분 | 0.126 ~ 0.170 | 0.2 |
| 부작용 이름 | 0.078 ~ 0.095 (2026Q2만 0.112) | 0.1 |
| 약물 수 · 부작용 수 · 성분 못 찾은 비율 | 0.001 ~ 0.052 | 0.1 |

이 기준이면 9쌍 중 2026Q2만 `warn`이다. 2026Q2에는 수막종(Meningioma) 신고가 1,281건 → 8,556건으로 늘었고, 그중 8,496건에 medroxyprogesterone이 의심약으로 들어 있다.

나이·성별·국가·결과(`--with-raw`)는 2026Q1→2026Q2 한 쌍에서만 확인했다(모두 0.1 미만). `fail` 기준은 실제로 망가진 분기가 없어 임의로 정했다.

## 알아 둘 것

- 분기는 FDA 접수일(`fda_dt`) 기준이다. FDA가 배포하는 분기 파일과 거의 같지만 완전히 같지는 않다.
- 분포가 바뀌었다고 데이터가 틀린 것은 아니다. 신약 출시나 언론 보도로도 바뀐다.
- `pandas`는 2.x여야 한다. evidently 0.7.23은 pandas 3에서 실행되지 않는다.
- 분기 파일과 보고서는 `data/`·`out/`에 생기고 깃에 올라가지 않는다.
