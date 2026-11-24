#!/usr/bin/env python3
"""공공데이터로 건물별 호실 공실 후보를 산출한다."""

import argparse
import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlencode
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
LEDGER_URL = "https://apis.data.go.kr/1613000/BldRgstHubService"
STORE_URL = "https://apis.data.go.kr/B553077/api/open/sdsc2/storeListInPnu"
SOURCES = ["건축HUB 건축물대장", "소상공인 상가정보"]
STATUSES = ("occupied", "occupied_floor", "vacant_candidate", "unknown")
RESIDENTIAL_PURPOSES = (
    "주거", "오피스텔", "연립주택", "다세대", "아파트", "공동주택", "단독주택",
    "다가구", "다중주택", "기숙사",
)
NON_COMMERCIAL_PURPOSES = RESIDENTIAL_PURPOSES + ("생활숙박", "숙박", "호텔", "여관", "모텔")
ANCILLARY_PURPOSES = (
    "주차장", "기계실", "전기실", "계단실", "복도", "창고", "화장실", "발전기실",
    "물탱크", "펌프실", "설비실", "승강기실",
)
ROOFTOP = "옥탑"
LIMITATIONS = [
    "상가정보의 호수 정보가 누락된 경우 층별 업소 수로 추정합니다.",
    "한 업소가 여러 호실을 사용할 수 있어 상가 호실 수에서 층별 업소 수를 뺀 값은 공실 상한 추정치입니다.",
]
STORE_FIELDS = ("flrNo", "hoNo", "bizesNm", "indsSclsNm", "bizesId")


def read_key():
    key = os.environ.get("DATA_GO_KR_KEY", "").strip()
    if key:
        return key
    env_file = ROOT / ".env"
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            name, _, value = line.partition("=")
            if name.strip() == "DATA_GO_KR_KEY":
                return value.strip().strip("\"'")
    return ""


def mask_url(url):
    return re.sub(r"([?&]serviceKey=)[^&#]*", r"\g<1>***", url, flags=re.I)


def report_error(errors, step, reason, url=None):
    error = {"step": step, "reason": reason}
    if url:
        error["url"] = mask_url(url)
    errors.append(error)
    print("오류", step, reason, error.get("url", ""), file=sys.stderr)


