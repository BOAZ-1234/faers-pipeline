"""분기 파이프라인(pipeline/, dags/faers_lib/quarters.py, scoring/rescore_v6.py)의 판단 로직."""
import csv
import json
import math
import sys
import zipfile
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pytest

ROOT = Path(__file__).resolve().parents[1]
for p in ("pipeline", "dags", "silver/drug_dict", "."):
    sys.path.insert(0, str(ROOT / p))

import check_bronze  # noqa: E402
import check_scores  # noqa: E402
import fetch_quarter  # noqa: E402
import release  # noqa: E402
import update_drug_dict  # noqa: E402
import update_panel  # noqa: E402
from _common import GateFailed  # noqa: E402
from faers_lib import quarters  # noqa: E402

from scoring import rescore_v6  # noqa: E402
from serving import sync_data  # noqa: E402


# ── 분기 계산 ──────────────────────────────────────────────────────────────
@pytest.mark.parametrize("day, want", [
    (date(2026, 10, 20), "2026Q3"), (date(2027, 1, 20), "2026Q4"), (date(2026, 12, 31), "2026Q3")])
def test_last_finished_quarter(day, want):
    assert quarters.last_finished(day) == want


def test_shift_crosses_year():
    assert quarters.shift("2026Q4", 1) == "2027Q1"
    assert quarters.shift("2026Q1", -1) == "2025Q4"


@pytest.mark.parametrize("bad", ["2026q3", "26Q3", "2026Q5", "2026Q3; rm -rf /"])
def test_bad_quarter_is_rejected(bad):
    with pytest.raises(ValueError):
        quarters.zip_name(bad)


# ── zip 확인 ───────────────────────────────────────────────────────────────
def make_zip(path, tag="26Q3", types=("DEMO", "DRUG", "REAC", "OUTC")):
    with zipfile.ZipFile(path, "w") as z:
        for t in types:
            z.writestr(f"ASCII/{t}{tag}.txt", "primaryid$caseid\n1$1\n" * 50)
        z.writestr("Deleted/DELETE26Q3.txt", "1\n")
    return path


def test_zip_check(tmp_path):
    fetch_quarter.check_zip(make_zip(tmp_path / "ok.zip"), "2026Q3")
    with pytest.raises(GateFailed, match="OUTC"):
        fetch_quarter.check_zip(make_zip(tmp_path / "a.zip", types=("DEMO", "DRUG", "REAC")), "2026Q3")
    with pytest.raises(GateFailed, match="DEMO"):  # 다른 분기 내용이 들어 있음
        fetch_quarter.check_zip(make_zip(tmp_path / "b.zip", tag="26Q2"), "2026Q3")
    cut = tmp_path / "cut.zip"
    cut.write_bytes((tmp_path / "ok.zip").read_bytes()[:-100])
    with pytest.raises(GateFailed, match="덜 받았"):
        fetch_quarter.check_zip(cut, "2026Q3")


def test_download_resumes_and_rejects_short_file(tmp_path, monkeypatch):
    offsets = []

    def curl(cmd, check):
        have = int(cmd[cmd.index("-C") + 1])
        offsets.append(have)
        with open(cmd[cmd.index("-o") + 1], "ab") as f:
            f.write(b"x" * 40)

    monkeypatch.setattr(fetch_quarter.subprocess, "run", curl)
    with pytest.raises(GateFailed, match="80/100"):
        fetch_quarter.download("u", 100, tmp_path / "b.zip", tries=2)
    assert offsets == [0, 40] and not (tmp_path / "b.zip").exists()
    fetch_quarter.download("u", 80, tmp_path / "b.zip")
    assert (tmp_path / "b.zip").stat().st_size == 80


# ── 적재 확인 ──────────────────────────────────────────────────────────────
ROWS = {"DEMO": 421_404, "DRUG": 1_582_986, "REAC": 1_362_203, "OUTC": 287_715}


def manifest(*qs, status="complete"):
    return {(quarters.zip_name(q), t): (status, n, 0) for q in qs for t, n in ROWS.items()}


