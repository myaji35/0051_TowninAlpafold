"""Build a property skeleton while keeping public data and assumptions distinct."""

import re
from copy import deepcopy

from . import fetch
from .checks import _normalized_lot, address_lot
from .estimates import ledger_estimates
from .zoning_rules import RULE_FIELDS, zoning_limits

PARCEL_FIELDS = ("lot", "area_m2", "land_category", "official_price_per_m2")
EXISTING_BUILDING_FIELDS = ("approval_date", "main_use", "above_floors", "below_floors", "total_area_m2")


def _source(result):
    return {"kind": "공공", **{key: result.get(key) for key in ("source", "fetched_at", "status", "reason")}}


def _copy_fields(target, result, fields):
    for field in fields:
        value = result.get(field)
        if value is not None:
            target[field] = value
        target["source"][field] = _source(result)


def _merge(target, overrides):
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _merge(target[key], value)
        else:
            target[key] = deepcopy(value)


def _same_value(manual, public):
    if type(manual) in (int, float) and type(public) in (int, float):
        return abs(manual - public) <= abs(public) * 0.005
    if isinstance(manual, str) and isinstance(public, str):
        left, right = (re.sub(r"\s+", "", value) for value in (manual, public))
        if left and right and (left in right or right in left):
            return True
        left, right = (re.sub(r"\([^()]*\)", "", value).removesuffix("구역") for value in (left, right))
        return bool(left) and left == right
    return manual == public


def _merge_sourced_fields(target, supplied, path, mismatches, *, prefer_manual=()):
    sources = target.setdefault("source", {})
    for field, manual in supplied.items():
        if manual is None or manual == "":
            continue
        public, source = target.get(field), sources.get(field)
        if (public is not None and isinstance(source, dict) and source.get("kind") in ("공공", "법정상한")
                and source.get("status") == "ok"):
            if field == "lot" and isinstance(manual, str) and isinstance(public, str):
                equal = _normalized_lot(manual) == _normalized_lot(public)
            else:
                equal = manual == public if field in ("pnu", "lawd_cd") else _same_value(manual, public)
            if equal:
                sources[field] = {**source, "manual_match": True}
                continue
            mismatch = {"field": f"{path}.{field}", "manual": deepcopy(manual),
                        "public": public, "source": source.get("source")}
            if field in prefer_manual:
                mismatch.update(used="manual", source_kind=source["kind"], note=source.get("note"))
            mismatches.append(mismatch)
            if field not in prefer_manual:
                continue
        target[field], sources[field] = deepcopy(manual), "수기"


def _merge_parcels(public, manual, mismatches):
    unmatched = list(public)
    parcels = []
    for index, supplied in enumerate(manual):
        lot = supplied.get("lot")
        match = next((parcel for parcel in unmatched if isinstance(lot, str) and parcel.get("lot")
                      and _normalized_lot(parcel["lot"]) == _normalized_lot(lot)), None)
        if len(public) == len(manual) == 1:
            match = public[0]
        if match is not None:
            unmatched.remove(match)
        parcel = deepcopy(match) if match is not None else {}
        fields = {key: value for key, value in supplied.items() if key != "source"}
        _merge_sourced_fields(parcel, fields, f"site.parcels[{index}]", mismatches)
        parcels.append(parcel)
    parcels.extend(parcel for parcel in unmatched if parcel.get("lot") and parcel.get("area_m2", 0) > 0)
    return parcels


def _apply_assumptions(data, overrides, register):
    _merge(data, {key: value for key, value in overrides.items() if key not in ("site", "building")})
    mismatches = []
    for section in ("site", "building"):
        if section not in overrides:
            continue
        supplied = overrides[section]
        if not isinstance(supplied, dict):
            raise ValueError(f"{section}: 수기 가정은 JSON 객체여야 합니다.")
        target = data[section]
        list_key = "parcels" if section == "site" else "floors"
        if list_key in supplied:
            items = supplied[list_key]
            if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
                raise ValueError(f"{section}.{list_key}: 수기 가정은 JSON 객체 목록이어야 합니다.")
            if list_key == "parcels":
                public = target["parcels"] or [data["references"]["land_parcel"]]
                target["parcels"] = _merge_parcels(public, items, mismatches)
            else:
                existing = {key: target[key] for key in EXISTING_BUILDING_FIELDS if target.get(key) is not None}
                if existing and register.get("status") in ("ok", "partial"):
                    if "above_floors" in existing and "below_floors" in existing:
                        existing["floor_count"] = len(target["floors"]) or existing["above_floors"] + existing["below_floors"]
                    data["references"]["existing_building"] = {
                        **existing, "source": _source({**register, "status": "ok", "reason": None}),
                    }
                target["floors"] = [
                    {**deepcopy(item), "source": {key: "수기" for key in item if key != "source"}}
                    for item in items
                ]
        fields = {key: value for key, value in supplied.items() if key not in ("source", list_key)}
        _merge_sourced_fields(target, fields, section, mismatches,
                              prefer_manual=RULE_FIELDS if section == "site" else ())
    if mismatches:
        data["references"]["source_mismatches"] = mismatches