def request_rows(url, key, params, errors, *, store=False):
    rows = []
    page = 1
    size = 1000 if store else 100
    while True:
        query = urlencode(dict(params, numOfRows=size, pageNo=page))
        request_url = f"{url}?{query}&serviceKey={key}"
        try:
            with urlopen(request_url, timeout=15) as response:
                data = json.load(response)
            envelope = data if store else data["response"]
            code = str(envelope["header"]["resultCode"])
            if store and code == "03":
                return rows
            if code not in (("00", "0") if store else ("00",)):
                safe_code = code if re.fullmatch(r"[0-9]{1,3}", code) and code not in key else ""
                report_error(errors, url.rsplit("/", 1)[-1], f"API 오류 {safe_code}".strip(), request_url)
                return rows
            body = envelope["body"]
            items = body.get("items") or []
            if not store and isinstance(items, dict):
                items = items.get("item", [])
            if isinstance(items, dict):
                items = [items]
            if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
                raise ValueError
            total = body.get("totalCount")
            if total is not None:
                total = int(total)
        except HTTPError as exc:
            report_error(errors, url.rsplit("/", 1)[-1], f"HTTP {exc.code}", request_url)
            return rows
        except (URLError, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            reason = "네트워크 요청 실패" if isinstance(exc, OSError) else "응답 형식 오류"
            report_error(errors, url.rsplit("/", 1)[-1], reason, request_url)
            return rows
        rows.extend(items)
        if not items or (len(rows) >= total if total is not None else len(items) < size):
            return rows
        page += 1


def compact(value):
    return "".join(str(value if value is not None else "").upper().split())


def normalize_floor(value):
    label = compact(value)
    label = re.sub(r"^(?:지하?|B)(\d+)(?:층|F)?$", r"-\1", label)
    label = re.sub(r"^(?:지상)", "", label).removesuffix("층").removesuffix("F")
    return int(label) if re.fullmatch(r"-?[0-9]+", label) else None


def normalize_ho(value):
    label = compact(value).removesuffix("호")
    label = re.sub(r"^지하", "B", label)
    if label in {"", "-", "0"}:
        return None
    return re.sub(r"^(B?)0+(?=[0-9])", r"\1", label)


def make_pnu(building):
    land_type = {"0": "1", "1": "2"}.get(str(building["platGbCd"]).strip())
    bun, ji = (compact(building[field]) for field in ("bun", "ji"))
    if not land_type or not all(re.fullmatch(r"[0-9]{1,4}", part) for part in (bun, ji)):
        raise ValueError("PNU 구성 불가")
    return str(building["sigunguCd"]) + str(building["bjdongCd"]) + land_type + bun.zfill(4) + ji.zfill(4)


def purpose_label(value):
    return compact(re.sub(r"\([^()]*\)|（[^（）]*）", "", str(value or "")))


def has_purpose(value, purposes):
    label = purpose_label(value)
    qualifiers = re.findall(r"\(([^()]*)\)|（([^（）]*)）", str(value or ""))
    explicit_uses = {compact(text) for pair in qualifiers for text in pair if text}
    return any(purpose in label or purpose in explicit_uses for purpose in purposes)


def unit_has_purpose(unit, purposes):
    return any(has_purpose(value, purposes)
               for value in [unit.get("purpose"), *unit.get("purpose_candidates", [])])


def exclusion_reason(unit):
    if unit.get("floor_label") == ROOFTOP:
        return "rooftop"
    if unit.get("source") == "getBrFlrOulnInfo" and unit_has_purpose(unit, ANCILLARY_PURPOSES):
        return "ancillary"
    if unit_has_purpose(unit, NON_COMMERCIAL_PURPOSES):
        return "non_commercial_purpose"
    return None


def analyze_vacancy(units, stores, *, complete=True):
    stores_by_room = defaultdict(list)
    anonymous_by_floor = Counter()
    stores_without_floor = 0
    for store in stores:
        floor, ho = normalize_floor(store.get("flrNo")), normalize_ho(store.get("hoNo"))
        if floor is None:
            stores_without_floor += 1
        elif ho:
            stores_by_room[floor, ho].append(store)
        else:
            anonymous_by_floor[floor] += 1

    excluded = [exclusion_reason(unit) for unit in units]
    room_counts = Counter((unit["floor"], normalize_ho(unit["ho"]))
                          for unit, reason in zip(units, excluded)
                          if reason is None and unit["floor"] is not None)
    matches_by_unit = []
    remaining_by_floor = Counter()
    for unit, reason in zip(units, excluded):
        floor, ho = unit["floor"], normalize_ho(unit["ho"])
        matches = []
        if reason is None and floor is not None:
            if room_counts[floor, ho] == 1:
                matches = stores_by_room.get((floor, ho), [])
            remaining_by_floor[floor] += int(not matches)
        matches_by_unit.append(matches)

    floors = {}
    for floor, commercial_units in sorted(remaining_by_floor.items(), reverse=True):
        stores_on_floor = anonymous_by_floor[floor]
        if not complete:
            status = "unknown"
        elif stores_on_floor >= commercial_units:
            status = "occupied_full"
        elif stores_on_floor == 0:
            status = "vacant_candidate_floor"
        else:
            status = "partial"
        floors[floor] = {
            "floor": floor, "commercial_units": commercial_units,
            "stores_on_floor": stores_on_floor, "status": status,
            "est_vacant_units": max(commercial_units - stores_on_floor, 0) if complete else None,
            "uncertain_due_to_unfloored_stores": stores_without_floor > 0,
        }

    results = []
    for unit, reason, matches in zip(units, excluded, matches_by_unit):
        floor = unit["floor"]
        if reason:
            status, evidence = "excluded_non_commercial", {"reason": reason}
        elif floor is None:
            status, evidence = "unknown", {"reason": "unit_without_floor"}
        else:
            if matches:
                status = "occupied"
                evidence = {"stores": [{field: store.get(field) for field in ("bizesId", "bizesNm")}
                                       for store in matches]}
            else:
                status, reason = {
                    "occupied_full": ("occupied_floor", "occupied_full_floor"),
                    "vacant_candidate_floor": ("vacant_candidate", "no_store_on_floor"),
                    "partial": ("unknown", "partial_floor"),
                    "unknown": ("unknown", "incomplete_store_data"),
                }[floors[floor]["status"]]
                evidence = {"reason": reason}
        results.append(dict(unit, status=status, evidence=evidence))
    return {"units": results, "floors": list(floors.values()),
            "stores_total": len(stores), "stores_without_floor": stores_without_floor,
            "limitations": LIMITATIONS}


def number(value):
    try:
        result = float(value)
    except (ValueError, TypeError):
        return None
    return result if float("-inf") < result < float("inf") else None


def unit_identity(row):
    kind, kind_name = compact(row.get("flrGbCd")), compact(row.get("flrGbCdNm"))
    if kind == "30" or kind_name == ROOFTOP:
        floor = ROOFTOP
    else:
        floor = normalize_floor(row.get("flrNo")) or normalize_floor(row.get("flrNoNm")) or None
        if floor is not None and (kind == "10" or kind_name == "지하"):
            floor = -abs(floor)
    return compact(row.get("dongNm")) or None, floor, normalize_ho(row.get("hoNm"))


class AmbiguousDong(ValueError):
    pass


def building_rows(building, endpoint, params, key, errors, *, shared_blank_dong=False):
    rows = request_rows(f"{LEDGER_URL}/{endpoint}", key, params, errors)
    land_type = compact(building.get("platGbCd"))
    rows = [row for row in rows if compact(row.get("platGbCd")) in ("", land_type)]
    dong = compact(building.get("dongNm"))
    if dong:
        return [row for row in rows if compact(row.get("dongNm")) == dong]
    if shared_blank_dong and rows:
        pk = compact(building.get("mgmBldrgstPk"))
        scoped = [row for row in rows if compact(row.get("mgmBldrgstPk")) == pk]
        if not scoped:
            raise AmbiguousDong
        return scoped
    return rows


def row_purpose(row):
    return row.get("mainPurpsCdNm") or row.get("etcPurps") or None


def row_purposes(row):
    return [value for field in ("mainPurpsCdNm", "etcPurps") if (value := row.get(field))]


def collect_units(building, key, errors, *, shared_blank_dong=False):
    params = {field: building[field] for field in ("sigunguCd", "bjdongCd", "bun", "ji")}
    params["_type"] = "json"
    collective = (str(building.get("regstrKindCd")) == "3"
                  or "집합" in (building.get("regstrGbCdNm") or "")
                  or str(building.get("regstrGbCd")) == "2")
    source = "getBrExposInfo" if collective else "getBrFlrOulnInfo"
    rows = building_rows(building, source, params, key, errors, shared_blank_dong=shared_blank_dong)
    groups = defaultdict(list)
    for row in rows:
        dong, floor, ho = unit_identity(row)
        if collective and not ho:
            continue
        group = (dong, floor, ho) if collective else (None, floor, purpose_label(row_purpose(row)))
        groups[group].append(row)

    units = []
    for group in groups.values():
        row = group[0]
        dong, floor, ho = unit_identity(row)
        parts = [number(item.get("area")) for item in group]
        unit = {"dong": dong, "floor": None if floor == ROOFTOP else floor, "ho": ho,
                "purpose": row_purpose(row), "source": source,
                "area_m2": sum(parts) if not collective and all(part is not None for part in parts) else None}
        if floor == ROOFTOP:
            unit["floor_label"] = ROOFTOP
        unit["purpose_candidates"] = sorted({value for item in group for value in row_purposes(item)})
        units.append(unit)
    return params, collective, units


def enrich_units(units, floor_rows, area_rows):
    purposes = defaultdict(set)
    for row in floor_rows:
        if purpose := row_purpose(row):
            purposes[unit_identity(row)[:2]].add(purpose)
    private_rows = defaultdict(list)
    recorded_floors = defaultdict(set)
    for row in area_rows:
        if str(row.get("exposPubuseGbCd")) == "1" or row.get("exposPubuseGbCdNm") == "전유":
            dong, floor, ho = unit_identity(row)
            private_rows[dong, floor, ho].append(row)
            if ho and floor is not None:
                recorded_floors[dong, ho].add(floor)
    for unit in units:
        dong, ho = compact(unit.get("dong")) or None, unit["ho"]
        floor = unit.get("floor_label") or unit["floor"]
        if floor is None and len(recorded_floors[dong, ho]) == 1:
            floor = next(iter(recorded_floors[dong, ho]))
            if floor == ROOFTOP:
                unit["floor_label"] = ROOFTOP
            else:
                unit["floor"] = floor
        rows = private_rows.get((dong, floor, ho), [])
        private_purposes = [row for row in rows if row_purpose(row)]
        candidates = set(unit.get("purpose_candidates", []))
        if unit["purpose"]:
            candidates.add(unit["purpose"])
        if private_purposes:
            largest = max(private_purposes, key=lambda row: number(row.get("area")) or 0)
            unit["purpose"] = row_purpose(largest)
            candidates.update(value for row in private_purposes for value in row_purposes(row))
        elif not unit["purpose"] and len(purposes[dong, floor]) == 1:
            unit["purpose"] = next(iter(purposes[dong, floor]))
            candidates.add(unit["purpose"])
        unit["purpose_candidates"] = sorted(candidates)
        parts = [number(row.get("area")) for row in rows]
        if parts and all(part is not None for part in parts):
            unit["area_m2"] = sum(parts)


def write_json(path, value, key):
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)
    if key:
        for secret in {key, unquote(key)}:
            content = content.replace(secret, "***")
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(content + "\n", encoding="utf-8")
    tmp.replace(path)


