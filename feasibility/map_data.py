"""Offline public layers for the HappyBD nationwide map."""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import json
from pathlib import Path
import re
from statistics import median
from tempfile import NamedTemporaryFile
from threading import Lock

from .calc import whole_building_trades
from .district import INDUSTRY_CORRECTIONS, LODGING_INDUSTRIES, _coordinates, _json
from .fetch import _read_cache, _sigungu_codes, _trade_scope, property_trade_code

LODGING_LIMIT = 2000
KST = timezone(timedelta(hours=9))


@lru_cache(maxsize=1)
def _bounds():
    lines = Path(__file__).with_name("sigungu_map_bounds.tsv").read_text(encoding="utf-8").splitlines()
    return {code: list(map(float, coords)) for code, *coords in
            (line.split("\t") for line in lines if not line.startswith("#"))}


def parse_bbox(value):
    try:
        west, south, east, north = map(float, value.split(","))
    except (ValueError, AttributeError):
        raise ValueError("지도 범위를 경도,위도,경도,위도로 입력해 주세요.") from None
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        raise ValueError("지도 범위가 올바르지 않습니다.")
    return west, south, east, north


def property_location(site):
    point = _coordinates({"lat": site.get("latitude"), "lon": site.get("longitude")})
    if point is None:
        return None
    return {"lat": point[0], "lon": point[1], "address": site.get("address") or "",
            "code": property_trade_code(site.get("lawd_cd"), site.get("pnu"), site.get("address"))}


def _signature(path):
    try:
        stat = path.stat()
        return [stat.st_mtime_ns, stat.st_size]
    except OSError:
        return None


def _store_snapshot(path):
    data = _json(path)
    rows = data.get("items") if isinstance(data, dict) else data
    return (data if isinstance(data, dict) else {},
            rows if isinstance(rows, list) else None)


def _district_code(value, districts):
    value = str(value or "")[:5]
    if value.startswith("45") and "52" + value[2:] in districts:
        return "52" + value[2:]
    if value.startswith("42") and "51" + value[2:] in districts:
        return "51" + value[2:]
    return value if value in districts else None


def _store_code(row, fallback, districts):
    return (_district_code(row.get("signguCd") or row.get("ldongCd") or row.get("bldMngNo"), districts)
            or fallback or property_trade_code(None, None, row.get("lnoAdr") or row.get("rdnmAdr")))


def _is_lodging(row):
    large, medium = INDUSTRY_CORRECTIONS.get(row.get("bizesId"), (row.get("indsLclsNm"), row.get("indsMclsNm")))
    return large in ("숙박", "숙박업") or medium in LODGING_INDUSTRIES


@lru_cache(maxsize=128)
def _lodging_snapshot(path, signature):
    _, rows = _store_snapshot(path)
    return tuple((row.get("bizesId"), row.get("bizesNm") or "상호 미기재", point,
                  row.get("flrNo"), row.get("hoNo"))
                 for row in rows or () if isinstance(row, dict) and _is_lodging(row)
                 and (point := _coordinates(row)))


def _reference_date(value, signature):
    value = str(value or "")
    if re.fullmatch(r"\d{6}", value):
        return value[:4] + "-" + value[4:]
    if re.match(r"\d{4}-\d{2}-\d{2}", value):
        return value[:10]
    return datetime.fromtimestamp(signature[0] / 1e9, KST).date().isoformat()


def _add_point(totals, point):
    totals[0] += point[0]
    totals[1] += point[1]
    totals[2] += 1


def _center(totals, bounds):
    if totals and totals[2]:
        return totals[0] / totals[2], totals[1] / totals[2]
    if bounds:
        west, south, east, north = bounds
        return (south + north) / 2, (west + east) / 2
    return None, None


def _save_cache(path, data):
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(data, handle, ensure_ascii=False, separators=(",", ":"))
        temporary.replace(path)
    except OSError:
        if temporary:
            temporary.unlink(missing_ok=True)


