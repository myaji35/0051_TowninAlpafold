"""Parcel height evidence shared by forms, permits and public records."""

import math
import re
from datetime import date

HEIGHT_LABELS = {"height_base_m": "기준 높이", "height_limit_m": "최고 높이"}


def is_height_restriction(name):
    return "가로구역별최고높이제한지역" in re.sub(r"\s+", "", name)


def designation_group(name):
    if "지구단위계획" in name:
        return "지구단위계획"
    if name.endswith("지역") and not is_height_restriction(name):
        return "용도지역"
    return "용도지구·기타"


def height_entry(value, sources, key):
    """Return the two ledger cells, without borrowing evidence from another field."""
    source = sources.get(key) if isinstance(sources, dict) else None
    if not isinstance(source, dict) or not source.get("notice_date"):
        return "미확인", "고시문 미확보"
    fields = ("source", "notice_date", "note", "url")
    if (source.get("kind") != "공공" or source.get("status") != "ok"
            or not all(isinstance(source.get(k), str) and source[k].strip() for k in fields)
            or not re.fullmatch(r"https?://[^/\s]+(?:/\S*)?", source["url"])):
        return "미확인", "필지별 높이 결정도 대조 필요"
    try:
        date.fromisoformat(source["notice_date"])
    except ValueError:
        return "미확인", "고시일 확인 필요"
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        return "미확인", "고시 높이 수치 미확보"
    number = int(value) if value == int(value) else value
    return f"{number}m", " · ".join(source[k] for k in fields)


def verified_height(site, key):
    value = site.get(key)
    number, _ = height_entry(value, site.get("source"), key)
    return None if number == "미확인" else value


def with_verified_heights(data):
    """Filter property JSON without changing the original input or adding absent fields."""
    site = data.get("site")
    if not isinstance(site, dict):
        return data
    heights = {key: verified_height(site, key) for key in HEIGHT_LABELS if key in site}
    return {**data, "site": {**site, **heights}}


def height_text(value, sources, key):
    number, detail = height_entry(value, sources, key)
    return f"{number}({detail})"


def height_display(site):
    return {key: height_text(site.get(key), site.get("source"), key) for key in HEIGHT_LABELS}
