"""분기 요약(extract_quarter)과 분기 비교(drift_report) 테스트. S3 없이 가짜 데이터로 돌린다."""
import json
import sys

import numpy as np
import pandas as pd
import pytest

duckdb = pytest.importorskip("duckdb")
pytest.importorskip("evidently")

from monitoring import drift_report as dr  # noqa: E402
from monitoring import extract_quarter as eq  # noqa: E402


@pytest.fixture
def con(tmp_path):
    db = tmp_path / "dev.duckdb"
    c = duckdb.connect(str(db))
    c.execute("create table fct_case_drug_reaction(caseid varchar, primaryid varchar, drug_seq int, caseversion int, "
              "fda_dt varchar, role_cod varchar, drugname varchar, ingredient_set varchar, unii varchar, pt varchar)")
    rows = []
    # P1: 복합제(의심) + 병용약 + 못 찾은 약, 부작용 2개 → 펼치면 6행
    for pt in ("Nausea", "Rash"):
        rows += [("C1", "P1", 1, 1, "20260401", "PS", "SINEMET", "carbidopa|levodopa", "", pt),
                 ("C1", "P1", 2, 1, "20260401", "C", "ADVIL", "ibuprofen", "", pt),
                 ("C1", "P1", 3, 1, "20260401", "SS", "???", None, "", pt)]
    rows += [("C1", "P0", 1, 1, "20260331", "PS", "ADVIL", "ibuprofen", "", "Rash"),   # 직전 분기의 옛 버전
             ("C2", "P2", 1, 1, "20260630", "PS", "ADVIL", "ibuprofen", "", "Rash"),   # 분기 마지막 날
             ("C3", "P3", 1, 1, "20260701", "PS", "ADVIL", "ibuprofen", "", "Rash")]   # 다음 분기
    c.executemany("insert into fct_case_drug_reaction values (?,?,?,?,?,?,?,?,?,?)", rows)
    c.close()
    c = duckdb.connect()
    c.execute(f"attach '{db.as_posix()}' as src (read_only)")
    yield c
    c.close()


def test_extract_one_row_per_report(con, tmp_path):
    out = tmp_path / "2026Q2.parquet"
    assert eq.extract(con, "2026Q2", out) == 2
    p1, p2 = duckdb.sql(f"select * from '{out.as_posix()}' order by primaryid").df().to_dict("records")
    assert (p1["primaryid"], p1["n_drugs"], p1["n_reactions"]) == ("P1", 3, 2)
    assert p1["unresolved_frac"] == pytest.approx(1 / 3)
    assert list(p1["ingredients"]) == ["carbidopa", "levodopa"]    # 병용약 ibuprofen은 빠진다
    assert list(p1["reactions"]) == ["Nausea", "Rash"]
    assert (p2["primaryid"], p2["n_drugs"], p2["quarter"]) == ("P2", 1, "2026Q2")
    assert eq.extract(con, "2026Q1", tmp_path / "q1.parquet") == 1  # 옛 버전도 접수된 분기에 남는다


def test_extract_adds_patient_and_outcome(con, tmp_path):
    con.execute("create table demo as select * from (values "
                "('P1','20260401','6','DEC','F','KR','US'), ('P2','20260630','40',NULL,'UNK','','JP')) "
                "t(primaryid, fda_dt, age, age_cod, sex, occr_country, reporter_country)")
    con.execute("create table outc as select * from (values ('P1','HO'),('P1','DE')) t(primaryid, outc_cod)")
    out = tmp_path / "2026Q2.parquet"
    assert eq.extract(con, "2026Q2", out, "demo", "outc") == 2
    rows = duckdb.sql(f"select age, sex, country, is_serious, is_death from '{out.as_posix()}' order by primaryid").fetchall()
    assert rows == [(60.0, "F", "KR", True, True), (None, None, "JP", False, False)]


def test_extract_rejects_empty_and_bad_quarter(con, tmp_path):
    with pytest.raises(eq.EmptyQuarter):
        eq.extract(con, "2030Q1", tmp_path / "x.parquet")
    assert not (tmp_path / "x.parquet").exists()
    with pytest.raises(ValueError):
        eq.quarter_range("2026-2")


def reports(seed, n=4000, quarter=None, drugs=2.0, unresolved=0.02, reactions=("Nausea", "Rash", "Headache")):
    r = np.random.default_rng(seed)
    quarter = quarter or ("2026Q1" if seed == 1 else "2026Q2")  # seed 1이 기준 분기
    return pd.DataFrame({
        "quarter": quarter, "primaryid": [f"{seed}-{i}" for i in range(n)],
        "n_drugs": r.poisson(drugs, n) + 1, "n_reactions": r.poisson(2, n) + 1,
        "unresolved_frac": (r.random(n) < unresolved).astype(float),
        "ingredients": [[x] for x in r.choice(["aspirin", "ibuprofen", "metformin"], n)],
        "reactions": [[x] for x in r.choice(list(reactions), n)],
        "age": np.where(r.random(n) < 0.4, np.nan, r.normal(55, 15, n).clip(0, 110)),
        "sex": pd.Series(r.choice(["F", "M", "-"], n, p=[0.5, 0.4, 0.1])).replace("-", None),
        "country": r.choice(["US", "KR", "JP"], n), "is_serious": r.random(n) < 0.4, "is_death": r.random(n) < 0.05,
    })


def names(summary, level):
    return {c["name"] for c in summary["checks"] if c["level"] == level}