def test_before_blocks_hand_loaded_and_skipped_quarters():
    check_bronze.check_before({}, "2026Q3")
    check_bronze.check_before(manifest("2026Q3"), "2026Q3")  # 재시도는 로더가 알아서 건너뛴다
    with pytest.raises(GateFailed, match="손으로"):
        check_bronze.check_before({}, "2026Q2")
    with pytest.raises(GateFailed, match="2026Q3 가 아직"):
        check_bronze.check_before({}, "2026Q4")
    with pytest.raises(GateFailed, match="2026Q3 가 아직"):
        check_bronze.check_before(manifest("2026Q3", status="in_progress"), "2026Q4")


def test_after_catches_duplicates_and_partial_load():
    m = manifest("2026Q3")
    check_bronze.check_after(m, "2026Q3", {**ROWS, "DEMO": 421_000})
    with pytest.raises(GateFailed, match="DRUG"):  # 두 번 들어감
        check_bronze.check_after(m, "2026Q3", {**ROWS, "DRUG": ROWS["DRUG"] * 2})
    with pytest.raises(GateFailed, match="in_progress"):
        check_bronze.check_after(manifest("2026Q3", status="in_progress"), "2026Q3", ROWS)
    with pytest.raises(GateFailed, match="기록 없음"):
        check_bronze.check_after({}, "2026Q3", ROWS)


# ── v6 재채점 ──────────────────────────────────────────────────────────────
@pytest.fixture
def scored(tmp_path):
    """A×X 는 신호 기준 통과(4건 중 최근 1건), B×Y 는 미통과."""
    con = duckdb.connect()
    con.execute("""
        create table int_signal_case as select * from (values
            ('1', timestamp '2026-06-30'), ('2', timestamp '2024-12-31'), ('3', timestamp '2024-08-01'),
            ('4', timestamp '2010-01-01'), ('5', timestamp '2026-01-01')) t(caseid, fda_date);
        create table int_signal_case_drug as select * from (values
            ('1','A'), ('2','A'), ('3','A'), ('4','A'), ('5','B')) t(caseid, ingredient);
        create table int_signal_case_reac as select * from (values
            ('1','X'), ('2','X'), ('3','X'), ('4','X'), ('5','Y')) t(caseid, pt);
        create table fct_signal_ranking_input as select * from (values
            ('A','X',4,4,4,5, 3.5, 3.2, 9.0, 8.0, 4, 0, 0.25, 0.5, 0.75, 2),
            ('B','Y',1,1,1,5, 1.0,-2.0, 1.0, 1.0, 1, 0, 1.0,  1.0, 1.0,  1))
            t(ingredient, pt, a, a_plus_b, a_plus_c, n, ic, ic025, ror, prr, solo_case_count, combo_case_count,
              death_frac, dechal_frac, recency, dechal_known_n)""")
    out = tmp_path / "s.parquet"
    model = json.loads(rescore_v6.MODEL.read_text(encoding="utf-8"))
    assert rescore_v6.build(con, "main", out, model) == 2
    rows = con.execute(f"select * from read_parquet('{out.as_posix()}') order by ingredient").fetchdf()
    return rows.to_dict("records"), model


def test_rescore_uses_training_definitions(scored):
    (a, b), m = scored
    assert a["recency"] == 0.25          # 2025-01-01 이후만. dbt 값(0.75)을 쓰면 안 된다
    assert a["strong_miss"] == 1.0       # ic025>=3 이고 dechal 기록 3건 미만
    assert (b["death_frac"], b["dechal_frac"], b["recency"]) == (0, 0, 0)  # 기준 미통과는 0
    c = m["coef"]
    z = (m["intercept"] + c["ic025"] * 3.2 + c["death_frac"] * 0.25 + c["dechal_frac"] * 0.5
         + c["recency"] * 0.25 + c["strong_miss"] + c["log_a"] * math.log(5))
    assert a["score_v6"] == pytest.approx(1 / (1 + math.exp(-z)), abs=1e-12)
    assert a["score_c2"] == a["score_v6"] and a["rank_c2"] == a["rank_v6"] == 1 and b["rank_v6"] == 2


