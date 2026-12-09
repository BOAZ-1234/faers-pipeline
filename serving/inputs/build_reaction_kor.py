"""MedDRA 한국어판 pt.asc 조인 → 리액션 PT 영문→한글 사전(reaction_kor.csv).

사용법 (MedDRA 영문판·한국어판 ZIP 을 각각 풀어 MedAscii/pt.asc 경로 지정):
    python serving/inputs/build_reaction_kor.py EN_pt.asc KR_pt.asc [v6_table.parquet]

pt.asc 포맷: '$' 구분, field[0]=pt_code, field[1]=pt_name. 영문·한국어판은 같은
pt_code 에 각각 영문/한글 PT명을 담는다. 우리 PT(영문) → pt_code → 한글로 100% 매핑.
출력: serving/data/reaction_kor.csv (pt_canon, pt, kor).
"""
import csv, sys, os

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "data", "reaction_kor.csv")
os.makedirs(os.path.dirname(OUT), exist_ok=True)


def load_pt(path):
    """pt_code -> pt_name"""
    m = {}
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            p = line.rstrip("\n").split("$")
            if len(p) >= 2 and p[0].strip():
                m[p[0].strip()] = p[1].strip()
    return m


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(1)
    en = load_pt(sys.argv[1])          # pt_code -> 영문
    kr = load_pt(sys.argv[2])          # pt_code -> 한글
    en_name2code = {v.lower(): k for k, v in en.items()}
    print(f"영문 PT {len(en):,} · 한글 PT {len(kr):,}")

    # 우리 PT 어휘
    if len(sys.argv) >= 4:
        import pandas as pd
        pts = pd.read_parquet(sys.argv[3], columns=["pt"])["pt"].dropna().unique()
    else:
        pts = []  # 벡터 없으면 전체 영문 PT 로 사전 생성
        pts = list(en.values())

    rows, miss = [], 0
    seen = set()
    for pt in pts:
        pt = str(pt).strip()
        code = en_name2code.get(pt.lower())
        k = kr.get(code) if code else None
        if k and pt.lower() not in seen:
            rows.append([pt.lower(), pt, k]); seen.add(pt.lower())
        elif not k:
            miss += 1
    with open(OUT, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f); w.writerow(["pt_canon", "pt", "kor"]); w.writerows(rows)
    print(f"DONE: {len(rows):,} PT 한글 매핑 (미매칭 {miss:,}) → {OUT}")


if __name__ == "__main__":
    main()