def autofill(address, assumptions=None, *, refresh=False):
    located = fetch.resolve_address(address, refresh=refresh)
    pnu, code = located.get("pnu"), located.get("lawd_cd")
    unavailable = {"status": "error", "reason": "PNU 미확보"}
    land = fetch.land_characteristics(pnu, refresh=refresh) if pnu else unavailable
    uses = fetch.land_use(pnu, refresh=refresh) if pnu else unavailable
    register = fetch.building_register(pnu, refresh=refresh) if pnu else unavailable
    trades = (fetch.trade_prices(code, district_name=located.get("district_name"), refresh=refresh) if code else
              {"status": "error", "reason": "법정동코드 미확보"})
    site = {"address": address, "parcels": [], "source": {"address": "수기"}}
    location = {**located, "longitude": located.get("x"), "latitude": located.get("y")}
    _copy_fields(site, location, ("latitude", "longitude", "pnu", "lawd_cd", "parcel_address"))
    parcel = {"source": {}}
    _copy_fields(parcel, located, ("lot",))
    _copy_fields(parcel, land, ("area_m2", "land_category", "official_price_per_m2", "year"))
    register_title = register.get("title", {})
    title_area = register_title.get("land_area_m2") if "title" not in register.get("unavailable", {}) else None
    land_area = parcel.get("area_m2") if land.get("status") == "ok" else None
    area_discrepancy = None
    if title_area and title_area > 0:
        if not land_area or land_area <= 0:
            parcel["area_m2"] = title_area
            parcel["source"]["area_m2"] = _source({
                **register, "source": "건축물대장 대지면적", "status": "ok", "reason": None,
            })
        elif abs(land_area - title_area) > 1:
            area_discrepancy = {"land": land_area, "building": title_area}
    if parcel.get("area_m2", 0) > 0 and not parcel.get("lot"):
        lot = address_lot(located.get("parcel_address") or address)
        if lot:
            parcel["lot"], parcel["source"]["lot"] = lot, "수기"
    if parcel.get("lot") and parcel.get("area_m2", 0) > 0:
        site["parcels"].append(parcel)
    else:
        for field in PARCEL_FIELDS:
            site["source"][field] = parcel["source"][field]
    _copy_fields(site, land, ("zoning",))
    if uses.get("status") == "ok" and uses.get("zoning"):
        site["zoning"], site["source"]["zoning"] = " / ".join(uses["zoning"]), _source(uses)
    _copy_fields(site, {**uses, "districts": " / ".join(uses.get("districts", [])) or None,
                        "district_plan": (" / ".join(uses.get("district_plan", [])) or "해당 없음")
                        if uses.get("status") == "ok" else None}, ("districts", "district_plan"))
    if site["source"]["zoning"].get("status") == "ok":
        rules = zoning_limits(site.get("zoning"), address)
        site["source"].update(rules.pop("source", {}))
        site.update(rules)
    building = {"floors": deepcopy(register.get("floors", [])), "source": {}}
    for floor in building["floors"]:
        floor["source"] = {key: _source(register) for key in floor}
    title_status = {}
    if "title" in register.get("unavailable", {}):
        title_status = {"status": "error", "reason": register["unavailable"]["title"]}
    elif "title" in register and register.get("status") in ("ok", "partial"):
        title_status = {"status": "ok", "reason": None}
    title_fields = ("total_area_m2", "coverage_pct", "far_pct", "footprint_m2",
                    "main_use", "approval_date", "above_floors", "below_floors")
    _copy_fields(building, {**register, **register_title, **title_status}, title_fields)
    building_extra_fields = ("violation", *fetch.BUILDING_EXTRA_TEXT_FIELDS, *fetch.BUILDING_EXTRA_MEASUREMENTS,
                             *fetch.BUILDING_EXTRA_COUNTS)
    data = {
        "meta": {"project_name": address},
        "site": site, "building": building,
        "acquisition": {}, "operation": {"revenue": {}},
        "references": {"trade_prices": trades, "land_parcel": parcel,
                       "land_use": {"designations": deepcopy(uses.get("designations", [])), "source": _source(uses)},
                       "land_extra": {**{field: land.get(field) for field in fetch.LAND_EXTRA_FIELDS},
                                      "source": _source(land)},
                       "building_title": {field: building[field] for field in title_fields if field in building},
                       "building_floors": deepcopy(register.get("floors", [])),
                       "building_extra": {**{field: register_title.get(field) for field in building_extra_fields},
                                          "source": _source({**register, **title_status})},
                       "lookup_status": {label: _source(result) for label, result in (
                           ("주소", located), ("토지특성", land), ("토지이용계획", uses),
                           ("건축물대장", register), ("실거래가", trades))}},
    }
    for field, reason in register.get("unavailable", {}).items():
        label = {"title": "표제부", "floors": "층별개요"}[field]
        data["references"]["lookup_status"][label] = _source({**register, "status": "error", "reason": reason})
    if assumptions is not None:
        if not isinstance(assumptions, dict):
            raise ValueError("수기 가정은 JSON 객체여야 합니다.")
        _apply_assumptions(data, assumptions, register)
    if area_discrepancy:
        data["references"]["land_area_discrepancy"] = area_discrepancy
    data["references"]["ledger_estimates"] = ledger_estimates(site, building, trades)
    return data