# ── 패널·순위표 확인 ───────────────────────────────────────────────────────
def scores_table(con, name, n=200, cases=1000, shift=0):
    con.execute(f"""create table {name} as select 'ing' || ((i + {shift}))::varchar as ingredient, 'pt' as pt,
        5 as a, {cases} as n, case when i <= {n // 2} then 1.0 else -1.0 end as ic025,
        1.0 / i as score_v6, i as rank_v6 from range(1, {n + 1}) t(i)""")


@pytest.fixture
def gate_db():
    con = duckdb.connect()
    scores_table(con, "old_s")
    scores_table(con, "new_s", n=204, cases=1020)
    con.execute("create table cl as select ingredient, pt from new_s where ic025 > 0")
    con.execute("create table panel as select *, 8107 as Q from cl")
    return con


def run_check(con, new="new_s", cl="cl", panel="panel"):
    return check_scores.check(con, new, "old_s", cl, "cl", panel, "2026Q3")


def test_scores_gate(gate_db):
    assert run_check(gate_db)["gate_pairs"] == 102
    scores_table(gate_db, "shrunk", n=150)
    with pytest.raises(GateFailed, match="행 수"):
        run_check(gate_db, new="shrunk")
    scores_table(gate_db, "other", n=204, cases=1020, shift=5000)
    with pytest.raises(GateFailed, match="이전과 같음"):
        run_check(gate_db, new="other")
    with pytest.raises(GateFailed, match="신고 목록"):
        run_check(gate_db, cl="(select * from cl limit 5)")
    gate_db.execute("insert into new_s select * from new_s limit 1")
    with pytest.raises(GateFailed, match="중복"):
        run_check(gate_db)


def test_panel_replaces_only_this_year(tmp_path):
    con = duckdb.connect()
    old, scores, out = (tmp_path / f for f in ("old.parquet", "s.parquet", "out.parquet"))
    con.execute(f"""copy (select * from (values ('A','X',8103,3.0,0.5,0.0,0.0,0.0,0.0,0.1), ('A','X',8107,4.0,0.6,0.0,0.0,0.0,0.0,0.1),
        ('GONE','X',8107,3.0,0.1,0.0,0.0,0.0,0.0,0.1))
        t({update_panel.COLUMNS})) to '{old.as_posix()}' (format parquet)""")
    con.execute(f"""copy (select * from (values ('A','X',9,0.9,0.1,0.2,0.3), ('LOW','X',2,0.9,0.1,0.2,0.3))
        t(ingredient, pt, a, ic025, death_frac, dechal_frac, recency)) to '{scores.as_posix()}' (format parquet)""")
    con.execute("create table f as select 'A' as ingredient, 'X' as pt, 0.4 as serious_frac, 0.0 as rechal_frac")
    assert update_panel.update(con, old, scores, "f", "2026Q3", out) == 1
    got = con.execute(f"select ingredient, Q, a from read_parquet('{out.as_posix()}') order by Q").fetchall()
    assert got == [("A", 8103, 3.0), ("A", 8107, 9.0)]
    assert update_panel.update(con, old, scores, "f", "2027Q1", out) == 1  # 해가 바뀌면 칸이 하나 늘어난다
    assert con.execute(f"select list(distinct Q order by Q) from read_parquet('{out.as_posix()}')").fetchone()[0] == [
        8103, 8107, 8111]
    with pytest.raises(GateFailed, match="더 뒤"):
        update_panel.update(con, old, scores, "f", "2025Q4", out)


