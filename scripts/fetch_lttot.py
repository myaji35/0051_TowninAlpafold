#!/usr/bin/env python3
# ISS-412
"""청약홈 분양정보 3종에서 키워드가 포함된 공고를 수집한다."""

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path


BASE_URL = "https://api.odcloud.kr/api/ApplyhomeInfoDetailSvc/v1"
ROUTES = (("apartment", "getAPTLttotPblancDetail", False),
          ("urban_officetel_commercial", "getUrbtyOfctlLttotPblancDetail", False),
          ("remainder", "getRemndrLttotPblancDetail", True))


def now_kst():
    return datetime.now(timezone(timedelta(hours=9))).isoformat()


def safe_name(value):
    slug = "_".join("".join(ch if ch.isalnum() else " " for ch in value).split())
    return slug or "lttot"


def request_data(endpoint, api_key):
    params = {"serviceKey": api_key, "page": 1, "perPage": 1000}
    url = f"{BASE_URL}/{endpoint}?{urllib.parse.urlencode(params)}"
    try:
        with urllib.request.urlopen(url, timeout=15) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, UnicodeError) as exc:
        raise RuntimeError(f"요청 실패: {exc}") from exc
    data = payload.get("data")
    if not isinstance(data, list):
        raise RuntimeError(f"API 응답 형식 오류: {payload.get('message') or 'data 배열 없음'}")
    return data


def first(item, *names):
    for name in names:
        if item.get(name) not in (None, ""):
            return item[name]
    return None


def normalize(item, route, is_remainder):
    return {"route": route,
            "announcement_name": first(item, "PBLANC_NM", "HOUSE_NM"),
            "house_name": first(item, "HOUSE_NM", "PBLANC_NM"),
            "address": first(item, "HSSPLY_ADRES", "SUBSCRPT_AREA_CODE_NM"),
            "supply_scale": first(item, "TOT_SUPLY_HSHLDCO", "SUPLY_HSHLDCO"),
            "announcement_date": first(item, "RCRIT_PBLANC_DE", "PBLANC_DE"),
            "developer": first(item, "BSNS_MBY_NM", "MDHS_TELNO"),
            "is_remainder": is_remainder}


def main():
    parser = argparse.ArgumentParser(description="청약홈 분양정보 3종 조회")
    parser.add_argument("--keyword", required=True)
    parser.add_argument("--region")
    parser.add_argument("--out", default="data_raw/lttot/")
    args = parser.parse_args()
    failures = []
    announcements = []
    api_key = (os.environ.get("DATA_GO_KR_KEY") or
               os.environ.get("DATA_GOV_API_KEY") or "").strip()
    if not api_key:
        reason = "DATA_GO_KR_KEY 또는 DATA_GOV_API_KEY가 없음; 3종 조회 생략"
        failures.append({"step": "lttot", "reason": reason})
        print(f"오류: lttot: {reason}", file=sys.stderr)
    else:
        keyword = args.keyword.casefold()
        region = args.region.casefold() if args.region else None
        for route, endpoint, is_remainder in ROUTES:
            try:
                for item in request_data(endpoint, api_key):
                    searchable = " ".join(str(value) for value in item.values() if value is not None).casefold()
                    if keyword in searchable and (not region or region in searchable):
                        announcements.append(normalize(item, route, is_remainder))
            except RuntimeError as exc:
                reason = str(exc)
                failures.append({"step": endpoint, "reason": reason})
                print(f"오류: {endpoint}: {reason}", file=sys.stderr)

    result = {"dataset_key": "lttot", "marker": "unavailable" if failures else "real",
              "keyword": args.keyword, "region": args.region,
              "announcements": announcements, "fetched_at": now_kst(),
              "source": "한국부동산원 청약홈 분양정보 (ApplyhomeInfoDetailSvc)",
              "failures": failures}
    output_dir = Path(args.out)
    output_path = output_dir / f"{safe_name(args.keyword)}.json"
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
