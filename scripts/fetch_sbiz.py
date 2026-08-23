#!/usr/bin/env python3
# ISS-402
"""상권정보 업소를 반경으로 전량 조회해 공급 현황 JSON으로 저장한다."""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone


API_URL = "http://apis.data.go.kr/B553077/api/open/sdsc2/storeListInRadius"
MAX_PAGES = 20
KST = timezone(timedelta(hours=9))
CATEGORIES = ("카페", "음식점", "편의점", "세탁", "의원", "약국", "학원", "헬스", "미용", "펫")

# 실제 분류명 변화에 대응할 수 있도록 부분일치 규칙을 한곳에 둔다.
# 먼저 나오는 업종을 우선하므로 카페·편의점·약국 등 구체 업종을 음식점/의원보다 앞에 둔다.
SBIZ_CATEGORY_MAP = {
    "카페": ("커피", "카페", "찻집", "다방", "음료"),
    "편의점": ("편의점",),
    "세탁": ("세탁", "빨래방"),
    "약국": ("약국", "의약품"),
    "의원": ("의원", "병원", "의료", "치과", "한의"),
    "학원": ("학원", "교습", "교육", "공부방"),
    "헬스": ("헬스", "피트니스", "체력단련", "요가", "필라테스"),
    "미용": ("미용", "이발", "네일", "피부관리"),
    "펫": ("반려", "애완", "동물병원", "동물용품", "펫"),
    "음식점": ("음식", "한식", "중식", "일식", "양식", "분식", "주점", "제과", "패스트푸드"),
}


def load_api_key():
    """공공데이터포털 키를 정해진 우선순위로 읽는다."""
    for name in ("DATA_GO_KR_KEY", "DATA_GOV_API_KEY"):
        key = os.environ.get(name, "").strip()
        if key:
            return key
    print("오류: DATA_GO_KR_KEY 또는 DATA_GOV_API_KEY 환경변수가 필요합니다.", file=sys.stderr)
    return None


def request_json(params):
    """15초 제한으로 요청하며 최초 요청 뒤 최대 두 번 재시도한다."""
    url = API_URL + "?" + urllib.parse.urlencode(params)
    last_error = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=15) as response:
                return json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, UnicodeError) as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(0.2)
    raise RuntimeError(f"상권정보 API 요청 실패: {last_error}")


def response_parts(payload):
    """공공데이터포털 표준 응답에서 헤더·본문·업소 목록을 꺼낸다."""
    response = payload.get("response", payload)
    header = response.get("header", {})
    body = response.get("body", {})
    items = body.get("items", [])
    if isinstance(items, dict):
        items = items.get("item", [])
    if isinstance(items, dict):
        items = [items]
    return header, body, items if isinstance(items, list) else []


def fetch_all(api_key, lon, lat, radius):
    stores = []
    total_count = None
    for page in range(1, MAX_PAGES + 1):
        payload = request_json({
            "serviceKey": api_key, "cx": lon, "cy": lat, "radius": radius,
            "numOfRows": 1000, "pageNo": page, "type": "json",
        })
        header, body, items = response_parts(payload)
        result_code = str(header.get("resultCode", "00"))
        if result_code not in ("00", "0"):
            raise RuntimeError(f"API 오류 {result_code}: {header.get('resultMsg', '사유 없음')}")
        stores.extend(item for item in items if isinstance(item, dict))
        try:
            total_count = int(body.get("totalCount", len(stores)))
        except (TypeError, ValueError):
            total_count = len(stores)
        if len(stores) >= total_count or not items:
            return stores, total_count
    if total_count is not None and len(stores) < total_count:
        raise RuntimeError(f"20페이지 안전장치 도달: {len(stores)}/{total_count}개만 수집")
    return stores, len(stores)


def classify(store):
    names = " ".join(str(store.get(field, "")) for field in (
        "indsLclsNm", "indsMclsNm", "indsSclsNm", "indsLclsCd", "indsMclsCd", "indsSclsCd"
    )).lower()
    for category, keywords in SBIZ_CATEGORY_MAP.items():
        if any(keyword.lower() in names for keyword in keywords):
            return category
    return None


def safe_name(lon, lat):
    return f"sbiz_{lat}_{lon}".replace(".", "_")


def main():
    parser = argparse.ArgumentParser(description="상권정보 반경 내 업소 공급 수집")
    parser.add_argument("--lon", required=True, type=float)
    parser.add_argument("--lat", required=True, type=float)
    parser.add_argument("--radius", type=int, default=500)
    parser.add_argument("--out", default="data_raw/sbiz/")
    parser.add_argument("--name")
    args = parser.parse_args()
    if args.radius <= 0:
        print("오류: --radius는 양의 정수여야 합니다.", file=sys.stderr)
        return 1
    api_key = load_api_key()
    if not api_key:
        return 1

    try:
        stores, reported_total = fetch_all(api_key, args.lon, args.lat, args.radius)
    except RuntimeError as exc:
        print(f"오류: 업소 조회에 실패했습니다: {exc}", file=sys.stderr)
        return 1

    counts = {category: 0 for category in CATEGORIES}
    unmapped = 0
    for store in stores:
        category = classify(store)
        if category is None:
            unmapped += 1
        else:
            counts[category] += 1

    fetched_at = datetime.now(KST).isoformat()
    basis = (f"중심 ({args.lon}, {args.lat}), 반경 {args.radius}m, "
             f"수집일 {fetched_at[:10]}, 총 업소 {len(stores)}개 기준")
    result = {
        "marker": "real", "axis": "supply_gap",
        "assumed_location": None, "radius_m": args.radius,
        "basis": basis,
        "limitation": "상권정보 API 업종분류명의 키워드 부분일치 결과이며 미매핑 업소를 별도 집계했다.",
        "categories": {
            category: {"count": counts[category], "marker": "real", "basis": basis}
            for category in CATEGORIES
        },
        "unmapped_count": unmapped, "total_count": len(stores),
        "center": {"lon": args.lon, "lat": args.lat},
        "fetched_at": fetched_at, "source": "소상공인시장진흥공단 상가(상권)정보 API",
        "failures": ([] if reported_total == len(stores) else [{
            "step": "pagination", "reason": f"API totalCount={reported_total}, 수집={len(stores)}"
        }]),
    }
    os.makedirs(args.out, exist_ok=True)
    output_path = os.path.join(args.out, (args.name or safe_name(args.lon, args.lat)) + ".json")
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
