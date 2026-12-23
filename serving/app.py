"""FAERS signal-scores serving layer.

DuckDB(인메모리) + FastAPI 로 fct_signal_scores 순위표를 저지연 API 로 서빙한다.
Trino/카탈로그/워커 없이 단일 프로세스. 163MB / 3.8M 행은 메모리 상주로 충분.

데이터 소스는 FAERS_SIGNALS_SOURCE 환경변수로 지정:
  - 로컬 파케이:  _probe/data/fct_signal_scores.parquet (기본값)
  - S3:          s3://bucket/key/fct_signal_scores.parquet  (httpfs 자동 로드)

실행:
  uvicorn serving.app:app --host 0.0.0.0 --port 8000
  # 문서: http://localhost:8000/docs
"""
from __future__ import annotations

import math
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal, Optional

import duckdb
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel

UI_INDEX = Path(__file__).resolve().parent / "ui" / "index.html"

# ---------------------------------------------------------------------------
# 설정
# ---------------------------------------------------------------------------
# 런타임 데이터는 로컬 캐시 serving/data/ 에서 읽는다(= git 제외).
# 그 캐시는 `python serving/sync_data.py` 로 S3(원본)에서 1회 채운다.
# 각 경로는 환경변수로 덮어쓸 수 있고, 값이 s3:// 면 DuckDB httpfs 로 직접 읽는다.
DATA_DIR = Path(__file__).resolve().parent / "data"

DEFAULT_SOURCE = str(DATA_DIR / "fct_signal_scores.parquet")
SOURCE = os.environ.get("FAERS_SIGNALS_SOURCE", DEFAULT_SOURCE)
# raw_drug_name → resolved_ingredient_set 해소 사전(브랜드→성분 검색) + 식약처 한글 제품명.
# 콤마/os.pathsep 로 여러 파일. 값이 s3:// 면 직접 읽음(AWS_PROFILE=faers 또는 EC2 Role).
DEFAULT_RESOLUTION = ",".join([
    str(DATA_DIR / "resolution_merged.csv"),
    str(DATA_DIR / "kfda_product_ingredient.csv"),
])
RESOLUTION_SOURCE = os.environ.get("FAERS_RESOLUTION_SOURCE", DEFAULT_RESOLUTION)
# 리액션(MedDRA PT) 영문→한글 병기 사전. MedDRA 한국어판(MSSO) pt.asc 조인 산출(라이선스).
# CSV 스키마: pt_canon(영문 PT 소문자), pt(영문), kor(한글). 없으면 영문으로 폴백.
DEFAULT_RX_KOR = str(DATA_DIR / "reaction_kor.csv")
REACTION_KOR_SOURCE = os.environ.get("FAERS_REACTION_KOR_SOURCE", DEFAULT_RX_KOR)
# 공동 보고 성분 그룹화 JSON (case-overlap; 표시 레이어 — 탐지/순위 불변).
DEFAULT_COREPORT = str(DATA_DIR / "coreport_clusters.json")
COREPORT_SOURCE = os.environ.get("FAERS_COREPORT_SOURCE", DEFAULT_COREPORT)

# 식약처 제품명→성분 사전만 따로(에이전트 ⑥). resolution 은 영문 표기와 섞여 한국 제품만 고를 수 없다.
KFDA_SOURCE = os.environ.get("FAERS_KFDA_SOURCE", str(DATA_DIR / "kfda_product_ingredient.csv"))
# 개별 신고 목록(에이전트 ⑦). build_case_list.py 산출물 — 커서 메모리에 올리지 않고 파일에서 바로 읽는다.
CASE_LIST_SOURCE = os.environ.get("FAERS_CASE_LIST_SOURCE", str(DATA_DIR / "case_list.parquet"))
# 관계 그래프(/graph) 전용 25만 건 샘플 케이스 우주. caseid 전수가 아니라 이 샘플 안에서만 집계한다.
KG_CASE_SOURCE = os.environ.get("FAERS_KG_CASE_SOURCE", str(DATA_DIR / "kg_case.parquet"))
KG_CASE_EVENT_SOURCE = os.environ.get("FAERS_KG_CASE_EVENT_SOURCE", str(DATA_DIR / "kg_case_event.parquet"))
KG_DRUG_CASE_SOURCE = os.environ.get("FAERS_KG_DRUG_CASE_SOURCE", str(DATA_DIR / "kg_drug_case.parquet"))
# 분기별 스냅샷 패널(에이전트 ② signal_timeline 원천) + FDA 조치 정답(리드타임 계산용). 둘 다 선택 —
# 없으면 /timeline/pair 는 503(panel) 또는 lead_quarters 가 항상 null(gold).
PANEL_SOURCE = os.environ.get("FAERS_PANEL_SOURCE", str(DATA_DIR / "panel_all.parquet"))
GOLD_SOURCE = os.environ.get("FAERS_GOLD_SOURCE", str(DATA_DIR / "gold_cases.csv"))
# 병용약 집계(에이전트 ⑧). build_comeds.py 산출물 — 상위 N 신호만 사전집계(상위 밖 쌍은 없음).
COMEDS_SOURCE = os.environ.get("FAERS_COMEDS_SOURCE", str(DATA_DIR / "comeds.parquet"))

# 정렬 허용 컬럼 (화이트리스트 — 문자열 포맷 주입 방지)
ORDERABLE = {
    "ic025": "ic025",
    "ic": "ic",
    "ror": "ror",
    "prr": "prr",
    "a": "a",
    "score_c2": "score_c2",  # 신호 우선순위 점수(SPS) — v6(scoring_v6_loga) 학습 순위점수(0~1, 전 행 채움)
}
MAX_LIMIT = 500

