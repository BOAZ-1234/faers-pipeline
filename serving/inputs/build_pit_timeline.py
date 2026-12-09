"""시점재현(PIT) 타임라인 집계 → serving/data/pit_timeline.json (작게).

panel_all(분기별 스냅샷) + gold_cases 로 분기별 4개 시계열:
  - landscape: 게이트(a>=3 & ic025>0) 통과 쌍 수 (신호 지형 크기)
  - detected : detectable gold 가 게이트 최초통과한 누적 (우리 탐지)
  - action   : 그 gold 들의 FDA 조치 누적
  - preempt  : FDA 조치 前에 게이트통과(선제포착) 누적
JSON 은 27분기 × 숫자라 수 KB. 앱은 이걸 읽어 /timeline 로 서빙.

사용: python serving/inputs/build_pit_timeline.py PANEL.parquet GOLD.csv
  (기본: _probe/new/v5_pit_out/{panel_all.parquet,gold_cases.csv})
"""
import json, os, sys
import duckdb

HERE = os.path.dirname(os.path.abspath(__file__))
PA = sys.argv[1] if len(sys.argv) > 1 else r"_probe/new/v5_pit_out/panel_all.parquet"
GC = sys.argv[2] if len(sys.argv) > 2 else r"_probe/new/v5_pit_out/gold_cases.csv"
OUT = os.path.join(HERE, "..", "data", "pit_timeline.json")
os.makedirs(os.path.dirname(OUT), exist_ok=True)


def ymd(q):
    return f"{2000 + (q - 8000) // 4}Q{(q - 8000) % 4 + 1}"


con = duckdb.connect(":memory:")
con.execute(
    "CREATE TABLE pa AS SELECT lower(trim(ingredient))||'||'||lower(trim(pt)) kk, "
    "Q, a, ic025 FROM read_parquet(?)", [PA])
con.execute("CREATE TABLE gc AS SELECT lower(trim(key)) kk, action_q FROM read_csv_auto(?, header=true)", [GC])

qs = [q for q, in con.execute("SELECT DISTINCT Q FROM pa ORDER BY Q").fetchall()]
land = dict(con.execute("SELECT Q, count(*) FROM pa WHERE a>=3 AND ic025>0 GROUP BY Q").fetchall())
# detectable gold: 게이트 최초통과 분기 + action_q
fd = con.execute(
    "SELECT min(p.Q) fdq, g.action_q FROM gc g JOIN pa p "
    "ON p.kk=g.kk AND p.a>=3 AND p.ic025>0 "
    "WHERE g.action_q IS NOT NULL GROUP BY g.kk, g.action_q"
).fetchall()
total_gold = con.execute("SELECT count(*) FROM gc WHERE action_q IS NOT NULL").fetchone()[0]

series = {"quarters": [], "landscape": [], "detected": [], "action": [], "preempt": []}
for q in qs:
    series["quarters"].append({"q": q, "label": ymd(q)})
    series["landscape"].append(int(land.get(q, 0)))
    series["detected"].append(sum(1 for f, a in fd if f <= q))
    series["action"].append(sum(1 for f, a in fd if a <= q))
    series["preempt"].append(sum(1 for f, a in fd if f <= q and f < a))

series["meta"] = {
    "detectable": len(fd),
    "total_gold": total_gold,
    "preempt_total": sum(1 for f, a in fd if f < a),
    "note": "게이트=a>=3 & ic025>0(MHRA). detectable=게이트를 한 번이라도 통과한 gold. "
            "detected/action/preempt 는 detectable 기준 누적.",
}
json.dump(series, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print(f"DONE: {len(qs)}분기 → {OUT}")
print(f"  detectable {len(fd)}/{total_gold} · 선제포착 {series['meta']['preempt_total']} · "
      f"최종 신호지형 {series['landscape'][-1]:,}")
