"""두 분기를 비교해 데이터가 이상하게 바뀌었는지 본다 (Evidently).

입력은 extract_quarter.py가 만든 분기 파일 두 개다. 파이프라인(Airflow)은 경로만 넘기고 결과만 보면 된다.

  python monitoring/drift_report.py --reference data/2026Q1.parquet --current data/2026Q2.parquet --out-dir out/2026Q2

출력
  summary.json  status(ok / warn / fail)와 이유
  report.html   사람이 보는 분포 비교 그래프
종료 코드
  0  ok 또는 warn — 데이터가 달라졌지만 진행해도 된다. warn이면 사람이 이유를 읽어 본다
  1  fail — 적재나 정규화가 잘못됐을 가능성이 커서 다음 단계로 넘기면 안 된다
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import pandas as pd

os.environ.setdefault("DO_NOT_TRACK", "1")  # evidently의 사용 통계 전송을 끈다 (import 전에 설정)

NUMERIC = ["n_drugs", "n_reactions", "unresolved_frac", "age"]
CATEGORICAL = ["sex", "country", "is_serious", "is_death"]
LISTS = {"ingredients": "의심약 성분", "reactions": "부작용"}
REQUIRED = ["quarter", "primaryid", "n_drugs", "n_reactions", "unresolved_frac", *LISTS]

# 기준값. 2024Q1~2026Q2의 이어진 분기 9쌍으로 정했다(README의 '기준값' 참고).
DRIFT = 0.1                  # evidently 분포 거리. 0이면 같은 분포
DRIFT_BY_COLUMN = {"ingredients": 0.2}     # 성분은 평소에도 분기마다 0.13~0.17 바뀐다
COUNT_WARN, COUNT_FAIL = 0.2, 0.5          # 신고 수 변화 비율 (fail은 줄었을 때만). 평소 ±12% 이내
UNRESOLVED_WARN, UNRESOLVED_FAIL = 0.03, 0.10   # 성분을 못 찾은 약물 비율의 증가폭
NULL_WARN = 0.10             # 빈 값 비율의 증가폭
NEW_NAME_MIN = 50            # 이전 분기에 없던 이름은 이 건수부터 알린다
LEVELS = ["ok", "warn", "fail"]


def input_problems(ref: pd.DataFrame, cur: pd.DataFrame) -> list[dict]:
    """비교할 수 없는 입력인지 먼저 본다. 하나라도 있으면 분포는 보지 않고 fail로 끝낸다."""
    out = []
    for label, df in (("기준", ref), ("새", cur)):
        miss = [c for c in REQUIRED if c not in df]
        if miss:
            out.append(f"{label} 분기 파일에 필수 열이 없습니다: {', '.join(miss)}")
        elif df.empty:
            out.append(f"{label} 분기 파일에 신고가 없습니다.")
        else:
            qs = df["quarter"].astype(str).unique()
            if len(qs) != 1:
                out.append(f"{label} 분기 파일에 분기가 여러 개 섞여 있습니다: {', '.join(sorted(qs)[:5])}")
            dup = df["primaryid"].duplicated().sum()
            if dup:
                out.append(f"{label} 분기 파일에 같은 신고가 {dup:,}건 중복돼 있습니다.")
    if not out:
        r, c = str(ref["quarter"].iloc[0]), str(cur["quarter"].iloc[0])
        if r == c:
            out.append(f"같은 분기({r})를 두 번 넣었습니다.")
        elif r > c:
            out.append(f"기준 분기({r})가 새 분기({c})보다 늦습니다. --reference와 --current가 바뀌었을 수 있습니다.")
    return [{"level": "fail", "name": "input", "message": m} for m in out]


def basic_checks(ref: pd.DataFrame, cur: pd.DataFrame) -> list[dict]:
    """분포를 볼 것도 없이 적재·정규화가 잘못된 경우를 먼저 잡는다."""
    out = []

    def add(level, name, message):
        out.append({"level": level, "name": name, "message": message})

    change = len(cur) / len(ref) - 1
    if change <= -COUNT_FAIL:
        add("fail", "n_reports", f"신고 수가 {-change:.0%} 줄었습니다 ({len(ref):,} → {len(cur):,}). 일부만 적재됐을 수 있습니다.")
    elif abs(change) >= COUNT_WARN:
        add("warn", "n_reports", f"신고 수가 {change:+.0%} 바뀌었습니다 ({len(ref):,} → {len(cur):,}).")

    r, c = ref["unresolved_frac"].mean(), cur["unresolved_frac"].mean()
    if c - r >= UNRESOLVED_WARN:
        add("fail" if c - r >= UNRESOLVED_FAIL else "warn", "unresolved_frac",
            f"성분을 못 찾은 약물이 {r:.1%} → {c:.1%}로 늘었습니다. 약물 사전을 갱신해야 할 수 있습니다.")

    for col in [x for x in NUMERIC + CATEGORICAL if x in ref and x in cur]:
        r, c = ref[col].isna().mean(), cur[col].isna().mean()
        if c == 1 and r < 1:
            add("fail", col, f"{col} 값이 전부 비어 있습니다. 원본 열 이름이 바뀌었을 수 있습니다.")
        elif c == 1 and r == 1:
            add("warn", col, f"{col} 값이 두 분기 모두 비어 있어 비교하지 못했습니다.")
        elif c - r >= NULL_WARN:
            add("warn", col, f"{col} 빈 값이 {r:.0%} → {c:.0%}로 늘었습니다.")
    for col in [x for x in NUMERIC + CATEGORICAL if (x in ref) != (x in cur)]:
        add("warn", col, f"{col} 열이 {'새' if col in ref else '기준'} 분기 파일에 없어 비교하지 못했습니다. "
                         "두 분기를 같은 옵션(--with-raw)으로 뽑았는지 확인하세요.")
    for col, label in LISTS.items():
        if (cur[col].str.len() == 0).all() and not (ref[col].str.len() == 0).all():
            add("fail", col, f"{label} 목록이 전부 비어 있습니다.")
    return out


def _run(ref: pd.DataFrame, cur: pd.DataFrame, numeric: list[str], categorical: list[str]):
    from evidently import DataDefinition, Dataset, Report
    from evidently.presets import DataDriftPreset

    dd = DataDefinition(numerical_columns=numeric, categorical_columns=categorical)
    report = Report([DataDriftPreset(num_method="wasserstein", cat_method="jensenshannon",
                                     num_threshold=DRIFT, cat_threshold=DRIFT)])
    result = report.run(current_data=Dataset.from_pandas(cur, dd), reference_data=Dataset.from_pandas(ref, dd))
    scores = {m["config"]["column"]: round(float(m["value"]), 4)
              for m in result.dict()["metrics"] if m["config"]["type"].endswith("ValueDrift")}
    missing = set(numeric + categorical) - set(scores)
    if missing:  # evidently 출력 형식이 바뀌면 조용히 '이상 없음'이 되지 않게 멈춘다
        raise RuntimeError(f"evidently 결과에 없는 열: {sorted(missing)}")
    return result, scores


def distribution_scores(ref: pd.DataFrame, cur: pd.DataFrame, html: Path) -> dict[str, float]:
    """열마다 두 분기의 분포 거리. 그래프는 html로 저장한다."""
    usable = [c for c in NUMERIC + CATEGORICAL
              if c in ref and c in cur and ref[c].notna().any() and cur[c].notna().any()]
    num = [c for c in NUMERIC if c in usable]
    cat = [c for c in CATEGORICAL if c in usable]

    def tidy(df):
        df = df[usable].copy()
        df[num] = df[num].astype(float)
        for c in cat:
            df[c] = df[c].map(str, na_action="ignore")
        return df

    result, scores = _run(tidy(ref), tidy(cur), num, cat)
    result.save_html(str(html))
    for col in LISTS:  # 신고 1건에 여러 개라 펼쳐서 따로 비교한다
        a, b = (df[[col]].explode(col).dropna().astype(str) for df in (ref, cur))
        if len(a) and len(b):
            scores.update(_run(a, b, [], [col])[1])
    return scores


def movers(ref: pd.DataFrame, cur: pd.DataFrame, col: str, top: int = 10) -> dict:
    """그 이름이 들어 있는 신고의 비율이 많이 바뀐 것과 새로 나온 것."""
    r, c = (df[col].explode().dropna().value_counts() for df in (ref, cur))
    t = pd.DataFrame({"ref": r, "cur": c}).fillna(0)
    t["ref_share"], t["cur_share"] = t["ref"] / len(ref), t["cur"] / len(cur)
    t["diff"] = t["cur_share"] - t["ref_share"]
    t = t.rename_axis("name").reset_index()
    changed = t.assign(k=t["diff"].abs()).sort_values(["k", "name"], ascending=[False, True]).head(top)
    new = t[(t["ref"] == 0) & (t["cur"] >= NEW_NAME_MIN)].sort_values(["cur", "name"], ascending=[False, True])
    return {
        "changed": [{"name": x.name_, "reference": round(x.ref_share, 4), "current": round(x.cur_share, 4)}
                    for x in changed.rename(columns={"name": "name_"}).itertuples()],
        "new_count": len(new),
        "new": [{"name": x.name_, "reports": int(x.cur)}
                for x in new.head(top).rename(columns={"name": "name_"}).itertuples()],
    }


def compare(ref: pd.DataFrame, cur: pd.DataFrame, out_dir: Path) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    problems = input_problems(ref, cur)
    if problems:
        quarter = lambda df: str(df["quarter"].iloc[0]) if "quarter" in df and len(df) else None  # noqa: E731
        summary = {"status": "fail",
                   "reference": {"quarter": quarter(ref), "n_reports": len(ref)},
                   "current": {"quarter": quarter(cur), "n_reports": len(cur)},
                   "checks": problems, "drift_scores": {}, "movers": {}}
        (out_dir / "report.html").unlink(missing_ok=True)  # 이전 실행의 그래프가 이번 결과처럼 보이지 않게
        (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        return summary
    checks = basic_checks(ref, cur)
    scores = distribution_scores(ref, cur, out_dir / "report.html")
    seen = {c["name"] for c in checks}
    limits = {col: DRIFT_BY_COLUMN.get(col, DRIFT) for col in scores}
    checks += [{"level": "warn", "name": col,
                "message": f"{LISTS.get(col, col)} 분포가 평소보다 크게 바뀌었습니다 (거리 {s}, 기준 {limits[col]})."}
               for col, s in scores.items() if s >= limits[col] and col not in seen]
    summary = {
        "status": max((c["level"] for c in checks), key=LEVELS.index, default="ok"),
        "reference": {"quarter": str(ref["quarter"].iloc[0]), "n_reports": len(ref)},
        "current": {"quarter": str(cur["quarter"].iloc[0]), "n_reports": len(cur)},
        "checks": sorted(checks, key=lambda c: -LEVELS.index(c["level"])),
        "drift_scores": scores,
        "movers": {col: movers(ref, cur, col) for col in LISTS},
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--reference", required=True, type=Path, help="기준 분기 파일 (보통 직전 분기)")
    p.add_argument("--current", required=True, type=Path, help="새 분기 파일")
    p.add_argument("--out-dir", required=True, type=Path)
    args = p.parse_args()
    for path in (args.reference, args.current):
        if not path.exists():
            print(f"파일이 없습니다: {path}", file=sys.stderr)
            return 1
    s = compare(pd.read_parquet(args.reference), pd.read_parquet(args.current), args.out_dir)
    print(f"[{s['status']}] {s['reference']['quarter']} → {s['current']['quarter']} "
          f"(신고 {s['reference']['n_reports']:,} → {s['current']['n_reports']:,})")
    for c in s["checks"]:
        print(f"  {c['level']:4} {c['message']}")
    print(f"  결과: {args.out_dir / 'summary.json'}" + (f", {args.out_dir / 'report.html'}" if s["drift_scores"] else ""))
    return 1 if s["status"] == "fail" else 0


if __name__ == "__main__":
    raise SystemExit(main())