# ── 비(非)이상반응 PT denylist ────────────────────────────────────────────
# FAERS 상위를 점령하지만 임상적 이상반응이 아닌 PT들: 효능/반응 부족, 허가외
# 사용, 투약·조제 오류, 제품/기기 사용 이슈, 노출·비특이 플레이스홀더.
# (예: "Off label use" 2위 168만건, "Drug ineffective" 1위 249만건 — 신호 왜곡.)
# 중독/자해·질병경과·용량초과(toxicity) 등 임상적으로 유의한 건 의도적으로 제외하지 않음.
NON_AE_PT = {
    # 효능 / 반응 부족
    "drug ineffective", "drug ineffective for unapproved indication",
    "drug effect decreased", "drug effect incomplete",
    "drug effective for unapproved indication",
    "therapeutic product effect decreased", "therapeutic product effect incomplete",
    "therapeutic response decreased", "therapeutic response shortened",
    "therapeutic response unexpected", "therapy non-responder",
    "therapy partial responder", "treatment failure",
    "drug resistance", "pathogen resistance", "drug tolerance decreased",
    # 허가외 / 사용 이슈
    "off label use", "product use in unapproved indication",
    "product use issue", "intentional product use issue",
    "intentional product misuse", "product complaint",
    "suspected off label use", "product ineffective for unapproved use",
    # 투약 / 조제 / 경로 오류
    "medication error", "drug administration error", "product administration error",
    "circumstance or information capable of leading to medication error",
    "incorrect dose administered", "incorrect dose administered by device",
    "incorrect drug administration duration", "incorrect product administration duration",
    "incorrect route of drug administration", "incorrect route of product administration",
    "inappropriate schedule of drug administration",
    "inappropriate schedule of product administration",
    "drug dose omission", "drug dose omission by device",
    "product dose omission", "product dose omission in error",
    "product dose omission issue", "intentional dose omission",
    "extra dose administered", "expired product administered",
    "contraindicated product administered",
    "wrong technique in device usage process", "wrong technique in drug usage process",
    "wrong technique in product usage process",
    "prescribed overdose", "prescribed underdose", "underdose",
    # 제품 품질 / 물류 / 처방
    "product availability issue", "product dispensing error",
    "product preparation error", "product storage error", "product storage issue",
    "product prescribing error", "product prescribing issue",
    "product label confusion", "product physical issue", "product quality issue",
    "product substitution issue", "product adhesion issue",
    # 기기(기계적·사용) 이슈 — 약물 이상반응 아님
    "device breakage", "device delivery system issue", "device difficult to use",
    "device dislocation", "device expulsion", "device issue", "device leakage",
    "device malfunction", "device use error", "needle issue",
    # 노출 / 비특이 플레이스홀더
    "no adverse event", "unevaluable event", "adverse event",
    "adverse drug reaction", "adverse reaction",
    "accidental exposure to product", "exposure via skin contact",
    "exposure during pregnancy", "maternal exposure during pregnancy",
    "foetal exposure during pregnancy", "maternal exposure timing unspecified",
    "treatment noncompliance", "therapy cessation", "therapy interrupted",
}
# 파라미터 없이 WHERE 에 끼울 정적 SQL (소문자 비교, 작은따옴표 이스케이프).
_DENY_SQL = "lower(pt) NOT IN (" + ",".join(
    "'" + p.replace("'", "''") + "'" for p in sorted(NON_AE_PT)
) + ")"

# 전역 커넥션 (startup 에서 채움)
_con: Optional[duckdb.DuckDBPyConnection] = None
# 리액션 PT 영문(canonical, 소문자) → 한글명
_rx_kor: dict[str, str] = {}

# 공동 보고 성분 그룹화 (case-overlap Jaccard+containment; 표시 레이어, startup 로드)
_coreport: dict = {}


# ---------------------------------------------------------------------------
# 응답 모델
# ---------------------------------------------------------------------------
class Signal(BaseModel):
    ingredient: Optional[str]
    pt: Optional[str]
    a: Optional[int]
    a_plus_b: Optional[int]
    a_plus_c: Optional[int]
    n: Optional[int]
    ic: Optional[float]
    ic025: Optional[float]
    ror: Optional[float]
    prr: Optional[float]
    solo_case_count: Optional[int]
    combo_case_count: Optional[int]
    # scoring_v2 (C2) — 게이트통과 쌍만 채워짐. 없는 소스(scoring_v0)에선 전부 None.
    score_c2: Optional[float] = None
    rank_c2: Optional[int] = None
    strong_miss: Optional[int] = None
    death_frac: Optional[float] = None
    dechal_frac: Optional[float] = None
    rechal_frac: Optional[float] = None  # v6 순위표엔 없음(None). 컬럼이 추가되면 그대로 나간다.
    recency: Optional[float] = None


class PtContext(BaseModel):
    n_drugs: int
    n_signal_drugs: int
    rank: int
    pct: float
    rank_ic025: int


class CaseRow(BaseModel):
    caseid: str
    report_dt: Optional[str]          # FDA 접수일
    event_q: Optional[str]            # 이상반응 발생 분기(미기재 많음)
    age: Optional[float]              # 세
    sex: Optional[str]
    country: Optional[str]            # 발생국, 없으면 보고국
    role: str                         # 이 성분의 역할 PS/SS
    outcomes: list[str]               # DE·LT·HO·DS·CA·RI·OT
    other_suspects: list[str]         # 같은 신고의 다른 의심약 (최대 20개)
    n_other_suspects: int
    comeds: list[str]                 # 병용약(role C) (최대 20개)
    n_comeds: int