def building_location(building):
    return {"name": (building.get("bldNm") or "").strip() or None,
            "address": building.get("newPlatPlc") or building.get("platPlc")}


def parcel_identity(building):
    return tuple(compact(building.get(field)) for field in ("sigunguCd", "bjdongCd", "platGbCd")) + tuple(
        compact(building.get(field)).zfill(4) for field in ("bun", "ji")
    )


def select_buildings(titles, top, key, errors):
    blank_dongs = defaultdict(set)
    excluded = {}
    eligible = {}
    for building in titles:
        pk = str(building.get("mgmBldrgstPk") or "")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", pk):
            continue
        if not compact(building.get("dongNm")):
            blank_dongs[parcel_identity(building)].add(pk)
        purpose = building.get("mainPurpsCdNm")
        if has_purpose(purpose, RESIDENTIAL_PURPOSES):
            excluded[pk] = dict(building_location(building), reason="residential_main_purpose",
                                main_purpose=purpose)
        elif has_purpose(purpose, ("근린생활", "판매")):
            eligible[pk] = building

    ranked = sorted((building for pk, building in eligible.items() if pk not in excluded),
                    key=lambda building: number(building.get("totArea")) or 0, reverse=True)
    selected = []
    for start in range(0, len(ranked), 15):
        candidates = []
        for building in ranked[start:start + 15]:
            pk = str(building["mgmBldrgstPk"])
            shared = not compact(building.get("dongNm")) and len(blank_dongs[parcel_identity(building)]) > 1
            candidate_errors = []
            try:
                params, collective, units = collect_units(building, key, candidate_errors, shared_blank_dong=shared)
            except AmbiguousDong:
                excluded[pk] = dict(building_location(building), reason="ambiguous_dong")
                continue
            finally:
                errors.extend(candidate_errors)
            if units:
                candidates.append((building, params, collective, units, candidate_errors, shared))

        candidates.sort(key=lambda candidate: len(candidate[3]), reverse=True)
        for building, params, collective, units, candidate_errors, shared in candidates:
            pk = str(building["mgmBldrgstPk"])
            previous_errors = len(candidate_errors)
            try:
                if collective:
                    floors = building_rows(building, "getBrFlrOulnInfo", params, key, candidate_errors,
                                           shared_blank_dong=shared)
                    areas = building_rows(building, "getBrExposPubuseAreaInfo", params, key, candidate_errors,
                                          shared_blank_dong=shared)
                    enrich_units(units, floors, areas)
            except AmbiguousDong:
                excluded[pk] = dict(building_location(building), reason="ambiguous_dong")
                continue
            finally:
                errors.extend(candidate_errors[previous_errors:])
            residential = sum(unit_has_purpose(unit, RESIDENTIAL_PURPOSES)
                              for unit in units if unit.get("floor_label") != ROOFTOP)
            measured = sum(unit.get("floor_label") != ROOFTOP for unit in units)
            if measured and residential * 2 >= measured:
                excluded[pk] = dict(building_location(building), reason="residential_unit_ratio_at_least_half",
                                    residential_units=residential, unit_count=measured)
                continue
            selected.append((building, units, candidate_errors))
            if len(selected) == top:
                return selected, list(excluded.values())
    return selected, list(excluded.values())


