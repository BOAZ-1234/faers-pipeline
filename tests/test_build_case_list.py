"""serving/build_case_list.py — 함정이 든 작은 가짜 데이터로 개별 신고 목록 생성을 검증한다.

중간 표(int_signal_*)는 실제 dbt 모델 SQL로 만든다. 순위표와 세는 기준이 같은지가 핵심이라서다.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

duckdb = pytest.importorskip("duckdb")

from serving import build_case_list as bcl  # noqa: E402

GOLD = Path(__file__).resolve().parents[1] / "contracts" / "dbt" / "models" / "gold"


def drug(caseid, ver, fda, seq, role, name, ings, pts):
    return [(caseid, f"{caseid}{ver}", seq, ver, fda, role, name, ings, "", pt) for pt in pts]


CDR = [
    # 100: 옛 버전엔 rash·warfarin 이 있었지만 최신판(2)엔 없다 → 섞이면 안 됨
    *drug("100", 1, "20190101", 1, "PS", "ASPIRIN", "aspirin", ["rash", "headache"]),
    *drug("100", 1, "20190101", 2, "C", "WARFARIN", "warfarin", ["rash", "headache"]),
    *drug("100", 2, "20240301", 1, "PS", "ASPIRIN", "aspirin", ["headache"]),
    *drug("100", 2, "20240301", 2, "C", "ADVIL", "ibuprofen", ["headache"]),
    *drug("100", 2, "20240301", 3, "C", "MYSTERY PILL", None, ["headache"]),
    # 200: 복합제 SS, 다른 의심약 PS
    *drug("200", 1, "20250601", 1, "SS", "EXCEDRIN", "aspirin|caffeine", ["headache"]),
    *drug("200", 1, "20250601", 2, "PS", "ADVIL", "ibuprofen", ["headache"]),
    # 300: 같은 성분이 두 행 → 1건으로 세야 함
    *drug("300", 1, "20230101", 1, "SS", "ASPIRIN", "aspirin", ["headache"]),
    *drug("300", 1, "20230101", 2, "PS", "BAYER", "aspirin", ["headache"]),
    # 400: aspirin 이 병용약(C)뿐 → aspirin 건수에 안 들어감
    *drug("400", 1, "20250101", 1, "C", "ASPIRIN", "aspirin", ["headache"]),
    *drug("400", 1, "20250101", 2, "PS", "ADVIL", "ibuprofen", ["headache"]),
]
DEMO = [  # primaryid, caseid, caseversion, fda_dt, age, age_cod, sex, reporter_country, occr_country, event_dt
    ("1001", "100", "1", "20190101", "10", "YR", "M", "KR", "KR", "2018"),
    ("1002", "100", "2", "20240301", "18", "MON", "F", "US", "KR", "20231115"),
    ("2001", "200", "1", "20250601", "7", "DEC", "UNK", "US", "", "202505"),
    ("3001", "300", "1", "20230101", "999", "YR", "M", None, None, "2022"),
    ("4001", "400", "1", "20250101", "50", "", "M", "JP", "JP", None),
]
OUTC = [("1001", "DE"), ("1002", "HO"), ("1002", "LT"), ("1002", "HO"), ("4001", "OT")]


def _setup(con, scores_path, a_headache=3):
    con.execute("attach ':memory:' as src")
    con.execute("use src")
    con.execute("create table fct_case_drug_reaction(caseid varchar, primaryid varchar, drug_seq integer, "
                "caseversion integer, fda_dt varchar, role_cod varchar, drugname varchar, "
                "ingredient_set varchar, unii varchar, pt varchar)")
    con.executemany("insert into fct_case_drug_reaction values (?,?,?,?,?,?,?,?,?,?)", CDR)
    con.execute("create table outc_src(primaryid varchar, outc_cod varchar)")
    con.executemany("insert into outc_src values (?,?)", OUTC)
    con.execute("create table drug_src(primaryid varchar, drug_seq varchar, dechal varchar, rechal varchar)")
    con.execute("create table demo_src(primaryid varchar, caseid varchar, caseversion varchar, fda_dt varchar, "
                "age varchar, age_cod varchar, sex varchar, reporter_country varchar, occr_country varchar, "
                "event_dt varchar)")
    con.executemany("insert into demo_src values (?,?,?,?,?,?,?,?,?,?)", DEMO)
    for m in ["int_signal_latest_version", "int_signal_case", "int_signal_drug_flags",
              "int_signal_case_drug", "int_signal_case_reac"]:
        sql = (GOLD / f"{m}.sql").read_text(encoding="utf-8")
        sql = re.sub(r"\{\{\s*config\(.*?\)\s*\}\}", "", sql)
        sql = re.sub(r"\{\{\s*ref\('(\w+)'\)\s*\}\}", r"\1", sql)
        sql = re.sub(r"iceberg_scan\('[^']*faers_(outc|drug)'\)", r"\1_src", sql)
        con.execute(f"create table {m} as {sql}")
    con.execute("use memory")
    con.execute(
        "copy (select * from (values ('aspirin', 'headache', ?::int, 1.0), ('ibuprofen', 'headache', 2, 1.0), "
        "('caffeine', 'headache', 9, -0.5)) t(ingredient, pt, a, ic025)) "
        f"to '{scores_path.as_posix()}' (format parquet)", [a_headache])


@pytest.fixture
def con():
    c = duckdb.connect()
    yield c
    c.close()


def _build(con, tmp_path, per_pair=100, **kw):
    scores, out = tmp_path / "scores.parquet", tmp_path / "case_list.parquet"
    _setup(con, scores, **kw)
    pairs, rows = bcl.run_build(con, str(scores), "src.demo_src", "src.outc_src", out, per_pair, buckets=3)
    cur = con.execute(f"select * from read_parquet('{out.as_posix()}')")
    cols = [d[0] for d in cur.description]
    return pairs, rows, [dict(zip(cols, r)) for r in cur.fetchall()]


def test_only_gated_pairs_and_count_equals_a(con, tmp_path):
    pairs, rows, data = _build(con, tmp_path)
    assert (pairs, rows) == (1, 3)  # ibuprofen a<3, caffeine ic025<0 은 제외
    assert {r["total_cases"] for r in data} == {3}
    assert [r["caseid"] for r in data] == ["200", "100", "300"]  # 최근 접수 순


def test_case_details_use_latest_version(con, tmp_path):
    by = {r["caseid"]: r for r in _build(con, tmp_path)[2]}
    c = by["100"]
    assert (c["age"], c["sex"], c["country"], c["event_q"]) == (1.5, "F", "KR", "2023Q4")
    assert (c["role"], c["report_dt"], c["outcomes"]) == ("PS", "2024-03-01", ["HO", "LT"])  # 옛 버전 DE 없음
    assert c["comeds"] == ["MYSTERY PILL", "ibuprofen"]  # warfarin 은 옛 버전, 미해소 약은 원문
    assert c["other_suspects"] == []


def test_roles_missing_values_and_other_suspects(con, tmp_path):
    by = {r["caseid"]: r for r in _build(con, tmp_path)[2]}
    assert by["200"]["role"] == "SS"
    assert by["200"]["other_suspects"] == ["caffeine", "ibuprofen"]
    assert (by["200"]["age"], by["200"]["sex"], by["200"]["country"]) == (70.0, None, "US")
    assert by["300"]["role"] == "PS"  # 두 행 중 하나라도 PS 면 PS
    assert (by["300"]["age"], by["300"]["event_q"], by["300"]["outcomes"]) == (None, None, [])


def test_per_pair_limit_keeps_total(con, tmp_path):
    _, rows, data = _build(con, tmp_path, per_pair=2)
    assert rows == 2
    assert [r["caseid"] for r in data] == ["200", "100"]
    assert {r["total_cases"] for r in data} == {3}


def test_mismatch_stops_without_file(con, tmp_path):
    with pytest.raises(bcl.Mismatch):
        _build(con, tmp_path, a_headache=4)
    assert not (tmp_path / "case_list.parquet").exists()


@pytest.mark.parametrize("a, ok", [(3, True), (5, False)])
def test_check_mode(con, tmp_path, a, ok):
    scores = tmp_path / "scores.parquet"
    _setup(con, scores, a_headache=a)
    if ok:
        assert bcl.run_check(con, str(scores)) == 1
    else:
        with pytest.raises(bcl.Mismatch):
            bcl.run_check(con, str(scores))