class CaseList(BaseModel):
    total_cases: int
    cases: list[CaseRow]


class ComedRow(BaseModel):
    co_ingredient: str                # 함께 보고된 성분
    co_count: int                     # 이 쌍의 신고 중 그 성분이 함께 든 건수(role PS/SS/C)
    share: Optional[float]            # co_count / a
    containment: Optional[float]      # co_count / 그 성분 전체 사례수(복합제·단짝 의심 지표)
    co_total_cases: Optional[int]
    has_signal: bool                  # 그 성분×같은 PT 도 신호 기준(a>=3, ic025>0)을 넘나
    co_ic025: Optional[float]
    co_a: Optional[int]


class Comeds(BaseModel):
    ingredient: str
    pt: str
    a: int                            # 이 쌍의 전체 신고 수(= 순위표 a)
    comeds: list[ComedRow]


class DrugProfile(BaseModel):
    ingredient: str
    kr_products: list[str]
    n_kr_products: int


class GraphNode(BaseModel):
    id: str                 # "ing::<name>" 또는 "pt::<name>" (타입 섞여도 겹치지 않게)
    type: Literal["ingredient", "pt"]
    label: str
    is_center: bool         # 선택한 성분×PT 두 노드만 true


class GraphEdge(BaseModel):
    source: str              # GraphNode.id
    target: str
    weight: int              # 공유 케이스 수(= 관계 강도)
    kind: Literal["signal", "comedication", "co_reaction"]
    role: Optional[Literal["suspect", "concomitant", "both"]] = None  # kind=comedication 만


class Graph(BaseModel):
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    sample_cases: int        # 중심 쌍에서 쓴 케이스 수(<=100 샘플)
    caveat: str


class QuarterPoint(BaseModel):
    q: int                  # 선형 분기 인덱스 = year*4 + (분기-1) (scoring.pit.quarter_index 와 동일 인코딩)
    quarter_label: str      # 사람이 읽는 표기 (예: "2016Q2")
    a: float                 # 이 체크포인트까지의 누적 공동보고 건수(분기별 신규 건수가 아님)
    ic025: Optional[float]


class SignalTimeline(BaseModel):
    series: list[QuarterPoint]
    first_q: Optional[int]           # 게이트(a>=3, ic025>0) 최초 통과 분기. 한 번도 없으면 null
    first_quarter_label: Optional[str]
    trend: Optional[Literal["increasing", "decreasing", "flat"]]  # 최근 체크포인트 구간별 신규 건수(누적 a의 1차 차분) 기울기 부호
    lead_quarters: Optional[int]     # action_q - first_q. gold 양성이 아니거나 게이트 미통과면 null


class Stats(BaseModel):
    rows: int
    ingredients: int
    pts: int
    source: str


