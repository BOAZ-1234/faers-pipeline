"""S3 → serving/data/ 로컬 캐시 동기화.

서빙 계층(app.py)은 런타임 데이터를 `serving/data/`(=로컬 캐시, git 제외)에서 읽는다.
이 스크립트가 S3(원본 저장소)에서 그 파일들을 1회 내려받아 캐시를 채운다. 멱등:
이미 있으면 건너뛴다(--force 로 재다운로드).

사전 조건: AWS 자격증명(로컬은 `AWS_PROFILE=faers`, EC2는 인스턴스 Role faers-ec2-role).

    AWS_PROFILE=faers python serving/sync_data.py        # 없는 것만 받기
    AWS_PROFILE=faers python serving/sync_data.py --force # 전부 재다운로드

버킷/프리픽스는 환경변수로 덮어쓸 수 있다: FAERS_S3_BUCKET, FAERS_S3_PREFIX.

주의: reaction_kor.csv 는 MedDRA(MSSO) 라이선스 파생물이다. 구독자 본인의 사설
버킷·사설 캐시에서만 쓰고, 공개 저장소·외부로 재배포하지 않는다. 없으면 앱은
부작용명을 영문으로 폴백한다(동작엔 지장 없음).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

BUCKET = os.environ.get("FAERS_S3_BUCKET", "boaz-1234-825494477740-ap-northeast-2-an")
PREFIX = os.environ.get("FAERS_S3_PREFIX", "serving")
DATA_DIR = Path(__file__).resolve().parent / "data"

# 로컬 캐시 파일명 -> S3 키(PREFIX 기준 상대)
FILES: dict[str, str] = {
    # 순위표 v6(= v5 피처 + log(a)). 서빙의 메인 테이블.
    "fct_signal_scores.parquet": "scoring_v6_loga/dt=20261205/fct_signal_scores.parquet",
    # 약명→성분 해소 사전(영문·브랜드) + 식약처 한글 제품명→성분.
    "resolution_merged.csv": "inputs/resolution_merged.csv",
    "kfda_product_ingredient.csv": "inputs/kfda_product_ingredient.csv",
    # MedDRA 29.0 조인 영문PT→한글 사전(라이선스 — 위 주의 참고).
    "reaction_kor.csv": "inputs/reaction_kor.csv",
    # 공동보고 성분 그룹화 클러스터(/coreport 표시 레이어).
    "coreport_clusters.json": "inputs/coreport_clusters.json",
    # 개별 신고 목록(/cases). build_case_list.py 산출물.
    "case_list.parquet": "inputs/case_list.parquet",
    # 관계 그래프(/graph) 전용 25만 건 샘플 케이스 우주.
    "kg_case_event.parquet": "inputs/kg_case_event.parquet",
    "kg_drug_case.parquet": "inputs/kg_drug_case.parquet",
    # 에이전트 ② signal_timeline 원천 — 전 쌍 분기 스냅샷(158MB).
    "panel_all.parquet": "inputs/panel_all.parquet",
    # 병용약 집계(/comeds). build_comeds.py 산출물(상위 N 신호).
    "comeds.parquet": "inputs/comeds.parquet",
}

# 로컬 캐시 파일명 -> S3 키(버킷 루트 기준 절대 — PREFIX 밖에 있는 파일용).
FULL_KEY_FILES: dict[str, str] = {
    # FDA 조치 정답셋(action_q) — D단계 백테스트 영역, serving/ 프리픽스 밖.
    "gold_cases.csv": "iceberg_warehouse/stage_c_silver/stage3/d_stage/gold_cases.csv",
}


# 분기 파이프라인(pipeline/release.py)이 "지금 쓸 파일"을 적어 두는 곳. 있으면 위 FILES 의 자리보다 우선한다.
CURRENT = "current.json"


def load_current() -> dict | None:
    """S3 의 current.json. 아직 없으면 {}, 읽지 못했으면(권한·네트워크) None."""
    r = subprocess.run(["aws", "s3", "cp", f"s3://{BUCKET}/{PREFIX}/{CURRENT}", "-"], capture_output=True,
                       text=True, encoding="utf-8")
    if r.returncode == 0:
        return json.loads(r.stdout)
    if any(s in r.stderr for s in ("404", "does not exist", "NoSuchKey")):
        return {}
    print(r.stderr.strip(), file=sys.stderr)
    return None


def main() -> int:
    force = "--force" in sys.argv[1:]
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    current = load_current()
    if current is None:
        print("current.json 을 읽지 못해 멈춥니다. AWS 자격증명을 확인하라.", file=sys.stderr)
        return 1
    # 캐시에 있는 파일을 어느 S3 자리에서 받았는지. 묶음이 바뀌면 그 파일만 다시 받는다.
    seen_path = DATA_DIR / ".synced.json"
    seen = json.loads(seen_path.read_text(encoding="utf-8")) if seen_path.exists() else FILES | FULL_KEY_FILES
    ok, skipped, failed = 0, 0, 0
    keys = {name: current.get("files", {}).get(name, key) for name, key in FILES.items()}
    all_files = [(name, key, f"s3://{BUCKET}/{PREFIX}/{key}") for name, key in keys.items()]
    all_files += [(name, key, f"s3://{BUCKET}/{key}") for name, key in FULL_KEY_FILES.items()]
    for name, key, uri in all_files:
        dst = DATA_DIR / name
        if dst.exists() and not force and seen.get(name) == key:
            print(f"  skip  {name} (이미 있음)")
            skipped += 1
            continue
        print(f"  pull  {uri} -> serving/data/{name}")
        r = subprocess.run(["aws", "s3", "cp", uri, str(dst)])
        if r.returncode == 0:
            ok += 1
            seen[name] = key
            seen_path.write_text(json.dumps(seen, indent=2), encoding="utf-8")
        else:
            print(f"  FAIL  {name} (returncode={r.returncode})", file=sys.stderr)
            failed += 1
    print(f"\n동기화 완료: 받음 {ok} · 건너뜀 {skipped} · 실패 {failed}  → {DATA_DIR}")
    if failed:
        print("실패가 있으면 AWS_PROFILE(또는 EC2 Role) 자격증명을 확인하라.", file=sys.stderr)
        return 1
    if current:  # 전부 받은 뒤에만 남긴다 — agent/config.py 가 순위표 버전 표기에 쓴다
        (DATA_DIR / CURRENT).write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        (DATA_DIR / CURRENT).unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
