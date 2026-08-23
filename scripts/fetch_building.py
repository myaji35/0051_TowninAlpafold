#!/usr/bin/env python3
# ISS-412
"""주소로 건축물대장 표제부와 전유부를 조회해 JSON으로 저장한다."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path


BASE_URL = "http://apis.data.go.kr/1613000/BldRgstHubService"
SCRIPT_DIR = Path(__file__).resolve().parent


def now_kst():
    return datetime.now(timezone(timedelta(hours=9))).isoformat()


def safe_name(value):
    slug = "_".join("".join(ch if ch.isalnum() else " " for ch in value).split())
    return slug or "building"


def fail(failures, step, reason):
    failures.append({"step": step, "reason": reason})
    print(f"오류: {step}: {reason}", file=sys.stderr)


def fetch_vworld(address, failures):
    """기존 스크립트를 실행하고, 저장된 실제 응답 필드만 사용한다."""
    with tempfile.TemporaryDirectory(prefix="iss412-vworld-") as temp_dir:
        command = [sys.executable, str(SCRIPT_DIR / "fetch_vworld.py"),
                   "--address", address, "--out", temp_dir, "--name", "result"]
        try:
            completed = subprocess.run(command, capture_output=True, text=True, timeout=45)
        except (OSError, subprocess.TimeoutExpired) as exc:
            fail(failures, "vworld", f"fetch_vworld.py 실행 실패: {exc}")
            return None
        if completed.stderr:
            print(completed.stderr.rstrip(), file=sys.stderr)
        if completed.returncode != 0:
            fail(failures, "vworld", f"fetch_vworld.py 종료 코드 {completed.returncode}")
            return None
        try:
            payload = json.loads((Path(temp_dir) / "result.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            fail(failures, "vworld", f"VWorld 결과 파일 읽기 실패: {exc}")
            return None

    structure = payload.get("structure") or {}
    code = structure.get("level4AC")
    if not code:
        fail(failures, "bjdong_code", "VWorld 결과에 structure.level4AC가 없음")
        return None
    code = str(code)
    if len(code) != 10 or not code.isdigit():
        fail(failures, "bjdong_code", f"유효하지 않은 level4AC: {code}")
        return None
    return code


def request_items(path, api_key, sigungu_cd, bjdong_cd):
    params = {"serviceKey": api_key, "sigunguCd": sigungu_cd,
              "bjdongCd": bjdong_cd, "numOfRows": 1000, "pageNo": 1,
              "_type": "json"}
    url = f"{BASE_URL}/{path}?{urllib.parse.urlencode(params)}"
    try:
        with urllib.request.urlopen(url, timeout=15) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, UnicodeError) as exc:
        raise RuntimeError(f"요청 실패: {exc}") from exc
    header = (payload.get("response") or {}).get("header") or {}
    if str(header.get("resultCode", "00")) != "00":
        raise RuntimeError(f"API 오류 {header.get('resultCode')}: {header.get('resultMsg')}")
    items = (((payload.get("response") or {}).get("body") or {}).get("items") or {}).get("item", [])
    if isinstance(items, dict):
        return [items]
    return items or []


def number(value, integer=False):
    if value in (None, ""):
        return None
    try:
        return int(float(value)) if integer else float(value)
    except (TypeError, ValueError):
        return None


def main():
    parser = argparse.ArgumentParser(description="건축물대장 표제부·전유부 조회")
    parser.add_argument("--address", required=True)
    parser.add_argument("--out", default="data_raw/building/")
    parser.add_argument("--name")
    args = parser.parse_args()
    failures = []
    bjdong_code = fetch_vworld(args.address, failures)
    sigungu_cd = bjdong_code[:5] if bjdong_code else None
    bjdong_cd = bjdong_code[5:] if bjdong_code else None
    title_info = {"bld_nm": None, "grnd_flr_cnt": None, "ugrnd_flr_cnt": None,
                  "use_apr_day": None, "tot_area": None, "main_purps": None}
    expos_units = []
    api_key = (os.environ.get("DATA_GO_KR_KEY") or
               os.environ.get("DATA_GOV_API_KEY") or "").strip()
    if not api_key:
        fail(failures, "building_ledger", "DATA_GO_KR_KEY 또는 DATA_GOV_API_KEY가 없음; 조회 생략")
    elif not bjdong_code:
        fail(failures, "building_ledger", "법정동코드가 없어 조회 생략")
    else:
        try:
            titles = request_items("getBrTitleInfo", api_key, sigungu_cd, bjdong_cd)
            if not titles:
                fail(failures, "title_info", "표제부 응답에 항목이 없음")
            else:
                item = titles[0]
                title_info = {"bld_nm": item.get("bldNm") or None,
                              "grnd_flr_cnt": number(item.get("grndFlrCnt"), True),
                              "ugrnd_flr_cnt": number(item.get("ugrndFlrCnt"), True),
                              "use_apr_day": item.get("useAprDay") or None,
                              "tot_area": number(item.get("totArea")),
                              "main_purps": item.get("mainPurpsCdNm") or None}
        except RuntimeError as exc:
            fail(failures, "title_info", str(exc))
        try:
            for item in request_items("getBrExposInfo", api_key, sigungu_cd, bjdong_cd):
                expos_units.append({"ho_nm": item.get("hoNm") or None,
                                    "area_m2": number(item.get("area")),
                                    "floor": number(item.get("flrNo"), True)})
        except RuntimeError as exc:
            fail(failures, "expos_units", str(exc))

    result = {"dataset_key": "building_ledger",
              "marker": "unavailable" if failures else "real",
              "query_address": args.address, "bjdong_code": bjdong_code,
              "sigungu_cd": sigungu_cd, "bjdong_cd": bjdong_cd,
              "title_info": title_info, "expos_units": expos_units,
              "fetched_at": now_kst(),
              "source": "국토교통부 건축물대장 (BldRgstHubService)",
              "failures": failures}
    output_dir = Path(args.out)
    output_path = output_dir / f"{args.name or safe_name(args.address)}.json"
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        print(f"오류: 결과 파일 저장 실패: {exc}", file=sys.stderr)
        return 1
    print(f"저장 완료: {output_path}")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