# ---------------------------------------------------------------------------
# 앱 수명주기: startup 시 파케이를 인메모리 테이블로 적재 + 인덱스
# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    global _con
    con = duckdb.connect(database=":memory:")
    # S3 소스면 httpfs + aws 로드 후 credential_chain secret 생성.
    # 자격증명은 AWS 기본 체인(env → 프로파일 → EC2 인스턴스 Role)에서 가져오므로
    # EC2(faers-ec2-role)에서 띄우면 키 주입 없이 프라이빗 버킷을 읽는다.
    need_s3 = any(
        s and s.startswith("s3://")
        for s in (
            SOURCE, RESOLUTION_SOURCE, KFDA_SOURCE, CASE_LIST_SOURCE,
            KG_CASE_SOURCE, KG_CASE_EVENT_SOURCE, KG_DRUG_CASE_SOURCE,
            PANEL_SOURCE, GOLD_SOURCE, COMEDS_SOURCE,
        )
    )
    if need_s3:
        region = os.environ.get("FAERS_S3_REGION", "ap-northeast-2")
        con.execute("INSTALL httpfs; LOAD httpfs;")
        con.execute("INSTALL aws; LOAD aws;")
        con.execute(
            "CREATE OR REPLACE SECRET faers_s3 "
            f"(TYPE s3, PROVIDER credential_chain, REGION '{region}')"
        )
    con.execute(
        "CREATE TABLE signals AS SELECT * FROM read_parquet(?)",
        [SOURCE],
    )
    # 점/범위 조회 가속용 ART 인덱스
    con.execute("CREATE INDEX idx_ing ON signals(ingredient)")
    con.execute("CREATE INDEX idx_pt ON signals(pt)")
    # 선택: 약명→성분 해소 사전 (브랜드·한글 검색). 실패해도 서빙은 계속.
    # 콤마/os.pathsep 로 여러 파일 지정 가능(예: 영문 resolution_merged + 식약처 한글사전).
    if RESOLUTION_SOURCE:
        srcs = [s.strip() for s in RESOLUTION_SOURCE.replace(os.pathsep, ",").split(",") if s.strip()]
        made = False
        for src in srcs:
            try:
                sel = (
                    "SELECT raw_drug_name, resolved_ingredient_set "
                    "FROM read_csv_auto(?, header=true)"
                )
                if not made:
                    con.execute(f"CREATE TABLE resolution AS {sel}", [src])
                    made = True
                else:
                    con.execute(f"INSERT INTO resolution {sel}", [src])
            except Exception as exc:  # pragma: no cover
                print(f"[resolve] 사전 적재 실패({src}): {exc}")
        if made:
            con.execute("CREATE INDEX idx_raw ON resolution(raw_drug_name)")
    # 에이전트 ⑥⑦② 원천 (선택). 파일이 없으면 해당 API만 503(gold 없으면 lead_quarters 만 null).
    for name, src, ddl in (
        ("panel", PANEL_SOURCE, "CREATE TABLE panel AS SELECT * FROM read_parquet('{src}')"),
        ("gold", GOLD_SOURCE,
         # key 는 'ingredient||pt' 합성키(scoring.keys.make_key 와 동일 구분자).
         "CREATE TABLE gold AS SELECT split_part(key, '||', 1) AS ingredient, "
         "split_part(key, '||', 2) AS pt, action_q "
         "FROM read_csv_auto('{src}', header=true)"),
        ("kfda", KFDA_SOURCE,
         # 사전은 염 이름과 성분명을 같이 적는다(노바스크 = 'Amlodipine Besylate|Amlodipine').
         # 그대로 세면 단일제가 복합제로 보이므로, 목록 안 다른 성분명으로 시작하는 염 이름은 빼고 센다.
         # brand = 함량·괄호 앞까지의 이름(노바스크정5밀리그람(…) → 노바스크정).
         "CREATE TABLE kfda AS WITH p AS ("
         "  SELECT DISTINCT trim(raw_drug_name) AS product, list_distinct(list_transform("
         "    string_split(resolved_ingredient_set, '|'), lambda x: lower(trim(x)))) AS ings "
         "  FROM read_csv_auto('{src}', header=true, all_varchar=true)) "
         "SELECT product, coalesce(nullif(trim(regexp_extract(product, '^[^0-9(]+')), ''), product) AS brand, "
         "  unnest(ings) AS ing, len(list_filter(ings, lambda x: "
         "    len(list_filter(ings, lambda y: starts_with(x, y || ' '))) = 0)) AS n_ing FROM p"),
        ("case_list", CASE_LIST_SOURCE,
         "CREATE VIEW case_list AS SELECT * FROM read_parquet('{src}')"),
        ("kg_case", KG_CASE_SOURCE,
         "CREATE VIEW kg_case AS SELECT * FROM read_parquet('{src}')"),
        ("kg_case_event", KG_CASE_EVENT_SOURCE,
         "CREATE VIEW kg_case_event AS SELECT * FROM read_parquet('{src}')"),
        ("kg_drug_case", KG_DRUG_CASE_SOURCE,
         "CREATE VIEW kg_drug_case AS SELECT * FROM read_parquet('{src}')"),
        ("comeds", COMEDS_SOURCE,
         "CREATE VIEW comeds AS SELECT * FROM read_parquet('{src}')"),
    ):
        try:
            con.execute(ddl.format(src=src.replace("'", "''")))
        except duckdb.Error as exc:
            print(f"[{name}] 적재 실패({src}): {type(exc).__name__}")
    for tbl, idx_sql in (
        ("panel", "CREATE INDEX idx_panel ON panel(ingredient, pt)"),
        ("gold", "CREATE INDEX idx_gold ON gold(ingredient, pt)"),
    ):
        if con.execute(
            "SELECT count(*) FROM information_schema.tables WHERE table_name = ?", [tbl]
        ).fetchone()[0]:
            con.execute(idx_sql)
    # 리액션 PT 영문→한글 병기 사전 (선택). MedDRA 한국어판 조인 산출물.
    if REACTION_KOR_SOURCE and Path(REACTION_KOR_SOURCE).exists():
        try:
            import csv as _csv
            with open(REACTION_KOR_SOURCE, encoding="utf-8-sig", newline="") as fh:
                for row in _csv.DictReader(fh):
                    pc = (row.get("pt_canon") or "").strip().lower()
                    kor = (row.get("kor") or "").strip()
                    if pc and kor:
                        _rx_kor[pc] = kor
        except Exception as exc:  # pragma: no cover
            print(f"[i18n] 리액션 한글사전 적재 실패: {exc}")
    # 공동 보고 그룹화 JSON 로드 (있으면).
    if COREPORT_SOURCE and Path(COREPORT_SOURCE).exists():
        try:
            import json as _json
            with open(COREPORT_SOURCE, encoding="utf-8") as fh:
                _coreport.update(_json.load(fh))
        except Exception as exc:  # pragma: no cover
            print(f"[coreport] 공동보고 그룹 적재 실패: {exc}")
    _con = con
    yield
    con.close()
    _con = None


app = FastAPI(
    title="FAERS Signal Scores API",
    description="FAERS 약물-이상반응 신호 순위표(fct_signal_scores) 서빙 계층",
    version="0.1.0",
    lifespan=lifespan,
)


def _cur() -> duckdb.DuckDBPyConnection:
    if _con is None:  # pragma: no cover
        raise HTTPException(status_code=503, detail="store not ready")
    return _con.cursor()  # 요청마다 독립 커서 (스레드 안전)


def _clean(v):
    # inf/-inf/nan 는 JSON 비호환 → None. (ror/prr 는 b·c=0 일 때 발산)
    if isinstance(v, float) and not math.isfinite(v):
        return None
    return v


def _rows_to_signals(cur) -> list[Signal]:
    cols = [d[0] for d in cur.description]
    return [Signal(**{c: _clean(v) for c, v in zip(cols, r)}) for r in cur.fetchall()]


def _qlabel(q: int) -> str:
    """선형 분기 인덱스(quarter_index 의 역함수) → '2016Q2' 표기."""
    return f"{q // 4}Q{q % 4 + 1}"