def save_building(candidate, key, output, fetched_at):
    building, units, errors = candidate
    try:
        pnu = make_pnu(building)
    except (KeyError, ValueError):
        report_error(errors, "storeListInPnu", "PNU 구성 불가")
        stores = []
    else:
        stores = request_rows(STORE_URL, key, {"key": pnu, "type": "json"}, errors, store=True)
    stores = [{field: row.get(field) for field in STORE_FIELDS} for row in stores]
    complete = not errors
    vacancy = analyze_vacancy(units, stores, complete=complete)
    floors = vacancy["floors"]
    counts = Counter(row["status"] for row in vacancy["units"])
    excluded = counts["excluded_non_commercial"]
    building_id = str(building["mgmBldrgstPk"])
    summary = {"mgmBldrgstPk": building_id, **building_location(building),
               "unit_count": len(units), **{status: counts[status] for status in STATUSES},
               "commercial_units": len(units) - excluded, "excluded_units": excluded,
               "est_vacant_units": sum(floor["est_vacant_units"] for floor in floors) if floors and complete else None,
               "vacant_floors": sum(floor["status"] == "vacant_candidate_floor" for floor in floors),
               "stores_total": vacancy["stores_total"], "stores_without_floor": vacancy["stores_without_floor"],
               "fetched_at": fetched_at, "sources": SOURCES, "errors": errors}
    for filename, data in (("building", dict(building, **summary)), ("units", units),
                           ("stores", stores), ("vacancy", vacancy)):
        write_json(output / building_id / f"{filename}.json", data, key)
    return summary


