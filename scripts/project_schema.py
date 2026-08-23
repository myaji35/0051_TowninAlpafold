#!/usr/bin/env python3
"""Project input normalization and validation."""

from copy import deepcopy


CATEGORY_CODES = [
    "카페", "음식점", "편의점", "세탁", "의원",
    "약국", "학원", "헬스", "미용", "펫",
]


def _occupied_categories(units):
    return [
        unit.get("current_category")
        for unit in units
        if isinstance(unit, dict)
        and unit.get("status", "vacant") == "occupied"
        and unit.get("current_category") is not None
    ]


def normalize_project(obj):
    """Return a copy with non-physical defaults and derived tenants filled in."""
    normalized = deepcopy(obj)
    units = normalized.get("units")
    if isinstance(units, list):
        for unit in units:
            if isinstance(unit, dict):
                unit.setdefault("status", "vacant")
        normalized["existing_tenants"] = _occupied_categories(units)
    return normalized


def validate_project(obj):
    """Return ``(ok, messages)``; warning messages do not make ``ok`` false."""
    errors = []
    warnings = []
    if not isinstance(obj, dict):
        return False, ["project: object여야 합니다"]

    for field in ("name", "address"):
        value = obj.get(field)
        if not isinstance(value, str) or not value.strip():
            errors.append(f"{field}: 비어 있지 않은 문자열이 필요합니다")

    units = obj.get("units")
    if not isinstance(units, list) or not units:
        errors.append("units: 1개 이상의 배열이 필요합니다")
        units = []

    for index, unit in enumerate(units):
        prefix = f"units[{index}]"
        if not isinstance(unit, dict):
            errors.append(f"{prefix}: object여야 합니다")
            continue
        if not isinstance(unit.get("unit_id"), str):
            errors.append(f"{prefix}.unit_id: 문자열이 필요합니다")
        if not isinstance(unit.get("floor"), int) or isinstance(unit.get("floor"), bool):
            errors.append(f"{prefix}.floor: 정수가 필요합니다")
        area = unit.get("area_m2")
        if (not isinstance(area, (int, float)) or isinstance(area, bool)
                or area <= 0):
            errors.append(f"{prefix}.area_m2: 양수 number가 필요합니다")
        for field in ("water_supply", "hood", "parking"):
            if field in unit and unit[field] is not None and not isinstance(unit[field], bool):
                errors.append(f"{prefix}.{field}: bool 또는 null만 허용됩니다")
        status = unit.get("status", "vacant")
        if status not in ("vacant", "occupied"):
            errors.append(f"{prefix}.status: vacant 또는 occupied만 허용됩니다")
        category = unit.get("current_category")
        if category is not None and category not in CATEGORY_CODES:
            warnings.append(
                f"warning: unknown_category: {prefix}.current_category={category!r}"
            )

    derived = _occupied_categories(units)
    if "existing_tenants" in obj and obj.get("existing_tenants") != derived:
        warnings.append(
            "warning: existing_tenants가 occupied unit의 current_category 자동 도출값과 다릅니다"
        )
    tenants = obj.get("existing_tenants", derived)
    if isinstance(tenants, list):
        for index, category in enumerate(tenants):
            if category not in CATEGORY_CODES:
                warnings.append(
                    f"warning: unknown_category: existing_tenants[{index}]={category!r}"
                )

    return not errors, errors + warnings