# ---------------------------------------------------------------------------
# 엔드포인트
# ---------------------------------------------------------------------------
@app.get("/", include_in_schema=False)
def ui():
    """검토 메일함 프론트(serving/ui/index.html)를 같은 오리진에서 서빙."""
    return FileResponse(UI_INDEX)


@app.get("/health")
def health() -> dict:
    return {"status": "ok" if _con is not None else "loading"}


@app.get("/coreport")
def coreport() -> dict:
    """공동 보고 성분 그룹화 — 같은 PT 공유 성분쌍의 case-overlap(Jaccard+containment) 클러스터.
    표시 레이어(탐지/순위/점수 불변). global-latest 스냅샷 기준(과거 인과/동시발생률 아님).
    representative=표시용 대표. 데이터 없으면 {}."""
    return _coreport


@app.get("/i18n/reactions")
def i18n_reactions() -> dict:
    """리액션 PT 영문(소문자) → 한글명 맵. UI가 순위표 PT 한글 병기에 사용.
    MedDRA 한국어판(MSSO) 미반영 시 빈 맵({})."""
    return _rx_kor


@app.get("/resolve")
def resolve(q: str = Query(..., min_length=1, description="약물명(성분 또는 영문 브랜드)")) -> dict:
    """약물명 → 순위표에 존재하는 성분(ingredient) 해소.

    1) 순위표 ingredient 직매칭(정확/접두)  2) 해소사전 경유 브랜드→성분.
    반환 ingredient 는 순위표에 실재하는 값만(→ 바로 /signals 조회 가능).
    """
    cur = _cur()
    ql = q.strip().lower()
    ings: list[str] = []
    seen: set[str] = set()

    def add(name: str):
        if name and name.lower() not in seen:
            seen.add(name.lower())
            ings.append(name)

    # 1) ingredient 직매칭 (정확 우선, 다음 접두)
    cur.execute(
        "SELECT DISTINCT ingredient FROM signals "
        "WHERE lower(ingredient)=? OR lower(ingredient) LIKE ? "
        "ORDER BY (lower(ingredient)=?) DESC, length(ingredient) LIMIT 10",
        [ql, ql + "%", ql],
    )
    for (ing,) in cur.fetchall():
        add(ing)

    # 2) 해소사전 경유(브랜드 등) — resolution 테이블이 있을 때만
    brand_hits: list[str] = []
    has_res = cur.execute(
        "SELECT count(*) FROM information_schema.tables WHERE table_name='resolution'"
    ).fetchone()[0]
    if has_res:
        # 성분은 '매칭 제품 수'로 정렬 → 주성분(TYLENOL=acetaminophen)이 1순위.
        cur.execute(
            "WITH m AS (SELECT raw_drug_name, "
            "  trim(unnest(string_split(resolved_ingredient_set,'|'))) AS ing "
            "  FROM resolution WHERE lower(raw_drug_name) LIKE ?) "
            "SELECT s.ingredient, count(DISTINCT m.raw_drug_name) AS n FROM m "
            "JOIN (SELECT DISTINCT ingredient FROM signals) s "
            "  ON lower(m.ing)=lower(s.ingredient) "
            "GROUP BY s.ingredient ORDER BY n DESC, length(s.ingredient) LIMIT 30",
            ["%" + ql + "%"],
        )
        for ing, _n in cur.fetchall():
            add(ing)
        # 대표 브랜드명: 짧은(=기본 제형) 순으로.
        cur.execute(
            "SELECT DISTINCT raw_drug_name FROM resolution "
            "WHERE lower(raw_drug_name) LIKE ? ORDER BY length(raw_drug_name) LIMIT 8",
            ["%" + ql + "%"],
        )
        brand_hits = [r[0] for r in cur.fetchall()]

    return {"query": q, "ingredients": ings, "brand_hits": brand_hits[:8],
            "resolver": "dict+signals" if has_res else "signals-only"}


@app.get("/stats", response_model=Stats)
def stats() -> Stats:
    cur = _cur()
    r = cur.execute(
        "SELECT count(*), count(DISTINCT ingredient), count(DISTINCT pt) FROM signals"
    ).fetchone()
    return Stats(rows=r[0], ingredients=r[1], pts=r[2], source=SOURCE)


@app.get("/signals/{ingredient}", response_model=list[Signal])
def signals_by_ingredient(
    ingredient: str,
    order: Literal["ic025", "ic", "ror", "prr", "a", "score_c2"] = "ic025",
    min_a: int = Query(0, ge=0, description="최소 공동보고 건수(a)"),
    min_ic025: Optional[float] = Query(None, description="최소 ic025 (예: 0 = MHRA 게이트)"),
    include_non_ae: bool = Query(False, description="True면 비이상반응 PT(off label use 등)도 포함"),
    limit: int = Query(50, ge=1, le=MAX_LIMIT),
    offset: int = Query(0, ge=0),
) -> list[Signal]:
    """한 성분의 PT별 신호를 정렬 기준 내림차순으로 반환."""
    conds = ["ingredient = ?", "a >= ?"]
    params: list = [ingredient, min_a]
    if min_ic025 is not None:
        conds.append("ic025 >= ?")
        params.append(min_ic025)
    if not include_non_ae:
        conds.append(_DENY_SQL)
    sql = (
        f"SELECT * FROM signals WHERE {' AND '.join(conds)} "
        f"ORDER BY {ORDERABLE[order]} DESC NULLS LAST LIMIT ? OFFSET ?"
    )
    params += [limit, offset]
    cur = _cur()
    cur.execute(sql, params)
    out = _rows_to_signals(cur)
    if not out and offset == 0:
        raise HTTPException(status_code=404, detail=f"no signals for ingredient '{ingredient}'")
    return out


