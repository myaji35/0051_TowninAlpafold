#!/usr/bin/env python3
# ISS-408
"""SGIS 행정구역 인구·가구·주택 원시 통계를 JSON으로 저장한다."""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path


AUTH_URL = "https://sgisapi.kostat.go.kr/OpenAPI3/auth/authentication.json"
STATS_URLS = {
    "population": "https://sgisapi.kostat.go.kr/OpenAPI3/stats/searchpopulation.json",
    "household": "https://sgisapi.kostat.go.kr/OpenAPI3/stats/household.json",
    "housing": "https://sgisapi.kostat.go.kr/OpenAPI3/stats/house.json",
}
AGE_BANDS = ((0, 9), (10, 19), (20, 29), (30, 39), (40, 49), (50, 59), (60, 69), (70, 150))
KST = timezone(timedelta(hours=9))


def read_dotenv(path):
    values = {}
    try:
        with path.open(encoding="utf-8") as env_file:
            for raw_line in env_file:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip().strip("\"'")
    except FileNotFoundError:
        return values
    except OSError as exc:
        print(f"경고: .env 파일을 읽을 수 없습니다: {exc}", file=sys.stderr)
    return values


def load_credentials():
    key = os.environ.get("SGIS_CONSUMER_KEY", "").strip()
    secret = os.environ.get("SGIS_CONSUMER_SECRET", "").strip()
    if not (key and secret):
        root = Path(__file__).resolve().parent.parent
        values = read_dotenv(root / ".env")
        key = key or values.get("SGIS_CONSUMER_KEY", "").strip()
        secret = secret or values.get("SGIS_CONSUMER_SECRET", "").strip()
    if not (key and secret):
        print("오류: SGIS_CONSUMER_KEY와 SGIS_CONSUMER_SECRET이 환경변수 또는 프로젝트 .env에 필요합니다.", file=sys.stderr)
        return None
    return key, secret


def request_json(endpoint, params):
    url = endpoint + "?" + urllib.parse.urlencode(params)
    last_error = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=15) as response:
                return json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, UnicodeError) as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(0.2)
    raise RuntimeError(f"{endpoint} 요청 실패: {last_error}")


def checked_result(payload, step):
    err_cd = payload.get("errCd")
    if str(err_cd) not in ("0", "None"):
        raise RuntimeError(f"{step} API 오류 {err_cd}: {payload.get('errMsg', '사유 없음')}")
    if "result" not in payload:
        raise RuntimeError(f"{step} 응답에 result가 없습니다")
    return payload["result"]


def authenticate(key, secret):
    payload = request_json(AUTH_URL, {"consumer_key": key, "consumer_secret": secret})
    result = checked_result(payload, "인증")
    token = result.get("accessToken") if isinstance(result, dict) else None
    if not token:
        raise RuntimeError("인증 응답에 accessToken이 없습니다")
    return token


def collect_optional(name, endpoint, params, failures):
    try:
        return checked_result(request_json(endpoint, params), name)
    except RuntimeError as exc:
        reason = str(exc)
        failures.append({"step": name, "reason": reason})
        print(f"경고: {name} 조회 실패: {reason}", file=sys.stderr)
        return None


def main():
    parser = argparse.ArgumentParser(description="SGIS 행정동 배후수요 원시 통계 수집")
    parser.add_argument("--adm-cd", required=True)
    parser.add_argument("--out", default="data_raw/sgis/")
    parser.add_argument("--name")
    args = parser.parse_args()
    if not args.adm_cd.isdigit():
        print("오류: --adm-cd는 숫자 행정구역 코드여야 합니다.", file=sys.stderr)
        return 1
    credentials = load_credentials()
    if not credentials:
        return 1
    try:
        token = authenticate(*credentials)
    except RuntimeError as exc:
        print(f"오류: SGIS 인증에 실패했습니다: {exc}", file=sys.stderr)
        return 1

    base = {"accessToken": token, "adm_cd": args.adm_cd, "low_search": 0}
    failures = []
    population = collect_optional("population", STATS_URLS["population"], base, failures)
    household = collect_optional("household", STATS_URLS["household"], base, failures)
    housing = collect_optional("housing", STATS_URLS["housing"], base, failures)
    age_composition = {}
    for age_from, age_to in AGE_BANDS:
        label = f"{age_from}-{age_to}세"
        params = dict(base, age_from=age_from, age_to=age_to)
        age_composition[label] = collect_optional(
            f"age_composition:{label}", STATS_URLS["population"], params, failures
        )

    result = {
        "marker": "real" if not failures else "real_partial",
        "axis": "demand_fit", "adm_cd": args.adm_cd,
        "raw_stats": {
            "population": population, "household": household,
            "age_composition": age_composition, "housing": housing,
        },
        "note": "업종별 수요 점수 변환은 별도 이슈(도메인 규칙 정의 필요)",
        "source": "SGIS 통계지리정보서비스 OpenAPI",
        "api_endpoints_used": [AUTH_URL] + list(STATS_URLS.values()),
        "fetched_at": datetime.now(KST).isoformat(), "failures": failures,
    }
    os.makedirs(args.out, exist_ok=True)
    output_path = os.path.join(args.out, (args.name or f"sgis_{args.adm_cd}") + ".json")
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
