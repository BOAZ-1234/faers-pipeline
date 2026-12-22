"""새 분기 zip 을 받아 확인한다.

받다가 끊겨도 겉으로는 정상 파일처럼 보이므로(실제로 겪음) 서버가 알려준 크기와 비교하고, 모자라면 이어받는다.
  python pipeline/fetch_quarter.py --quarter 2026Q3   → bronze/data/quarterly/2026Q3/faers_ascii_2026Q3.zip
분기마다 폴더를 나눈다: 로더는 폴더 안의 zip 을 전부 적재하므로 한 폴더에 한 분기만 있어야 한다.
"""
from __future__ import annotations

import argparse
import subprocess
import zipfile
from pathlib import Path

from _common import ZIP_DIR, GateFailed, run
from faers_lib.quarters import find_release, zip_name

TYPES = ("DEMO", "DRUG", "REAC", "OUTC")


def check_zip(path: Path, quarter: str) -> None:
    """압축이 온전한지, 로더가 읽을 네 파일이 하나씩 있고 정말 그 분기인지."""
    try:
        with zipfile.ZipFile(path) as z:
            bad = z.testzip()
            names = [n.upper() for n in z.namelist() if n.upper().endswith(".TXT")]
    except zipfile.BadZipFile as exc:
        raise GateFailed(f"{path.name}: zip 이 아니거나 덜 받았습니다 ({exc})") from exc
    if bad:
        raise GateFailed(f"{path.name}: 깨진 파일 {bad}")
    tag = quarter[2:]  # 2026Q3 → 26Q3
    for t in TYPES:
        hit = [n for n in names if t in n]  # 로더가 파일을 고르는 규칙과 같다
        if len(hit) != 1 or tag not in hit[0].rsplit("/", 1)[-1]:
            raise GateFailed(f"{path.name}: {t}{tag}.txt 가 정확히 하나 있어야 하는데 {hit}")


def download(url: str, size: int, dst: Path, tries: int = 5) -> None:
    part = dst.with_suffix(".part")
    for _ in range(tries):
        have = part.stat().st_size if part.exists() else 0
        if have > size:
            part.unlink()
            have = 0
        if have == size:
            break
        subprocess.run(["curl", "-sS", "--fail", "-m", "1500", "-C", str(have), "-o", str(part), url], check=False)
    have = part.stat().st_size if part.exists() else 0
    if have != size:
        raise GateFailed(f"다운로드가 끝나지 않았습니다: {have:,}/{size:,}바이트")
    part.replace(dst)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--quarter", required=True)
    args = p.parse_args()
    dst = ZIP_DIR / args.quarter / zip_name(args.quarter)
    found = find_release(args.quarter)
    if not found:
        raise GateFailed(f"{args.quarter} 파일이 FDA 에 없습니다.")
    url, size = found
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not (dst.exists() and dst.stat().st_size == size):
        download(url, size, dst)
    others = [f.name for f in dst.parent.glob("faers_*.zip") if f != dst]
    if others:
        raise GateFailed(f"{dst.parent} 에 다른 zip 이 있습니다: {others}")
    check_zip(dst, args.quarter)
    print(f"{dst} ({size:,}바이트) 확인 완료")
    return 0


if __name__ == "__main__":
    run(main)