@app.get("/pair", response_model=Signal)
def pair(
    ingredient: str = Query(..., description="성분명"),
    pt: str = Query(..., description="이상반응(PT)"),
) -> Signal:
    """성분×PT 단일 쌍의 신호 통계."""
    cur = _cur()
    cur.execute("SELECT * FROM signals WHERE ingredient = ? AND pt = ? LIMIT 1", [ingredient, pt])
    out = _rows_to_signals(cur)
    if not out:
        raise HTTPException(status_code=404, detail="pair not found")
    return out[0]


@app.get("/pt/context", response_model=PtContext)
def pt_context(
    ingredient: str = Query(..., description="성분명"),
    pt: str = Query(..., description="이상반응(PT)"),
) -> PtContext:
    """같은 PT 가 보고된 전체 성분 속에서 이 성분의 위치.

    목록을 내려주고 클라이언트가 세면 limit(500)에 잘려 성분 수가 틀리므로 여기서 센다.
    """
    cur = _cur()
    row = cur.execute(
        "WITH t AS (SELECT a, ic025 FROM signals WHERE ingredient = ? AND pt = ? LIMIT 1) "
        "SELECT count(*), "
        "  count(*) FILTER (WHERE s.a >= 3 AND s.ic025 > 0), "
        "  count(*) FILTER (WHERE s.a > t.a) + 1, "
        "  count(*) FILTER (WHERE s.ic025 > t.ic025) + 1 "
        "FROM signals s, t WHERE s.pt = ?",
        [ingredient, pt, pt],
    ).fetchone()
    n_drugs, n_signal, rank, rank_ic025 = row
    if not n_drugs:
        raise HTTPException(status_code=404, detail="pair not found")
    return PtContext(n_drugs=n_drugs, n_signal_drugs=n_signal, rank=rank,
                     pct=round(rank / n_drugs * 100, 2), rank_ic025=rank_ic025)


def _require(cur, name: str) -> None:
    if not cur.execute(
        "SELECT count(*) FROM information_schema.tables WHERE table_name = ?", [name]
    ).fetchone()[0]:
        raise HTTPException(status_code=503, detail=f"{name} not loaded")


@app.get("/timeline/pair", response_model=SignalTimeline)
def timeline_pair(
    ingredient: str = Query(..., description="성분명"),
    pt: str = Query(..., description="이상반응(PT)"),
) -> SignalTimeline:
    """성분×PT 의 체크포인트별 추이 + 최초 게이트 통과 시점 + (gold 양성이면) FDA 조치 대비 리드타임.

    게이트는 /top·/signals 와 동일(a>=3, ic025>0). series[].a 는 그 체크포인트까지의 **누적**
    공동보고 건수다(panel_all.parquet 자체가 누적 집계 — 마지막 체크포인트의 a·ic025 가
    fct_signal_scores 의 전체 기간 값과 일치하는 것으로 확인됨). 누적값 자체는 감소할 수
    없으므로, trend 는 마지막 최대 4개 체크포인트 구간의 **1차 차분(그 구간의 신규 건수)**
    증감 부호로 판단한다(차분이 1개뿐이면 그 부호, 점 2개 미만이면 null). panel_all.parquet
    은 분기별이 아니라 연 1회(매년 Q1) 체크포인트라, "최근 4개"는 최근 4분기가 아니라
    최근 4개 연도 지점(대략 3~4년)이고, first_q·lead_quarters 는 최대 3분기 오차를 가질 수 있다.
    """
    cur = _cur()
    _require(cur, "panel")
    rows = cur.execute(
        "SELECT Q, a, ic025 FROM panel WHERE ingredient = ? AND pt = ? ORDER BY Q", [ingredient, pt]
    ).fetchall()
    if not rows:
        raise HTTPException(status_code=404, detail="pair not found")
    series = [QuarterPoint(q=q, quarter_label=_qlabel(q), a=a, ic025=_clean(ic))
              for q, a, ic in rows]
    gated_q = [p.q for p in series if p.a >= 3 and p.ic025 is not None and p.ic025 > 0]
    first_q = gated_q[0] if gated_q else None
    trend = None
    tail = series[-4:]
    if len(tail) >= 2:
        # series[].a 는 누적 건수라 그 자체의 기울기는 절대 음수가 될 수 없다(누적값은 감소하지
        # 않는다 — 마지막 체크포인트의 a 가 fct_signal_scores 전체 기간 a 와 일치하는 것으로 확인).
        # 그래서 인접 체크포인트 간 1차 차분(그 구간의 신규 건수)을 구하고, 그 차분들의 기울기
        # 부호로 추세를 판단한다. 차분이 1개뿐이면(체크포인트 2개) 그 부호를 그대로 쓴다.
        deltas = [tail[i].a - tail[i - 1].a for i in range(1, len(tail))]
        n = len(deltas)
        if n == 1:
            slope = deltas[0]
        else:
            mean_x = (n - 1) / 2
            mean_y = sum(deltas) / n
            num = sum((i - mean_x) * (d - mean_y) for i, d in enumerate(deltas))
            den = sum((i - mean_x) ** 2 for i in range(n))
            slope = num / den
        trend = "increasing" if slope > 0 else "decreasing" if slope < 0 else "flat"
    lead_quarters = None
    if first_q is not None and cur.execute(
        "SELECT count(*) FROM information_schema.tables WHERE table_name = 'gold'"
    ).fetchone()[0]:
        action = cur.execute(
            # gold.ingredient/pt 는 scoring.keys.canonical() 로 소문자 정규화돼 있다
            # (panel/signals 는 MedDRA 원표기 그대로라 pt 대소문자가 다를 수 있음) — 대소문자 무시 비교.
            "SELECT action_q FROM gold WHERE lower(ingredient) = lower(?) AND lower(pt) = lower(?) LIMIT 1",
            [ingredient, pt],
        ).fetchone()
        if action is not None:
            lead_quarters = action[0] - first_q
    return SignalTimeline(
        series=series, first_q=first_q,
        first_quarter_label=_qlabel(first_q) if first_q is not None else None,
        trend=trend, lead_quarters=lead_quarters,
    )


