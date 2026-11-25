"""Build a property skeleton while keeping public data and assumptions distinct."""

from copy import deepcopy

from . import fetch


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


def _mark_manual(data, overrides):
    for section in ("site", "building"):
        supplied = overrides.get(section, {})
        if section not in data or not isinstance(supplied, dict):
            continue
        fields = data[section].setdefault("source", {})
        for key in supplied.keys() - {"source", "parcels", "floors"}:
            fields[key] = "수기"
        list_key = "parcels" if section == "site" else "floors"
        if isinstance(supplied.get(list_key), list):
            for entry in data[section][list_key]:
                if isinstance(entry, dict):
                    entry["source"] = {key: "수기" for key in entry.keys() - {"source"}}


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
    if parcel.get("lot") and parcel.get("area_m2", 0) > 0:
        site["parcels"].append(parcel)
    else:
        for field in ("lot", "area_m2", "land_category", "official_price_per_m2"):
            site["source"][field] = parcel["source"][field]
    _copy_fields(site, land, ("zoning",))
    if uses.get("zoning"):
        site["zoning"], site["source"]["zoning"] = " / ".join(uses["zoning"]), _source(uses)
    _copy_fields(site, {**uses, "districts": " / ".join(uses.get("districts", [])) or None,
                        "district_plan": (" / ".join(uses["district_plan"]) or "해당 없음")
                        if uses.get("status") == "ok" else None}, ("districts", "district_plan"))
    building = {"floors": deepcopy(register.get("floors", [])), "source": {}}
    for floor in building["floors"]:
        floor["source"] = {key: _source(register) for key in floor}
    title_status = {}
    if "title" in register.get("unavailable", {}):
        title_status = {"status": "error", "reason": register["unavailable"]["title"]}
    elif "title" in register:
        title_status = {"status": "ok", "reason": None}
    _copy_fields(building, {**register, **register.get("title", {}), **title_status},
                 ("total_area_m2", "coverage_pct", "far_pct", "footprint_m2",
                  "main_use", "approval_date", "above_floors", "below_floors"))
    data = {
        "meta": {"project_name": address},
        "site": site, "building": building,
        "acquisition": {}, "operation": {"revenue": {}},
        "references": {"trade_prices": trades, "land_parcel": parcel,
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
        _merge(data, assumptions)
        _mark_manual(data, assumptions)
    return data