class MapData:
    def __init__(self, district, cache):
        self.district = district
        self.cache = Path(cache)
        self.summary_path = self.cache / "map_summary.json"
        self.lodging_summary_path = self.cache / "lodging_by_dong.json"
        self.lock = Lock()
        self.cached = None

    def _store_files(self):
        return {relative: entry["signature"] for relative, entry in self.district._files(refresh=True)
                if relative.startswith("vacancy/") and "/_excluded/" not in relative}

    def summary(self):
        with self.lock:
            codes = _sigungu_codes()
            stores = self._store_files()
            trades = {}
            for code, _, _ in codes:
                identifier, operation = _trade_scope(code, 12)
                path = self.cache / f"{identifier}.json"
                if signature := _signature(path):
                    trades[code] = path, operation, signature
            inputs = {"stores": stores, "trades": {code: value[2] for code, value in trades.items()}}
            cached = self.cached or _json(self.summary_path)
            if isinstance(cached, dict) and cached.get("version") == 2 and cached.get("inputs") == inputs:
                self.cached = cached
                return cached["summary"]
            summary = self._aggregate(codes, stores, trades)
            self.cached = {"version": 2, "inputs": inputs, "summary": summary}
            _save_cache(self.summary_path, self.cached)
            return summary

    def _aggregate(self, codes, stores, trades):
        bounds_by_code = _bounds()
        districts = {code: {"code": code, "province": province, "district": district,
                            "trade_count": None,
                            "median_price_per_pyeong": None, "lodging_count": None,
                            "store_count": None, "trade_date": None, "store_date": None}
                     for code, province, district in codes}
        points = defaultdict(lambda: [0, 0, 0])
        for code, (path, operation, signature) in trades.items():
            cached = _read_cache(path).get(operation)
            if not isinstance(cached, dict) or cached.get("status") != "ok" or not isinstance(cached.get("trades"), list):
                continue
            rows = [row for row in cached["trades"] if isinstance(row, dict)]
            prices = [row["unit_price"] for row in whole_building_trades(rows)]
            for row in rows:
                if point := _coordinates(row):
                    _add_point(points[code], point)
            districts[code].update(trade_count=len(rows),
                                   median_price_per_pyeong=round(median(prices)) if prices else None,
                                   trade_date=_reference_date(cached.get("fetched_at"), signature))
        store_totals, lodging_dongs = self._store_totals(stores, districts)
        for code, totals in store_totals.items():
            store_points = totals["points"]
            points[code] = [left + right for left, right in zip(points[code], store_points)]
            districts[code].update(store_count=totals["store_count"], lodging_count=totals["lodging_count"],
                                   store_date=totals["store_date"])
        for code, entry in districts.items():
            bounds = bounds_by_code.get(code)
            lat, lon = _center(points.get(code), bounds)
            entry.update(bounds=[round(value, 4) for value in bounds] if bounds else None,
                         lat=round(lat, 4) if lat is not None else None,
                         lon=round(lon, 4) if lon is not None else None)
        return {"districts": list(districts.values()), "lodging_dongs": lodging_dongs}

    def _store_totals(self, stores, districts):
        # Trade refreshes can reuse these store-derived counts and centroids.
        cached = _json(self.lodging_summary_path)
        if (isinstance(cached, dict) and cached.get("version") == 1 and cached.get("inputs") == stores
                and isinstance(cached.get("districts"), dict) and isinstance(cached.get("lodging_dongs"), list)):
            return cached["districts"], cached["lodging_dongs"]

        totals = defaultdict(lambda: {"store_count": 0, "lodging_count": 0, "store_date": "", "points": [0, 0, 0]})
        seen = set()
        dongs = defaultdict(lambda: [0, 0, 0])
        for relative, signature in stores.items():
            metadata, rows = _store_snapshot(self.district.root / relative)
            if rows is None:
                continue
            fallback = _district_code(metadata.get("signguCd") or Path(relative).parent.name, districts)
            date = _reference_date(metadata.get("stdrYm"), signature)

            covered = {fallback} if fallback else set()
            for row in rows:
                if not isinstance(row, dict):
                    continue
                code = _store_code(row, fallback, districts)
                if code not in districts:
                    continue
                covered.add(code)
                identifier = row.get("bizesId")
                if identifier and identifier in seen:
                    continue
                point = _coordinates(row)
                key = identifier or (code, row.get("bizesNm"), row.get("indsSclsNm"),
                                     point, row.get("flrNo"), row.get("hoNo"))
                if key in seen:
                    continue
                seen.add(key)
                entry = totals[code]
                entry["store_count"] += 1
                if point:
                    _add_point(entry["points"], point)
                if _is_lodging(row):
                    entry["lodging_count"] += 1
                    if point and row.get("ldongNm"):
                        _add_point(dongs[code, row["ldongNm"]], point)
            for code in covered:
                totals[code]["store_date"] = max(totals[code]["store_date"], date)

        lodging_dongs = []
        for (code, name), dong_points in sorted(dongs.items()):
            lat, lon = _center(dong_points, None)
            lodging_dongs.append({"code": code, "name": name, "count": dong_points[2],
                                  "lat": round(lat, 4), "lon": round(lon, 4)})
        _save_cache(self.lodging_summary_path,
                    {"version": 1, "inputs": stores, "districts": totals, "lodging_dongs": lodging_dongs})
        return totals, lodging_dongs

    def lodging(self, bbox):
        west, south, east, north = bbox
        seen = set()
        points = []
        for relative, entry in self.district._files(refresh=True):
            if not relative.startswith("vacancy/") or "/_excluded/" in relative or not entry["bounds"]:
                continue
            file_south, file_west, file_north, file_east = entry["bounds"]
            if file_west > east or file_east < west or file_south > north or file_north < south:
                continue
            stores = _lodging_snapshot(self.district.root / relative, tuple(entry["signature"]))
            for identifier, name, (lat, lon), floor, unit in stores:
                if not (west <= lon <= east and south <= lat <= north):
                    continue
                key = identifier or (name, lat, lon, floor, unit)
                if key in seen:
                    continue
                if len(points) == LODGING_LIMIT:
                    return {"points": points, "truncated": True}
                seen.add(key)
                points.append({"name": name, "lat": lat, "lon": lon})
        return {"points": points, "truncated": False}
