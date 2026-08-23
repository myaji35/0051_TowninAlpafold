#!/usr/bin/env python3
"""업종 시계열의 최근 12개월 추세를 산출한다."""

import argparse
import json
import statistics
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INPUT = ROOT / "simula_data_real.json"
DEFAULT_OUT = ROOT / "data_raw" / "trend" / "category_trend_real.json"

CATEGORY_LAYER_MAP = {
    "카페": "biz_cafe",
    "음식점": "biz_restaurant",
    "편의점": "biz_retail",
    "미용": "biz_service",
}
UNMAPPED = ["세탁", "의원", "약국", "학원", "헬스", "펫"]
CATEGORY_ORDER = [
    "카페", "음식점", "편의점", "세탁", "의원",
    "약국", "학원", "헬스", "미용", "펫",
]

# 월별 변동보다 의미 있는 방향성만 구분하기 위한 최소 변화율이다.
TREND_THRESHOLD = 0.05


def calc_change_rate(series):
    """최근 12개월의 직전 12개월 대비 변화율을 반환한다."""
    if not isinstance(series, (list, tuple)) or len(series) < 24:
        return None
    previous = statistics.fmean(series[-24:-12])
    recent = statistics.fmean(series[-12:])
    if previous == 0:
        return None
    return (recent - previous) / previous


def calc_trend(series):
    """시계열을 up/flat/down으로 판정하며 판정 불가는 None을 반환한다."""
    rate = calc_change_rate(series)
    if rate is None:
        return None
    if rate >= TREND_THRESHOLD:
        return "up"
    if rate <= -TREND_THRESHOLD:
        return "down"
    return "flat"


def load_dongs(path=DEFAULT_INPUT):
    with Path(path).open(encoding="utf-8") as handle:
        document = json.load(handle)
    dongs = document.get("dongs")
    if not isinstance(dongs, list):
        raise ValueError("입력 JSON에 dongs 배열이 없습니다.")
    return dongs


def median_series(dongs, layer):
    """여러 동의 동일 월 값을 중앙값으로 집계한다."""
    series_list = []
    for dong in dongs:
        series = dong.get("layers", {}).get(layer)
        if not isinstance(series, list):
            raise ValueError(f"{dong.get('name', '이름 없음')}의 {layer} 배열이 없습니다.")
        series_list.append(series)
    if not series_list:
        raise ValueError("산출할 동 데이터가 없습니다.")
    lengths = {len(series) for series in series_list}
    if len(lengths) != 1:
        raise ValueError(f"{layer} 시계열 길이가 동별로 다릅니다.")
    return [statistics.median(values) for values in zip(*series_list)]


def _mapped_item(category, layer, series):
    rate = calc_change_rate(series)
    value = calc_trend(series)
    if rate is None or value is None:
        return {
            "value": None,
            "marker": "unavailable",
            "basis": f"{layer} 시계열로 추세 판정 불가",
            "change_rate": None,
            "source_layer": layer,
        }

    previous = statistics.fmean(series[-24:-12])
    recent = statistics.fmean(series[-12:])
    approximation = ""
    if category == "편의점":
        approximation = " (소매 대분류 근사)"
    elif category == "미용":
        approximation = " (서비스 대분류 근사)"
    basis = (
        f"{layer}{approximation} 직전12개월 평균 {previous:.2f} → "
        f"최근12개월 평균 {recent:.2f}, 증감률 {rate:+.1%}"
    )
    return {
        "value": value,
        "marker": "real",
        "basis": basis,
        "change_rate": round(rate, 6),
        "source_layer": layer,
    }


def build_output(dongs, dong_name=None):
    """목업 trend 문서와 같은 categories 구조의 실산출 문서를 만든다."""
    if dong_name is None:
        selected = dongs
        scope = f"전국(서울 중심) {len(dongs)}개 동 중앙값"
    else:
        selected = [dong for dong in dongs if dong.get("name") == dong_name]
        if not selected:
            raise ValueError(f"동을 찾을 수 없습니다: {dong_name}")
        scope = dong_name

    mapped = {}
    for category, layer in CATEGORY_LAYER_MAP.items():
        series = selected[0]["layers"][layer] if dong_name else median_series(selected, layer)
        mapped[category] = _mapped_item(category, layer, series)

    unavailable = {
        category: {
            "value": None,
            "marker": "unavailable",
            "basis": "대응 시계열 레이어 없음 — 추세 판정 불가",
        }
        for category in UNMAPPED
    }
    categories = {
        category: mapped.get(category, unavailable.get(category))
        for category in CATEGORY_ORDER
    }
    return {
        "marker": "real",
        "axis": "trend",
        "scope": scope,
        "basis": (
            "simula_data_real.json 60개월(2020-01~2024-12) "
            "최근12개월 대비 직전12개월 증감률"
        ),
        "limitation": (
            "131개 동 중 121개가 서울이며 남양주 데이터가 없다. "
            "업종은 4개 대분류만 매칭되고 나머지 6개는 판정 불가다."
        ),
        "categories": categories,
    }


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dong", help="해당 이름의 동만 사용")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="출력 JSON 경로")
    return parser.parse_args()


def main():
    args = parse_args()
    result = build_output(load_dongs(), args.dong)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    print(f"생성 완료: {args.out}")


if __name__ == "__main__":
    main()