def archive_unselected_buildings(output, buildings):
    selected = {entry["mgmBldrgstPk"] for entry in buildings}
    archive = output / "_excluded"
    for path in output.iterdir():
        if (path.name in selected or path.is_symlink() or not path.is_dir()
                or not (path / "building.json").is_file()):
            continue
        archive.mkdir(exist_ok=True)
        destination = archive / path.name
        version = 1
        while destination.exists() or destination.is_symlink():
            destination = archive / f"{path.name}.{version}"
            version += 1
        path.rename(destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sigungu", default="41150")
    parser.add_argument("--bjdong", default="10900")
    parser.add_argument("--top", type=int, default=3)
    parser.add_argument("--out", type=Path, default=Path("data_raw/vacancy"))
    args = parser.parse_args()
    if args.top < 1:
        parser.error("--top은 1 이상이어야 합니다")
    params = {"sigunguCd": args.sigungu, "bjdongCd": args.bjdong, "_type": "json"}
    key = read_key()
    fetched_at = datetime.now(timezone(timedelta(hours=9))).isoformat()
    errors, candidates, excluded_buildings = [], [], []
    if not key:
        report_error(errors, "getBrTitleInfo", "DATA_GO_KR_KEY 없음")
    else:
        titles = request_rows(f"{LEDGER_URL}/getBrTitleInfo", key, params, errors)
        candidates, excluded_buildings = select_buildings(titles, args.top, key, errors)

    buildings = [save_building(candidate, key, args.out, fetched_at) for candidate in candidates]
    for entry in buildings:
        errors.extend(error for error in entry["errors"] if error not in errors)
    write_json(args.out / "index.json", {"fetched_at": fetched_at, "sources": SOURCES,
                                        "buildings": buildings, "excluded_buildings": excluded_buildings,
                                        "errors": errors}, key)
    archive_unselected_buildings(args.out, buildings)
    print("건물 | 상가 호실 | 제외 | 업소 | 층 미상 업소 | 추정 공실 최대 | 공실 후보 층")
    columns = ("commercial_units", "excluded_units", "stores_total", "stores_without_floor",
               "est_vacant_units", "vacant_floors")
    for entry in buildings:
        label = str(entry["name"] or entry["address"] or entry["mgmBldrgstPk"])
        for secret in {key, unquote(key)}:
            if secret:
                label = label.replace(secret, "***")
        print(label, *(entry[field] if entry[field] is not None else "산출 불가" for field in columns), sep=" | ")
    if not buildings:
        print("산출 불가")
    return int(bool(errors or not buildings))


if __name__ == "__main__":
    sys.exit(main())
