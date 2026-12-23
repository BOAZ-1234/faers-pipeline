"""S3 없이 `dbt build` 전체를 돌린다 (CI용).

실제 모델은 S3의 Iceberg 원본(수억 행)을 읽어서 PR마다 돌릴 수 없고, 공개 레포라 AWS 키도 둘 수 없다.
그래서 프로젝트를 임시 폴더에 복사하고, 원본을 읽는 자리(iceberg_scan)만 아래의 작은 가짜 데이터로
바꿔서 실행한다. 모델·계약·테스트 SQL은 레포에 있는 그대로다. 실제 사전 파일과 dev.duckdb는 건드리지 않는다.

    pip install -r contracts/dbt/requirements.txt
    python contracts/dbt/ci_build.py
"""
from __future__ import annotations

import csv
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import duckdb

DBT_DIR = Path(__file__).resolve().parent

# 원본 표와 같은 열 이름, 값은 전부 문자열. 집계에서 틀리기 쉬운 경우를 하나씩 넣었다.
RAW = {
    "faers_demo": [
        ("primaryid", "caseid", "caseversion", "fda_dt"),
        ("P11", "C1", "1", "20190101"),   # C1의 옛 버전 — 집계에서 빠져야 한다
        ("P12", "C1", "2", "20260301"),
        ("P21", "C2", "1", "20200101"),
        ("P31", "C3", "1", "20250601"),
        ("P41", "C4", "1", "20250701"),
    ],
    "faers_drug": [
        ("primaryid", "caseid", "drug_seq", "role_cod", "drugname", "dechal", "rechal"),
        ("P11", "C1", "1", "PS", "Klacid", "Y", "Y"),
        ("P12", "C1", "1", "PS", "Klacid", "Y", "N"),
        ("P12", "C1", "1", "PS", "Klacid", "Y", "N"),        # 완전 중복 행
        ("P12", "C1", "2", "C", "Duragesic-100", "", ""),    # 병용약 — 신호에서 빠져야 한다
        ("P21", "C2", "1", "SS", "Sinemet", "", ""),         # 복합제
        ("P31", "C3", "1", "PS", "Klacid", "N", ""),
        ("P31", "C3", "2", "SS", "Klacid", "Y", ""),         # 같은 신고에 같은 약 두 번
        ("P41", "C4", "1", "PS", "Unknown Drug", "", ""),    # 사전에 없는 약
    ],
    "faers_reac": [
        ("primaryid", "pt"),
        ("P11", "Rash"),
        ("P12", "Headache"),
        ("P12", "Nausea"),
        ("P21", "Headache"),
        ("P31", "Headache"),
        ("P41", "Nausea"),
    ],
    "faers_outc": [
        ("primaryid", "outc_cod"),
        ("P11", "DE"),
        ("P12", "HO"),
        ("P31", "DE"),
    ],
}

# 빌드가 통과해도 표가 비어 있으면 테스트도 전부 통과하므로, 손으로 센 값과 대조한다.
# (성분, 부작용) -> a. 옛 버전의 Rash와 병용약 fentanyl은 없어야 한다.
EXPECTED_A = {
    ("clarithromycin", "Headache"): 2,
    ("clarithromycin", "Nausea"): 1,
    ("carbidopa", "Headache"): 1,
    ("levodopa", "Headache"): 1,
}

PROFILE = """faers_contract:
  target: ci
  outputs:
    ci:
      type: duckdb
      path: ci.duckdb
      threads: 4
"""


def write_csv(path: Path, rows) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows(rows)


def prepare(root: Path) -> Path:
    """임시 폴더에 레포와 같은 상대 경로로 프로젝트·사전·가짜 원본을 만든다."""
    project = root / "contracts" / "dbt"
    shutil.copytree(DBT_DIR, project, ignore=shutil.ignore_patterns(
        "target", "logs", "dbt_packages", "*.duckdb", "*.duckdb.wal", ".user.yml"))

    raw = root / "raw"
    raw.mkdir()
    for name, rows in RAW.items():
        write_csv(raw / f"{name}.csv", rows)

    # 사전 파일은 깃에 없으므로 seed 샘플을 그 자리에 놓는다(열 구성이 같다).
    dicts = root / "silver" / "drug_dict"
    dicts.mkdir(parents=True)
    seeds = project / "seeds"
    shutil.copy(seeds / "resolution_sample.csv", dicts / "resolution_merged.csv")
    shutil.copy(seeds / "candidate_sample.csv", dicts / "candidate_merged.csv")
    with (seeds / "resolution_sample.csv").open(encoding="utf-8") as f:
        names = [(r["raw_drug_name"], r["entity_id"]) for r in csv.DictReader(f)]
    write_csv(dicts / "raw_name_entity_map.csv", [("raw_drug_name", "entity_id"), *names])

    def to_fixture(m: re.Match) -> str:
        table = m.group(1)
        if table not in RAW:
            sys.exit(f"원본 표 {table}의 가짜 데이터가 없습니다. {Path(__file__).name}의 RAW에 추가하세요.")
        return f"read_csv('{(raw / table).as_posix()}.csv', all_varchar=true, header=true)"

    for sql in project.glob("models/**/*.sql"):
        text = re.sub(r"iceberg_scan\('s3://[^']*/(\w+)/?'\)", to_fixture, sql.read_text(encoding="utf-8"))
        if "s3://" in text:
            sys.exit(f"{sql.relative_to(project)}: S3를 읽는 부분이 남아 있습니다.")
        sql.write_text(text, encoding="utf-8")

    # S3 자격증명을 만드는 on-run-start는 CI에서 필요 없고 키가 없어 실패한다.
    conf = project / "dbt_project.yml"
    text, n = re.subn(r"(?m)^on-run-start:\n(?:[ \t]+-.*\n)+", "", conf.read_text(encoding="utf-8"))
    if n != 1:
        sys.exit("dbt_project.yml의 on-run-start 모양이 바뀌었습니다. ci_build.py도 맞춰 주세요.")
    conf.write_text(text, encoding="utf-8")
    (project / "profiles.yml").write_text(PROFILE, encoding="utf-8")
    return project


def check_counts(db: Path) -> None:
    con = duckdb.connect(str(db), read_only=True)
    got = {(i, p): a for i, p, a in con.execute("select ingredient, pt, a from fct_signal_scores").fetchall()}
    con.close()
    if got != EXPECTED_A:
        sys.exit(f"신호 건수가 손으로 센 값과 다릅니다.\n  기대: {EXPECTED_A}\n  결과: {got}")
    print(f"신호 건수 {len(got)}쌍이 손으로 센 값과 일치합니다.")


def main() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        project = prepare(Path(tmp))
        env = {**os.environ, "PYTHONUTF8": "1", "DBT_SEND_ANONYMOUS_USAGE_STATS": "false"}
        code = subprocess.run([shutil.which("dbt") or "dbt", "build", "--profiles-dir", "."],
                              cwd=project, env=env, check=False).returncode
        if code:
            sys.exit(code)
        check_counts(project / "ci.duckdb")


if __name__ == "__main__":
    main()
