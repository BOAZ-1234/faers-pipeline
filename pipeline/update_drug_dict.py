"""새 분기에 처음 나온 약 이름만 성분 사전에 추가한다 (C단계 증분).

이미 처리한 이름의 결과는 건드리지 않는다. 새 이름만 기존 규칙을 순서대로 태운다.
  1단계 사전·prod_ai → 2단계 유사도 → 브랜드+용량 재조회 → 성분 없음(OOS)
끝까지 못 찾은 이름은 성분을 비워 두고 new_unmatched.csv 로 남긴다. LLM 판정(3단계)은 GPU 와 사람 검토가
필요해서 자동으로 돌리지 않는다.

입력·출력은 silver/drug_dict/ 의 raw_name_entity_map·resolution_merged·candidate_merged.csv (dbt 가 읽는 자리).
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

from _common import ROOT, GateFailed, out_dir, run

DICT_DIR = ROOT / "silver" / "drug_dict"
sys.path.insert(0, str(DICT_DIR))
RAW_MAP_FIELDS = ["raw_drug_name", "entity_id"]


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        raise GateFailed(f"파일이 없습니다: {path}")
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def append_csv(path: Path, fields: list[str], rows: list[dict]) -> None:
    """기존 파일 뒤에 붙인다. 도중에 죽어도 원본이 남도록 복사본에 쓰고 바꾼다."""
    if not rows:
        return
    tmp = path.with_suffix(".tmp")
    data = path.read_bytes()
    header = next(csv.reader([data.split(b"\n", 1)[0].decode("utf-8-sig").strip()]))
    if header != fields:
        raise GateFailed(f"{path.name} 의 열이 예상과 다릅니다: {header}")
    with open(tmp, "wb") as f:
        f.write(data if data.endswith(b"\n") else data + b"\n")
    with open(tmp, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writerows({k: r.get(k, "") for k in fields} for r in rows)
    tmp.replace(path)


def resolve_new(names: list[tuple[str, int, str | None]], work: Path) -> tuple[list[dict], list[dict], list[tuple]]:
    """처음 나온 (이름, 신고 수, prod_ai) → (resolution 행, candidate 행, 못 찾은 이름)."""
    import build_resolution as br
    import coverage
    import renormalize
    import similarity
    import triage
    from match import load_dictionary, load_dictionary_index, lookup_full

    work.mkdir(parents=True, exist_ok=True)
    dict_map = DICT_DIR / "drug_ingredient_map.csv"
    renormalize.check_map(dict_map)
    _, _, combos = load_dictionary()
    index = load_dictionary_index()
    matched, miss = [], []
    for name, n, prod_ai in names:
        hit = lookup_full(name, index, combos, prod_ai=prod_ai)
        if hit:
            matched.append((name, n, hit))
        else:
            miss.append((name, n))
    coverage.write_matched_csv(work / "matched.csv", matched)
    coverage.write_miss_csv(work / "miss.csv", miss)

    # 임계값은 similarity.py 의 기본값(정밀도 우선)을 그대로 쓴다.
    a = similarity.build_parser().parse_args(["match", str(work / "miss.csv")])
    similarity.run_match(a.miss, work / "similar.csv", dict_map, a.scorer, a.threshold, a.limit, a.margin,
                         a.short_threshold, a.short_maxlen, a.keep_ambiguous)
    similar = br.from_similarity(work / "similar.csv")
    done = {r["raw_drug_name"] for r in similar}

    keys = renormalize.load_key_index(dict_map)
    brand, oos, left = [], [], []
    for name, n in miss:
        if name in done:
            continue
        if triage.is_out_of_scope(name):
            oos.append({"name": name, "n_reports": n})
            continue
        r = renormalize.resolve(name, keys)
        if r.status == "RESOLVED":
            brand.append({"name": name, "n_reports": n, "matched_key": r.matched_key, "rule": r.rule,
                          "ingredient_set": r.ingredient_set})
        else:
            left.append((name, n))
    for fname, rows, fields in (("brand.csv", brand, ["name", "n_reports", "matched_key", "rule", "ingredient_set"]),
                                ("oos.csv", oos, ["name", "n_reports"])):
        with open(work / fname, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            w.writerows(rows)
    resolution, candidate = br.build({
        "stage1": br.from_stage1_matched(work / "matched.csv"), "stage2": similar,
        "brand_dose": br.from_brand_dose(work / "brand.csv"), "oos": br.from_oos(work / "oos.csv")})
    return resolution, candidate, left


def update(all_names: list[tuple[str, int, str | None]], work: Path) -> dict:
    from build_raw_entity_map import entity_id_of
    from stage3_harness import CANDIDATE_FIELDS, RESOLUTION_FIELDS

    known = {r["raw_drug_name"] for r in read_csv(DICT_DIR / "raw_name_entity_map.csv")}
    resolved = {r["entity_id"] for r in read_csv(DICT_DIR / "resolution_merged.csv")}
    new = [(name, n, pai, entity_id_of(name)) for name, n, pai in all_names if name not in known]
    todo = [(name, n, pai) for name, n, pai, eid in new if eid not in resolved]
    stats = {"names": len(all_names), "new_names": len(new), "same_entity_as_before": len(new) - len(todo)}
    if len(known) and len(new) > len(known) * 0.2:
        raise GateFailed(f"새 이름이 {len(new):,}개로 너무 많습니다(기존 {len(known):,}개). 사전 파일을 확인하세요.")
    resolution, candidate, left = resolve_new(todo, work) if todo else ([], [], [])
    append_csv(DICT_DIR / "resolution_merged.csv", RESOLUTION_FIELDS, resolution)
    append_csv(DICT_DIR / "candidate_merged.csv", CANDIDATE_FIELDS, candidate)
    # 이름표는 마지막에 붙인다 — 앞에서 죽으면 다시 돌렸을 때 같은 이름을 처음부터 처리한다.
    append_csv(DICT_DIR / "raw_name_entity_map.csv", RAW_MAP_FIELDS,
               [{"raw_drug_name": name, "entity_id": eid} for name, _, _, eid in new])
    left.sort(key=lambda x: -x[1])
    work.mkdir(parents=True, exist_ok=True)
    with open(work / "new_unmatched.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["name", "n_reports"])
        w.writerows(left)
    stats |= {"added_resolution": len(resolution), "unmatched_names": len(left),
              "unmatched_reports": sum(n for _, n in left), "new_reports": sum(n for _, n, _, _ in new)}
    return stats


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--quarter", required=True)
    args = p.parse_args()
    from coverage import fetch_drugname_counts

    work = out_dir(args.quarter) / "dict"
    stats = update(fetch_drugname_counts(), work)
    (work / "stats.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(stats, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    run(main)