def test_same_distribution_is_ok(tmp_path):
    s = dr.compare(reports(1), reports(2, quarter="2026Q2"), tmp_path)
    assert s["status"] == "ok" and s["checks"] == []
    assert set(s["drift_scores"]) == set(dr.NUMERIC + dr.CATEGORICAL) | set(dr.LISTS)
    assert (tmp_path / "report.html").stat().st_size > 10_000
    assert json.loads((tmp_path / "summary.json").read_text(encoding="utf-8")) == s


def test_shifted_distribution_warns(tmp_path):
    s = dr.compare(reports(1), reports(2, drugs=5.0, reactions=("Nausea", "Rash", "Covid-19")), tmp_path)
    assert s["status"] == "warn"
    assert names(s, "warn") == {"n_drugs", "reactions"}
    m = s["movers"]["reactions"]
    assert m["new_count"] == 1 and m["new"][0]["name"] == "Covid-19"
    assert {x["name"] for x in m["changed"][:2]} == {"Covid-19", "Headache"}


def test_ingredient_threshold_is_looser(tmp_path, monkeypatch):
    # 실데이터에서 성분은 평소에도 0.17까지 바뀐다 → 0.1로 보면 매 분기 경고가 뜬다
    scores = {"ingredients": 0.17, "reactions": 0.09, "n_drugs": 0.05}
    monkeypatch.setattr(dr, "distribution_scores", lambda *a: scores)
    assert dr.compare(reports(1), reports(2), tmp_path)["status"] == "ok"
    scores.update(ingredients=0.21, reactions=0.11)
    assert names(dr.compare(reports(1), reports(2), tmp_path), "warn") == {"ingredients", "reactions"}


def test_works_without_raw_columns(tmp_path):
    drop = ["age", "sex", "country", "is_serious", "is_death"]
    s = dr.compare(reports(1).drop(columns=drop), reports(2).drop(columns=drop), tmp_path)
    assert s["status"] == "ok" and "age" not in s["drift_scores"]


def test_column_empty_in_both_quarters_is_reported(tmp_path):
    # 원본과 하나도 이어지지 않으면 두 분기 다 빈 값이 된다 — 조용히 ok로 넘어가면 안 된다
    s = dr.compare(reports(1).assign(age=np.nan), reports(2).assign(age=np.nan), tmp_path)
    assert s["status"] == "warn" and names(s, "warn") == {"age"}


@pytest.mark.parametrize("cur, name", [
    (reports(2, n=1500), "n_reports"),                       # 일부만 적재
    (reports(2, unresolved=0.20), "unresolved_frac"),        # 정규화 실패
    (reports(2).assign(sex=None), "sex"),                    # 열 이름이 바뀌어 전부 빈 값
    (reports(2).assign(reactions=[[]] * 4000), "reactions"),
])
def test_broken_quarter_fails(tmp_path, cur, name):
    s = dr.compare(reports(1), cur, tmp_path)
    assert s["status"] == "fail" and name in names(s, "fail")


@pytest.mark.parametrize("ref, cur, text", [
    (reports(1), reports(2).drop(columns=["unresolved_frac"]), "필수 열"),
    (reports(1).drop(columns=["quarter"]), reports(2), "필수 열"),
    (reports(1), reports(2, quarter="2026Q1"), "같은 분기"),
    (reports(1, quarter="2026Q2"), reports(2, quarter="2026Q1"), "늦습니다"),
    (reports(1), pd.concat([reports(2, n=3000, quarter="2026Q2"), reports(2, n=1000, quarter="2026Q3")]), "여러 개"),
    (reports(1), pd.concat([reports(2, quarter="2026Q2"), reports(2, n=10, quarter="2026Q2")]), "중복"),
    (reports(1), reports(2).iloc[:0], "신고가 없습니다"),
])
def test_bad_input_fails_before_comparing(tmp_path, ref, cur, text):
    (tmp_path / "report.html").write_text("이전 실행")
    s = dr.compare(ref, cur, tmp_path)
    assert s["status"] == "fail" and names(s, "fail") == {"input"} and s["drift_scores"] == {}
    assert any(text in c["message"] for c in s["checks"])
    assert json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))["status"] == "fail"
    assert not (tmp_path / "report.html").exists()


def test_raw_columns_in_only_one_quarter_warn(tmp_path):
    s = dr.compare(reports(1), reports(2).drop(columns=["age", "sex", "country", "is_serious", "is_death"]), tmp_path)
    assert s["status"] == "warn" and names(s, "warn") == {"age", "sex", "country", "is_serious", "is_death"}


def test_cli_exit_codes(tmp_path, monkeypatch, capsys):
    for name, df in {"ref": reports(1), "ok": reports(2, drugs=5.0), "bad": reports(3, n=1000)}.items():
        df.to_parquet(tmp_path / f"{name}.parquet")

    def run(cur):
        monkeypatch.setattr(sys, "argv", ["x", "--reference", str(tmp_path / "ref.parquet"),
                                          "--current", str(tmp_path / f"{cur}.parquet"), "--out-dir", str(tmp_path / "out")])
        return dr.main()

    assert run("ok") == 0 and "[warn]" in capsys.readouterr().out
    assert run("bad") == 1 and "[fail]" in capsys.readouterr().out
    assert run("missing") == 1
    assert run("ref") == 1 and "같은 분기" in capsys.readouterr().out
