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
import random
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
# 시점재현(PIT) 타임라인 — 순위 기반 성능평가 JSON(엄밀 as-of 재집계 → IC025 vs v6).
# 과거 gate 기반 타임라인(pit_timeline.json)은 분리 보관(서빙 안 함).
DEFAULT_PIT = str(DATA_DIR / "pit_ranking_timeline.json")
PIT_SOURCE = os.environ.get("FAERS_PIT_TIMELINE_SOURCE", DEFAULT_PIT)
# 공동 보고 성분 그룹화 JSON (case-overlap; 표시 레이어 — 탐지/순위 불변).
DEFAULT_COREPORT = str(DATA_DIR / "coreport_clusters.json")
COREPORT_SOURCE = os.environ.get("FAERS_COREPORT_SOURCE", DEFAULT_COREPORT)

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
    "product preparation error", "product storage error",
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

# "살아있는 대시보드" 버블 차트 — 주제별 상위 PT 풀(startup 집계, 매 방문 랜덤 샘플).
# 각 주제의 집계 기준은 정확히 구분된다(중복 금지):
BUBBLE_THEMES = {
    "top": (
        "가장 많이 보고된 이상반응",
        "SELECT pt, sum(a) v FROM signals WHERE a IS NOT NULL GROUP BY pt",
    ),
    "death": (
        "사망 보고에 많이 동반된 이상반응",
        "SELECT pt, sum(a*death_frac) v FROM signals WHERE death_frac IS NOT NULL GROUP BY pt",
    ),
    "recent": (
        "최근 데이터에서 많이 등장한 이상반응",
        "SELECT pt, sum(a*recency) v FROM signals WHERE recency IS NOT NULL GROUP BY pt",
    ),
    "multi": (
        "여러 성분에서 공통으로 나타난 이상반응",
        "SELECT pt, count(DISTINCT ingredient) v FROM signals WHERE a>=3 AND ic025>0 GROUP BY pt",
    ),
}
_bubble_pools: dict[str, list[dict]] = {}  # theme -> [{pt, value}] (상위 POOL개)
BUBBLE_POOL = 80
# PT별 총 FAERS 보고건수(sum a) — 버블 인사이트 카드의 대표 수치용.
_pt_report_count: dict[str, int] = {}
# 시점재현(PIT) 타임라인 시계열 (startup 로드)
_pit_timeline: dict = {}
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
    recency: Optional[float] = None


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
    need_s3 = SOURCE.startswith("s3://") or bool(
        RESOLUTION_SOURCE and RESOLUTION_SOURCE.startswith("s3://")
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
    # 버블 차트 주제별 풀 집계 (startup 1회).
    for theme, (_label, agg) in BUBBLE_THEMES.items():
        try:
            rows = con.execute(
                f"SELECT pt, v FROM ({agg}) WHERE pt IS NOT NULL AND v>0 "
                f"AND {_DENY_SQL} "
                f"ORDER BY v DESC LIMIT {BUBBLE_POOL}"
            ).fetchall()
            _bubble_pools[theme] = [{"pt": r[0], "value": float(r[1])} for r in rows]
        except Exception as exc:  # pragma: no cover
            print(f"[bubbles] 주제 {theme} 집계 실패: {exc}")
            _bubble_pools[theme] = []
    # PT별 총 보고건수(sum a) 사전집계 — 버블 인사이트 카드용.
    try:
        for pt, s in con.execute(
            "SELECT pt, sum(a) FROM signals WHERE a IS NOT NULL AND pt IS NOT NULL GROUP BY pt"
        ).fetchall():
            _pt_report_count[pt] = int(s)
    except Exception as exc:  # pragma: no cover
        print(f"[bubbles] PT 보고건수 집계 실패: {exc}")
    # PIT 타임라인 JSON 로드 (있으면).
    if PIT_SOURCE and Path(PIT_SOURCE).exists():
        try:
            import json as _json
            with open(PIT_SOURCE, encoding="utf-8") as fh:
                _pit_timeline.update(_json.load(fh))
        except Exception as exc:  # pragma: no cover
            print(f"[timeline] PIT 타임라인 적재 실패: {exc}")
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


@app.get("/bubbles")
def bubbles(
    theme: str = Query("random", description="top·death·recent·multi·random"),
    n: int = Query(0, ge=0, le=30, description="버블 개수(0=랜덤 10~15)"),
) -> dict:
    """살아있는 대시보드용 — 주제별 상위 PT 풀에서 매번 랜덤 샘플.

    버블 크기는 value(주제별 집계값)에 비례. 각 버블에 count(=총 보고건수 sum a)도 실어
    프런트의 인사이트 카드(총 보고건수 + 관련 성분 TOP3)에서 쓴다.
    """
    if theme == "random" or theme not in BUBBLE_THEMES:
        theme = random.choice(list(BUBBLE_THEMES))
    pool = _bubble_pools.get(theme, [])
    k = n or random.randint(10, 15)
    picked = random.sample(pool, min(k, len(pool))) if pool else []
    bubbles = []
    for p in picked:
        b = {"pt": p["pt"], "value": p["value"],
             "count": _pt_report_count.get(p["pt"], int(p["value"]))}
        kr = _rx_kor.get(p["pt"].lower())
        if kr:
            b["pt_kr"] = kr
        bubbles.append(b)
    label, _agg = BUBBLE_THEMES[theme]
    return {"theme": theme, "label": label, "bubbles": bubbles}


@app.get("/timeline")
def timeline() -> dict:
    """시점재현(PIT) 타임라인 — 순위 기반 성능(IC025 vs v6) 분기별 누적 Recall@K + 리드타임.
    엄밀 as-of 재집계. 데이터 없으면 {}."""
    return _pit_timeline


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


@app.get("/pt/{pt}/top", response_model=list[Signal])
def top_ingredients_for_pt(
    pt: str,
    order: Literal["ic025", "ic", "ror", "prr", "a", "score_c2"] = "ic025",
    min_a: int = Query(0, ge=0),
    min_ic025: Optional[float] = Query(None),
    limit: int = Query(50, ge=1, le=MAX_LIMIT),
    offset: int = Query(0, ge=0),
) -> list[Signal]:
    """한 이상반응(PT)에 대해 신호가 강한 성분 상위 목록."""
    conds = ["pt = ?", "a >= ?"]
    params: list = [pt, min_a]
    if min_ic025 is not None:
        conds.append("ic025 >= ?")
        params.append(min_ic025)
    sql = (
        f"SELECT * FROM signals WHERE {' AND '.join(conds)} "
        f"ORDER BY {ORDERABLE[order]} DESC NULLS LAST LIMIT ? OFFSET ?"
    )
    params += [limit, offset]
    cur = _cur()
    cur.execute(sql, params)
    out = _rows_to_signals(cur)
    if not out and offset == 0:
        raise HTTPException(status_code=404, detail=f"no signals for pt '{pt}'")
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
