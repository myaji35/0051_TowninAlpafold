#!/usr/bin/env python3
# ISS-403
"""주소를 VWorld에서 조회해 좌표와 토지특성을 JSON으로 저장한다."""

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta


ADDRESS_API = "https://api.vworld.kr/req/address"
LAND_API = "https://api.vworld.kr/ned/data/getLandCharacteristics"
FALLBACK_ENV = "/Volumes/E_SSD/02_GitHub.nosync/0031_LandCheck/.env"


def load_api_key():
    key = os.environ.get("VWORLD_API_KEY", "").strip()
    if key:
        return key
    try:
        with open(FALLBACK_ENV, encoding="utf-8") as env_file:
            for raw_line in env_file:
                line = raw_line.strip()
                if line.startswith("VWORLD_API_KEY="):
                    key = line.split("=", 1)[1].strip().strip("\"'")
                    if key:
                        return key
    except OSError as exc:
        print(f"오류: API 키 파일을 읽을 수 없습니다: {exc}", file=sys.stderr)
    print("오류: VWORLD_API_KEY가 환경변수와 대체 .env 파일에 모두 없습니다.", file=sys.stderr)
    sys.exit(1)


def request_json(endpoint, params):
    url = endpoint + "?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url, timeout=15) as response:
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, UnicodeError) as exc:
        raise RuntimeError(f"{endpoint} 요청 실패: {exc}") from exc


def find_pnu(value):
    """응답에 명시적으로 제공된 PNU만 사용한다(추정하거나 조합하지 않음)."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key.lower() == "pnu" and item not in (None, ""):
                return str(item)
        for item in value.values():
            found = find_pnu(item)
            if found:
                return found
    elif isinstance(value, list):
        for item in value:
            found = find_pnu(item)
            if found:
                return found
    return None


def geocode(address, api_key):
    errors = []
    for address_type in ("PARCEL", "ROAD"):
        params = {
            "service": "address", "request": "getcoord", "version": "2.0",
            "crs": "epsg:4326", "type": address_type, "address": address,
            "format": "json", "key": api_key,
        }
        try:
            payload = request_json(ADDRESS_API, params)
            response = payload.get("response", {})
            if response.get("status") == "OK":
                return response
            errors.append(f"{address_type}: status={response.get('status', '없음')}")
        except RuntimeError as exc:
            errors.append(f"{address_type}: {exc}")
    raise RuntimeError("; ".join(errors))


def safe_name(address):
    slug = "_".join("".join(ch if ch.isalnum() else " " for ch in address).split())
    return slug or "vworld_result"


def main():
    parser = argparse.ArgumentParser(description="VWorld 주소 및 토지특성 조회")
    parser.add_argument("--address", required=True)
    parser.add_argument("--out", default="data_raw/vworld_namyangju/")
    parser.add_argument("--name")
    args = parser.parse_args()
    api_key = load_api_key()

    print(f"지오코딩 조회: {args.address}")
    try:
        response = geocode(args.address, api_key)
        point = response["result"]["point"]
        lon, lat = float(point["x"]), float(point["y"])
    except (RuntimeError, KeyError, TypeError, ValueError) as exc:
        print(f"오류: 지오코딩에 실패했습니다: {exc}", file=sys.stderr)
        return 1

    pnu = find_pnu(response)
    failures = []
    land_characteristics = None
    endpoints = [ADDRESS_API]
    if not pnu:
        reason = "PNU 미확보"
        failures.append({"step": "land_characteristics", "reason": reason})
        print(f"경고: 토지특성 조회 생략: {reason}", file=sys.stderr)
    else:
        endpoints.append(LAND_API)
        try:
            land_payload = request_json(LAND_API, {
                "key": api_key, "pnu": pnu, "format": "json",
                "numOfRows": 10, "pageNo": 1,
            })
            land_characteristics = land_payload.get("landCharacteristics")
            if not land_characteristics:
                reason = "API 응답에 토지특성 데이터가 없음"
                failures.append({"step": "land_characteristics", "reason": reason})
                print(f"경고: {reason}", file=sys.stderr)
        except RuntimeError as exc:
            reason = str(exc)
            failures.append({"step": "land_characteristics", "reason": reason})
            print(f"경고: 토지특성 조회 실패: {reason}", file=sys.stderr)

    refined = response.get("refined") or {}
    result = {
        "dataset_key": "vworld_land",
        "query_address": args.address,
        "refined_address": refined.get("text"),
        "structure": refined.get("structure"),
        "point": {"lon": lon, "lat": lat},
        "pnu": pnu,
        "land_characteristics": land_characteristics,
        "fetched_at": datetime.now(timezone(timedelta(hours=9))).isoformat(),
        "source": "VWorld OpenAPI",
        "api_endpoints_used": endpoints,
        "failures": failures,
    }
    os.makedirs(args.out, exist_ok=True)
    output_path = os.path.join(args.out, (args.name or safe_name(args.address)) + ".json")
    try:
        with open(output_path, "w", encoding="utf-8") as output_file:
            json.dump(result, output_file, ensure_ascii=False, indent=2)
            output_file.write("\n")
    except OSError as exc:
        print(f"오류: 결과 파일 저장 실패: {exc}", file=sys.stderr)
        return 1
    print(f"저장 완료: {output_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