@app.get("/drug/{ingredient:path}/profile", response_model=DrugProfile)
def drug_profile(ingredient: str, limit: int = Query(5, ge=1, le=50)) -> DrugProfile:
    """성분의 한국 허가 제품명.

    판매량 자료가 없어 '대표'는 규칙으로 고른다: 단일성분 → 수출용 아님 → 허가 품목(함량·제형)이 많은 순.
    함량만 다른 제품은 한 이름으로 묶는다. n_kr_products 는 묶기 전 전체 품목 수.
    """
    cur = _cur()
    _require(cur, "kfda")
    total = cur.execute(
        "SELECT count(DISTINCT product) FROM kfda WHERE ing = lower(?)", [ingredient]).fetchone()[0]
    if not total:
        raise HTTPException(status_code=404, detail="no kr product")
    rows = cur.execute(
        "SELECT brand FROM kfda WHERE ing = lower(?) GROUP BY brand "
        "ORDER BY min(n_ing) > 1, bool_and(contains(product, '수출용')), "
        "  count(DISTINCT product) DESC, length(brand), brand LIMIT ?",
        [ingredient, limit],
    ).fetchall()
    return DrugProfile(ingredient=ingredient, kr_products=[r[0] for r in rows], n_kr_products=total)


@app.get("/cases", response_model=CaseList)
def cases(
    ingredient: str = Query(..., description="성분명"),
    pt: str = Query(..., description="이상반응(PT)"),
    limit: int = Query(100, ge=1, le=100),
) -> CaseList:
    """성분×PT 의 개별 신고(최근 접수 순, 최대 100건). total_cases = 순위표의 a."""
    cur = _cur()
    _require(cur, "case_list")
    cur.execute(
        "SELECT * FROM case_list WHERE ingredient = ? AND pt = ? "
        "ORDER BY report_dt DESC NULLS LAST, caseid DESC LIMIT ?", [ingredient, pt, limit])
    cols = [d[0] for d in cur.description]
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    if not rows:
        gated = cur.execute(
            "SELECT a >= 3 AND ic025 > 0 FROM signals WHERE ingredient = ? AND pt = ? LIMIT 1",
            [ingredient, pt]).fetchone()
        if gated is None:
            raise HTTPException(status_code=404, detail="pair not found")
        if gated[0]:  # 통과한 쌍인데 목록에 없음 = 순위표만 새로 받고 목록은 옛것
            raise HTTPException(status_code=503, detail="case_list out of date")
        raise HTTPException(status_code=404, detail="pair below gate")
    return CaseList(total_cases=rows[0]["total_cases"], cases=[CaseRow(**r) for r in rows])


