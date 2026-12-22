"""새로 내려받은 데이터로 서빙 앱을 실제로 띄워 주요 응답을 확인한다."""
from __future__ import annotations

import json
import sys

from _common import ROOT, GateFailed, run

sys.path.insert(0, str(ROOT))


def main() -> int:
    from fastapi.testclient import TestClient

    from serving.app import app

    current = json.loads((ROOT / "serving" / "data" / "current.json").read_text(encoding="utf-8"))
    with TestClient(app) as c:
        def get(path, **params):
            r = c.get(path, params=params)
            if r.status_code != 200:
                raise GateFailed(f"{path} → {r.status_code} {r.text[:200]}")
            return r.json()

        stats = get("/stats")
        top = get("/top", order="score_c2", min_a=3, limit=5)
        if not top:
            raise GateFailed("/top 이 비어 있습니다.")
        pair = {"ingredient": top[0]["ingredient"], "pt": top[0]["pt"]}
        if get("/pair", **pair)["a"] != top[0]["a"]:
            raise GateFailed("/pair 와 /top 의 a 가 다릅니다.")
        get("/cases", **pair, limit=3)
    print(f"{current['run_id']} 응답 정상: {stats['rows']:,}행, 1위 {pair['ingredient']} × {pair['pt']}")
    return 0


if __name__ == "__main__":
    run(main)
