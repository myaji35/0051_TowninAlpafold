"""Offline, coordinate-based summaries of locally collected storefronts."""

from collections import Counter
from functools import lru_cache
import json
from math import asin, cos, degrees, isfinite, radians, sin, sqrt
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import Lock

DATA_ROOT = Path(__file__).resolve().parents[1] / "data_raw"
EARTH_M = 6_371_008.8
RADII = (300, 500)
# 원본 상가 자료에서 음식점이 숙박으로 잘못 분류된 레코드입니다.
INDUSTRY_CORRECTIONS = {"MA0106202504A0132374": ("음식", "미분류")}
LODGING_INDUSTRIES = {"숙박", "숙박업", "일반 숙박", "기타 숙박", "일반숙박업", "기타숙박업",
                      "호텔", "호텔업", "여관업", "휴양 콘도 운영업", "민박업"}


def _json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _coordinates(row):
    try:
        lat, lon = float(row["lat"]), float(row["lon"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if -90 <= lat <= 90 and -180 <= lon <= 180 and (lat, lon) != (0, 0):
        return lat, lon
    return None


def _stores(path):
    result = _json(path)
    rows = result.get("items") if isinstance(result, dict) else result
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, dict) and (point := _coordinates(row)):
                yield row, point


@lru_cache(maxsize=48)
def _load_stores(path, signature):
    return tuple(_stores(path))


def _distance(lat, lon, other_lat, other_lon):
    a = sin(radians(other_lat - lat) / 2) ** 2
    a += cos(radians(lat)) * cos(radians(other_lat)) * sin(radians(other_lon - lon) / 2) ** 2
    return 2 * EARTH_M * asin(sqrt(min(1, a)))


def _bounds(path):
    south, west, north, east = 90, 180, -90, -180
    for _, (lat, lon) in _stores(path):
        south, west, north, east = min(south, lat), min(west, lon), max(north, lat), max(east, lon)
    return [south, west, north, east] if south <= north else None


def _summary(matches, radius):
    large, medium = Counter(), Counter()
    lodging = []
    for distance, store in matches:
        category = store.get("indsLclsNm") or "미분류"
        industry = store.get("indsMclsNm") or "미분류"
        category, industry = INDUSTRY_CORRECTIONS.get(store.get("bizesId"), (category, industry))
        large[category] += 1
        medium[industry] += 1
        if category in ("숙박", "숙박업") or industry in LODGING_INDUSTRIES:
            lodging.append({"name": store.get("bizesNm") or "상호 미기재", "distance_m": round(distance, 1)})
    total = len(matches)

    def share(count):
        return round(100 * count / total, 1) if total else 0

    def top(counts):
        return [{"name": name, "count": count, "share_pct": share(count)}
                for name, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:5]]

    return {
        "radius_m": radius, "total": total, "large": top(large), "medium": top(medium),
        "food_share_pct": share(large["음식"] + large["음식점업"]),
        "retail_share_pct": share(large["소매"] + large["소매업"]),
        "lodging_count": len(lodging), "nearest_lodging": lodging[:5],
    }


class DistrictData:
    def __init__(self, root=DATA_ROOT):
        self.root = Path(root)
        self.cache = self.root / "feasibility/cache/district_index.json"
        self._index = None
        self._lock = Lock()

    def _files(self, *, refresh=False):
        # Cache file bounds, including empty coordinate-less building reports.
        # Reuse unchanged bounds after restart and parse only new or modified reports.
        with self._lock:
            if self._index is not None and not refresh:
                return self._index
            saved = _json(self.cache) if self._index is None else None
            previous = (dict(self._index) if self._index is not None else
                        saved.get("files", {}) if isinstance(saved, dict) and saved.get("version") == 1 else {})
            entries = {}
            for path in self.root.rglob("stores.json"):
                try:
                    stat = path.stat()
                except OSError:
                    continue
                relative = path.relative_to(self.root).as_posix()
                signature = [stat.st_mtime_ns, stat.st_size]
                old = previous.get(relative)
                entries[relative] = old if old and old["signature"] == signature else {
                    "signature": signature, "bounds": _bounds(path),
                }
            if entries != previous or not self.cache.exists():
                self._save(entries)
            self._index = sorted(entries.items(), key=lambda item: (
                -item[1]["signature"][0], item[0],
            ))
            return self._index

    def _save(self, entries):
        temporary = None
        try:
            self.cache.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.cache.parent, delete=False) as handle:
                temporary = Path(handle.name)
                json.dump({"version": 1, "files": entries}, handle, ensure_ascii=False)
            temporary.replace(self.cache)
        except OSError:
            if temporary:
                temporary.unlink(missing_ok=True)

    @lru_cache(maxsize=4)
    def _dong_names(self):
        rank = _json(self.root / "vacancy/priority/bjdong_population_rank.json") or {}
        return [(str(row["stdgCd"]), row["sggNm"], row["stdgNm"]) for row in rank.get("items", [])
                if row.get("stdgCd") and row.get("sggNm") and row.get("stdgNm")]

    def _collection_codes(self, pnu, lawd_cd, address):
        if re.fullmatch(r"[0-9]{19}", pnu or ""):
            return [pnu[:10]]
        if re.fullmatch(r"[0-9]{10}", lawd_cd or ""):
            return [lawd_cd]
        words = set((address or "").split())
        return sorted({code for code, district, dong in self._dong_names()
                       if set(district.split()) <= words and dong in words
                       and (not lawd_cd or code.startswith(lawd_cd))})

    def summarize(self, latitude, longitude, *, pnu=None, lawd_cd=None, address=None):
        missing = {"status": "uncollected", "message": "이 지역 상가 자료 미수집",
                   "collection_codes": [], "radii": []}
        if latitude is None or longitude is None or not all(map(isfinite, (latitude, longitude))):
            return {**missing, "status": "no_coordinates", "message": "물건 좌표를 먼저 확보해 주세요."}

        offset = RADII[-1] / EARTH_M
        lat_pad = degrees(offset)
        extreme = abs(latitude) + lat_pad
        lon_pad = lat_pad / cos(radians(extreme)) if extreme < 90 else 180
        matches = {}
        for relative, entry in self._files():
            if not entry["bounds"]:
                continue
            south, west, north, east = entry["bounds"]
            if north < latitude - lat_pad or south > latitude + lat_pad:
                continue
            if lon_pad < 180 and all(east < center - lon_pad or west > center + lon_pad
                                     for center in (longitude, longitude - 360, longitude + 360)):
                continue
            for row, (lat, lon) in _load_stores(self.root / relative, tuple(entry["signature"])):
                distance = _distance(latitude, longitude, lat, lon)
                if distance <= RADII[-1]:
                    key = row.get("bizesId") or (row.get("bizesNm"), row.get("indsSclsNm"), lat, lon,
                                               row.get("flrNo"), row.get("hoNo"))
                    matches.setdefault(key, (distance, row))
        if not matches:
            return {**missing, "collection_codes": self._collection_codes(pnu, lawd_cd, address)}
        ordered = sorted(matches.values(), key=lambda match: match[0])
        return {"status": "available", "radii": [
            _summary([(distance, row) for distance, row in ordered if distance <= radius], radius)
            for radius in RADII
        ]}


district_data = DistrictData()
