"""분기 계산과 FDA 분기 파일 확인. 표준 라이브러리만 쓴다 — Airflow 와 서버 스크립트(pipeline/)가 같이 쓴다."""
from __future__ import annotations

import re
import urllib.error
import urllib.request
from datetime import date

# 자동화 전에 손으로 적재한 마지막 분기. 이 행들은 source_zip 이 비어 있고 load_manifest 기록도 거의 없어서
# "이미 들어갔는지"를 표만 보고는 알 수 없다. 다시 적재하면 DRUG·REAC 이 통째로 중복되므로 아예 막는다.
BASELINE = "2026Q2"

# AEMS 로 바뀐 뒤에도(2026-03) 분기 파일은 faers_ascii_ 이름 그대로 나온다(2026Q3 확인).
# FDA 가 이름을 바꾸면 여기에 추가한다.
URL_TEMPLATES = ("https://fis.fda.gov/content/Exports/faers_ascii_{lower}.zip",
                 "https://fis.fda.gov/content/Exports/faers_ascii_{upper}.zip")
MIN_ZIP_BYTES = 20_000_000  # 실제 분기 파일은 60MB 안팎


def parse(quarter: str) -> tuple[int, int]:
    m = re.fullmatch(r"(\d{4})Q([1-4])", quarter)
    if not m:
        raise ValueError(f"분기는 2026Q3 형식이어야 합니다: {quarter!r}")
    return int(m[1]), int(m[2])


def shift(quarter: str, n: int) -> str:
    y, q = parse(quarter)
    i = y * 4 + (q - 1) + n
    return f"{i // 4}Q{i % 4 + 1}"


def last_finished(day: date) -> str:
    """그날 기준으로 이미 끝난 마지막 분기. 2026-10-20 → 2026Q3"""
    return shift(f"{day.year}Q{(day.month - 1) // 3 + 1}", -1)


def zip_name(quarter: str) -> str:
    """저장할 이름. load_manifest 가 파일 이름으로 중복을 막으므로 대소문자까지 항상 같아야 한다."""
    parse(quarter)
    return f"faers_ascii_{quarter}.zip"


def probe(url: str, timeout: float = 30) -> int | None:
    """분기 zip 이 실제로 올라와 있으면 전체 크기(바이트), 아니면 None.

    이 서버는 없는 파일에 404 나 500 을 주고, HEAD 응답의 크기는 0 이다. 그래서 앞 4바이트를 직접 받아 본다.
    """
    req = urllib.request.Request(url, headers={"Range": "bytes=0-3"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            size = re.search(r"/(\d+)$", r.headers.get("Content-Range") or "")
            if r.status == 206 and size and r.read(4) == b"PK\x03\x04" and int(size[1]) >= MIN_ZIP_BYTES:
                return int(size[1])
    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
        print(f"{url}: {exc}")
    return None


def find_release(quarter: str) -> tuple[str, int] | None:
    """(주소, 크기). 아직 공개 전이면 None."""
    parse(quarter)
    for t in URL_TEMPLATES:
        url = t.format(lower=quarter.lower(), upper=quarter)
        size = probe(url)
        if size:
            return url, size
    return None
