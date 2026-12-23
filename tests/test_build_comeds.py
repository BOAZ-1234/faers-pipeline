"""build_comeds.py 의 출력 단계 — has_signal 은 신호 기준(a>=3, ic025>0)을 넘을 때만 참이다."""

import pytest

duckdb = pytest.importorskip("duckdb")

from serving.build_comeds import write_output  # noqa: E402


def test_has_signal_requires_gate(tmp_path):
    con = duckdb.connect()
    scores, out = tmp_path / "s.parquet", tmp_path / "comeds.parquet"
    con.execute(f"""copy (select * from (values ('pass', 'X', 3, 0.1), ('few', 'X', 2, 5.0),
        ('negative', 'X', 1, -2.5), ('zero', 'X', 9, 0.0)) t(ingredient, pt, a, ic025))
        to '{scores.as_posix()}' (format parquet)""")
    con.execute("""create table co_sel as select 'T' as ingredient, 'X' as pt, co, 1::bigint as co_count
        from (values ('pass'), ('few'), ('negative'), ('zero'), ('absent')) t(co)""")
    con.execute("create table tcase_a as select 'T' as ingredient, 'X' as pt, 10 as a_db")
    con.execute("create table ing_total as select co, 5 as co_total_cases from co_sel")
    assert write_output(con, scores.as_posix(), out) == (1, 5)
    got = dict(con.execute(f"select co_ingredient, has_signal from read_parquet('{out.as_posix()}')").fetchall())
    assert got == {"pass": True, "few": False, "negative": False, "zero": False, "absent": False}