@app.get("/graph", response_model=Graph)
def graph(
    ingredient: str = Query(..., description="성분명"),
    pt: str = Query(..., description="이상반응(PT)"),
    limit: int = Query(15, ge=1, le=50, description="관련 약물·반응 각각 최대 노드 수"),
) -> Graph:
    """성분×PT 중심의 관계 그래프 — 같은 신고에 함께 보고된 다른 약물·반응.

    kg_drug_case·kg_case_event(둘 다 caseid 로 조인되는 25만 건 샘플 케이스 우주) 를 쓴다.
    전체 FAERS 전수가 아니라 이 고정 샘플 안에서만 집계하므로 /comeds 같은 전체 집계와
    수치가 다를 수 있다(caveat 로 명시). 중심 쌍은 ingredient 가 PS/SS(의심약)로 적힌
    케이스 중 pt 도 같이 보고된 것. 관련 약물은 그 케이스들의 다른 성분(PS/SS/I=의심,
    C=병용), 관련 반응은 같은 케이스의 다른 PT.
    """
    cur = _cur()
    _require(cur, "kg_drug_case")
    _require(cur, "kg_case_event")
    center_rows = cur.execute(
        "SELECT DISTINCT d.caseid FROM kg_drug_case d JOIN kg_case_event e USING (caseid) "
        "WHERE d.ingredient = ? AND d.role_cod IN ('PS','SS') AND e.pt = ?",
        [ingredient, pt],
    ).fetchall()
    if not center_rows:
        gated = cur.execute(
            "SELECT a >= 3 AND ic025 > 0 FROM signals WHERE ingredient = ? AND pt = ? LIMIT 1",
            [ingredient, pt],
        ).fetchone()
        if gated is None:
            raise HTTPException(status_code=404, detail="pair not found")
        if gated[0]:  # 게이트는 통과했지만 25만 건 샘플엔 안 잡힘 — 데이터가 낡은 게 아니라 표본 밖
            raise HTTPException(status_code=404, detail="pair not in 250k-case sample")
        raise HTTPException(status_code=404, detail="pair below gate")

    case_ids = [r[0] for r in center_rows]
    placeholders = ",".join("?" for _ in case_ids)

    drug_rows = cur.execute(
        f"SELECT ingredient, role_cod, caseid FROM kg_drug_case WHERE caseid IN ({placeholders}) "
        "AND ingredient <> ? AND role_cod IN ('PS','SS','I','C')",
        case_ids + [ingredient],
    ).fetchall()
    suspect_cases: dict[str, set[str]] = {}
    comed_cases: dict[str, set[str]] = {}
    for name, role_cod, caseid in drug_rows:
        (comed_cases if role_cod == "C" else suspect_cases).setdefault(name, set()).add(caseid)
    drug_names = set(suspect_cases) | set(comed_cases)
    top_drugs = sorted(
        drug_names,
        key=lambda name: len(suspect_cases.get(name, set()) | comed_cases.get(name, set())),
        reverse=True,
    )[:limit]

    rx_rows = cur.execute(
        f"SELECT DISTINCT pt, caseid FROM kg_case_event WHERE caseid IN ({placeholders}) AND pt <> ?",
        case_ids + [pt],
    ).fetchall()
    reaction_cases: dict[str, set[str]] = {}
    for rx, caseid in rx_rows:
        reaction_cases.setdefault(rx, set()).add(caseid)
    top_reactions = sorted(reaction_cases, key=lambda rx: len(reaction_cases[rx]), reverse=True)[:limit]

    nodes = [
        GraphNode(id=f"ing::{ingredient}", type="ingredient", label=ingredient, is_center=True),
        GraphNode(id=f"pt::{pt}", type="pt", label=pt, is_center=True),
    ]
    edges = [GraphEdge(source=f"ing::{ingredient}", target=f"pt::{pt}",
                        weight=len(case_ids), kind="signal")]
    for name in top_drugs:
        both = suspect_cases.get(name, set()) | comed_cases.get(name, set())
        role = "both" if (name in suspect_cases and name in comed_cases) else (
            "suspect" if name in suspect_cases else "concomitant")
        nodes.append(GraphNode(id=f"ing::{name}", type="ingredient", label=name, is_center=False))
        edges.append(GraphEdge(source=f"ing::{ingredient}", target=f"ing::{name}",
                                weight=len(both), kind="comedication", role=role))
    for rx in top_reactions:
        nodes.append(GraphNode(id=f"pt::{rx}", type="pt", label=rx, is_center=False))
        edges.append(GraphEdge(source=f"pt::{pt}", target=f"pt::{rx}",
                                weight=len(reaction_cases[rx]), kind="co_reaction"))

    return Graph(
        nodes=nodes, edges=edges, sample_cases=len(case_ids),
        caveat=f"25만 건 샘플 케이스 기준(공유 {len(case_ids)}건) — 전체 집계(/comeds 등)와 차이가 있을 수 있음",
    )


@app.get("/comeds", response_model=Comeds)
def comeds(
    ingredient: str = Query(..., description="성분명"),
    pt: str = Query(..., description="이상반응(PT)"),
    n: int = Query(20, ge=1, le=50, description="병용약 상위 n 개"),
) -> Comeds:
    """성분×PT 신고에서 함께 보고된 성분 Top n(병용약 교란 점검).

    build_comeds.py 로 상위 N 신호만 사전집계한다 → 상위 밖 쌍은 집계가 없어 404(no_data).
    share=함께 보고된 비율, containment=복합제·단짝 의심 지표. 함께 적혔다는 것일 뿐 인과는 아니다.
    """
    cur = _cur()
    _require(cur, "comeds")
    cur.execute(
        "SELECT co_ingredient, co_count, share, containment, co_total_cases, "
        "       has_signal, co_ic025, co_a, a "
        "FROM comeds WHERE ingredient = ? AND pt = ? "
        "ORDER BY co_count DESC LIMIT ?", [ingredient, pt, n])
    cols = [d[0] for d in cur.description]
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    if not rows:
        exists = cur.execute(
            "SELECT 1 FROM signals WHERE ingredient = ? AND pt = ? LIMIT 1",
            [ingredient, pt]).fetchone()
        if exists is None:
            raise HTTPException(status_code=404, detail="pair not found")
        # 순위표엔 있으나 집계 없음 = 상위 N 밖이거나 병용약이 없던 쌍
        raise HTTPException(status_code=404, detail="comeds unavailable")
    a = rows[0]["a"]
    return Comeds(ingredient=ingredient, pt=pt, a=a,
                  comeds=[ComedRow(**{c: _clean(r[c]) for c in cols if c != "a"}) for r in rows])


@app.get("/top", response_model=list[Signal])
def top_signals(
    order: Literal["ic025", "ic", "ror", "prr", "a", "score_c2"] = "ic025",
    min_a: int = Query(3, ge=0, description="기본 3건 — 희소 노이즈 제거"),
    min_ic025: Optional[float] = Query(None),
    include_non_ae: bool = Query(False, description="True면 비이상반응 PT(off label use 등)도 포함"),
    limit: int = Query(50, ge=1, le=MAX_LIMIT),
    offset: int = Query(0, ge=0),
) -> list[Signal]:
    """전체에서 신호가 강한 성분×PT 쌍 상위 목록."""
    conds = ["a >= ?"]
    params: list = [min_a]
    if min_ic025 is not None:
        conds.append("ic025 >= ?")
        params.append(min_ic025)
    if not include_non_ae:
        conds.append(_DENY_SQL)
    sql = (
        f"SELECT * FROM signals WHERE {' AND '.join(conds)} "
        f"ORDER BY {ORDERABLE[order]} DESC NULLS LAST LIMIT ? OFFSET ?"
    )
    params += [limit, offset]
    cur = _cur()
    cur.execute(sql, params)
    return _rows_to_signals(cur)