# ── 사전 증분 ──────────────────────────────────────────────────────────────
def test_dictionary_only_adds_new_names(tmp_path, monkeypatch):
    import build_map
    import match
    import renormalize
    from build_raw_entity_map import entity_id_of
    from stage3_harness import CANDIDATE_FIELDS, RESOLUTION_FIELDS

    d = tmp_path
    for mod in (match, renormalize):
        monkeypatch.setattr(mod, "HERE", d)
    monkeypatch.setattr(update_drug_dict, "DICT_DIR", d)

    def write(name, fields, rows):
        with open(d / name, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            w.writerows(rows)

    write("drug_ingredient_map.csv", build_map.FIELDNAMES, [
        {"medicinalproduct": p, "ingredient_norm": i.upper(), "ingredient_set": i, "unii": u, "source": "rxnorm",
         "dictionary_version": build_map.DICTIONARY_VERSION}
        for p, i, u in (("KLACID", "clarithromycin", "H1250JIK0A"), ("ZOLMARVENTIX", "zolmarvein", "AAAAAAAAAA"))])
    # OLDNAME 은 예전에 "미해결"로 끝난 이름, KLACID 는 이미 확정된 이름
    old = [{"entity_id": entity_id_of(n), "raw_drug_name": n, "resolution_status": s, "resolved_ingredient_set": i}
           for n, s, i in (("KLACID", "확정", "keep-me"), ("OLDNAME", "미해결", ""))]
    write("resolution_merged.csv", RESOLUTION_FIELDS, old)
    write("candidate_merged.csv", CANDIDATE_FIELDS, [])
    # 이미 아는 이름이 20%를 넘게 늘면 멈추므로 기존 이름을 넉넉히 둔다
    known = [{"raw_drug_name": n, "entity_id": entity_id_of(n)} for n in ["KLACID", "OLDNAME", *(f"K{i}" for i in range(40))]]
    write("raw_name_entity_map.csv", ["raw_drug_name", "entity_id"], known)
    before = (d / "resolution_merged.csv").read_bytes()

    names = [("KLACID", 9, None), ("OLDNAME", 9, "CLARITHROMYCIN"), ("KLACID 250 MG", 3, None),
             ("ZOLMARVENTIXX", 2, None), ("BRANDNEWTHING", 7, "CLARITHROMYCIN"), ("QQQWWWEEE", 5, None)]
    stats = update_drug_dict.update(names, d / "work")
    after = (d / "resolution_merged.csv").read_bytes()
    assert after.startswith(before)  # 이미 처리한 이름은 한 글자도 바뀌지 않는다
    rows = {r["raw_drug_name"]: r for r in update_drug_dict.read_csv(d / "resolution_merged.csv")}
    assert rows["KLACID"]["resolved_ingredient_set"] == "keep-me" and rows["OLDNAME"]["resolution_status"] == "미해결"
    assert rows["BRANDNEWTHING"]["resolved_ingredient_set"] == "clarithromycin"  # prod_ai
    assert rows["ZOLMARVENTIXX"]["resolved_method"] == "유사도"
    assert "QQQWWWEEE" not in rows
    assert [r["name"] for r in update_drug_dict.read_csv(d / "work" / "new_unmatched.csv")] == ["QQQWWWEEE"]
    names_now = {r["raw_drug_name"] for r in update_drug_dict.read_csv(d / "raw_name_entity_map.csv")}
    assert {"KLACID 250 MG", "QQQWWWEEE"} <= names_now
    assert stats["new_names"] == 4 and stats["unmatched_reports"] == 5
    size = (d / "raw_name_entity_map.csv").stat().st_size
    assert update_drug_dict.update(names, d / "work")["new_names"] == 0  # 다시 돌려도 늘지 않는다
    assert (d / "raw_name_entity_map.csv").stat().st_size == size


# ── 발행·동기화 ────────────────────────────────────────────────────────────
class FakeS3:
    """aws s3 cp 만 흉내 낸다."""

    def __init__(self):
        self.objects, self.log, self.fail_on, self.error = {}, [], None, "(404) Key does not exist"

    def run(self, cmd, **kw):
        if cmd[0] != "aws":
            return SimpleNamespace(returncode=0, stdout="abc123\n", stderr="")
        src, dst = cmd[3], cmd[4]
        self.log.append((src, dst))
        if self.fail_on and self.fail_on in dst:
            return SimpleNamespace(returncode=1, stdout="", stderr="boom")
        if src.startswith("s3://"):
            if src not in self.objects:
                return SimpleNamespace(returncode=1, stdout="", stderr=self.error)
            if dst == "-":
                return SimpleNamespace(returncode=0, stdout=self.objects[src].decode(), stderr="")
            Path(dst).write_bytes(self.objects[src])
        else:
            self.objects[dst] = Path(src).read_bytes()
        return SimpleNamespace(returncode=0, stdout="", stderr="")


@pytest.fixture
def s3(tmp_path, monkeypatch):
    fake = FakeS3()
    monkeypatch.setattr(release.subprocess, "run", fake.run)
    made, dic = tmp_path / "made", tmp_path / "dict"
    made.mkdir()
    dic.mkdir()
    for f in ("fct_signal_scores.parquet", "case_list.parquet", "comeds.parquet", "panel_all.parquet"):
        (made / f).write_bytes(b"new " + f.encode())
    for f in release.DICT_FILES:
        (dic / f).write_bytes(b"new " + f.encode())
    monkeypatch.setattr(release, "out_dir", lambda q: made)
    monkeypatch.setattr(release, "DICT_DIR", dic)
    monkeypatch.setattr(release, "ZIP_DIR", tmp_path / "zips")
    return fake


def test_publish_switches_last_and_rolls_back(s3):
    release.publish("2026Q3", "20261222")
    assert s3.log[-1][1] == release.CURRENT
    cur = release.load_current()
    assert cur["run_id"] == "v6_20261222" and cur["previous"]["run_id"] == "v6_20261205"
    assert all("dt=20261222" in k for k in cur["files"].values())
    release.publish("2026Q3", "20261222")  # 재시도: 되돌릴 대상은 여전히 12/05 묶음
    assert release.load_current()["previous"]["run_id"] == "v6_20261205"
    release.rollback()
    assert release.load_current()["files"] == release.FIRST["files"]
    assert release.load_current()["rolled_back"] == "2026Q3"
    with pytest.raises(GateFailed):
        release.rollback()


def test_failed_upload_keeps_current(s3):
    s3.fail_on = "comeds.parquet"
    with pytest.raises(GateFailed, match="comeds"):
        release.publish("2026Q3", "20261222")
    assert release.CURRENT not in s3.objects


def test_unreadable_current_is_not_treated_as_missing(s3):
    s3.error = "(403) Forbidden"
    with pytest.raises(GateFailed, match="403"):
        release.load_current()


def test_older_quarter_is_not_published(s3):
    release.publish("2026Q4", "20270201")
    with pytest.raises(GateFailed, match="앞선"):
        release.publish("2026Q3", "20270202")


def test_sync_follows_current(tmp_path, monkeypatch):
    fake = FakeS3()
    base = f"s3://{sync_data.BUCKET}/{sync_data.PREFIX}/"
    fake.objects = {base + k: b"old" for k in sync_data.FILES.values()}
    fake.objects |= {f"s3://{sync_data.BUCKET}/{k}": b"gold" for k in sync_data.FULL_KEY_FILES.values()}
    monkeypatch.setattr(sync_data.subprocess, "run", fake.run)
    monkeypatch.setattr(sync_data, "DATA_DIR", tmp_path)
    monkeypatch.setattr(sys, "argv", ["sync_data.py"])
    assert sync_data.main() == 0 and not (tmp_path / "current.json").exists()
    n = len(fake.log)
    assert sync_data.main() == 0 and len(fake.log) == n + 1  # current.json 확인만 하고 다시 받지 않는다

    fake.objects[base + "new/s.parquet"] = b"new"
    fake.objects[base + "current.json"] = json.dumps(
        {"run_id": "v6_x", "files": {"fct_signal_scores.parquet": "new/s.parquet"}}).encode()
    n = len(fake.log)
    assert sync_data.main() == 0 and len(fake.log) == n + 2  # 바뀐 파일 하나만
    assert (tmp_path / "fct_signal_scores.parquet").read_bytes() == b"new"
    assert json.loads((tmp_path / "current.json").read_text(encoding="utf-8"))["run_id"] == "v6_x"
