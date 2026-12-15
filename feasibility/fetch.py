"""Public property lookups with offline replay and sanitized failures."""

import contextlib
import fcntl
import hashlib
import http.client
import json
import math
import os
import re
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

from .heights import designation_group, is_height_restriction

ROOT = Path(__file__).resolve().parents[1]
CACHE_DIR = ROOT / "data_raw" / "feasibility" / "cache"
VWORLD_FALLBACK = Path("/Volumes/E_SSD/02_GitHub.nosync/0031_LandCheck/.env")
VWORLD = "https://api.vworld.kr"
DATA = "https://apis.data.go.kr/1613000"
KST = timezone(timedelta(hours=9))
VWORLD_RETRY_DELAYS = (0.5, 1, 2, 3)
VWORLD_TEMPORARY_CODES = {
    "SYSTEM_ERROR", "TEMPORARY_ERROR", "UNKNOWN_ERROR", "INTERNAL_ERROR",
    "SERVER_ERROR", "REQUEST_TIMEOUT", "TIMEOUT", "SERVICE_UNAVAILABLE",
}
LAND_EXTRA_FIELDS = {
    "road_frontage": ("roadSideCodeNm", "roadSideTpCodeNm"),
    "topography_elevation": ("tpgrphHgCodeNm",),
    "topography_shape": ("tpgrphFrmCodeNm",),
    "land_use_status": ("ladUseSittnCodeNm", "landUseSittnCodeNm", "ladUseSittnNm"),
}
BUILDING_EXTRA_TEXT_FIELDS = {"structure": "strctCdNm", "building_name": "bldNm"}
BUILDING_EXTRA_MEASUREMENTS = {"height_m": "heit", "land_area_m2": "platArea"}
BUILDING_EXTRA_COUNTS = {
    "parking_indoor_self": "indrAutoUtcnt", "parking_indoor_mechanical": "indrMechUtcnt",
    "parking_outdoor_self": "oudrAutoUtcnt", "parking_outdoor_mechanical": "oudrMechUtcnt",
    "elevators_passenger": "rideUseElvtCnt", "elevators_emergency": "emgenUseElvtCnt",
}


class LookupError(ValueError):
    """A reason safe to display without including the provider response."""


def load_api_key(name):
    key = os.environ.get(name, "").strip()
    if key:
        return key
    files = [ROOT / ".env"]
    if name == "VWORLD_API_KEY":
        files.append(VWORLD_FALLBACK)
    for path in files:
        try:
            for raw in path.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if line.startswith(f"{name}="):
                    key = line.split("=", 1)[1].strip().strip("\"'")
                    if key:
                        return key
        except (OSError, UnicodeError):
            continue
    return None


def _read_cache(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_cache(path, operation, result):
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                             delete=False) as stream:
                temporary = Path(stream.name)
                json.dump({**_read_cache(path), operation: result}, stream, ensure_ascii=False)
            temporary.replace(path)
    except OSError:
        pass
    finally:
        if temporary is not None:
            with contextlib.suppress(OSError):
                temporary.unlink(missing_ok=True)


def _lookup(identifier, operation, source, key_name, fetch, refresh):
    path = CACHE_DIR / f"{identifier}.json"
    cached = _read_cache(path).get(operation)
    if not refresh and isinstance(cached, dict) and cached.get("status") == "ok" and not cached.get("unavailable"):
        return cached
    result = {"source": source, "fetched_at": datetime.now(KST).isoformat(), "reason": None}
    key = load_api_key(key_name)
    if not key:
        return {**result, "status": "missing_key", "reason": f"{key_name} 미설정"}
    try:
        values = fetch(key)
    except LookupError as error:
        return {**result, "status": "error", "reason": str(error)}
    except RuntimeError as error:
        return {**result, "status": "error", "reason": str(error)}
    except (OSError, ValueError, TypeError, AttributeError, KeyError, ET.ParseError, OverflowError):
        return {**result, "status": "error", "reason": "요청 또는 응답 해석 실패"}
    result.update(status="ok")
    result.update(values)
    if result["status"] == "ok":
        _write_cache(path, operation, result)
    return result


def _lookup_v2(identifier, operation, source, key_name, fetch, refresh, extra_fields, *, section=None):
    result = _lookup(identifier, f"{operation}:v2", source, key_name, fetch, refresh)
    if result["status"] == "ok":
        return result
    legacy = _read_cache(CACHE_DIR / f"{identifier}.json").get(operation)
    if not isinstance(legacy, dict) or legacy.get("status") != "ok":
        return result
    missing = dict.fromkeys(extra_fields)
    if section is None:
        return {**legacy, **missing}
    return {**legacy, section: {**(legacy.get(section) or {}), **missing}}


def _request(endpoint, **params):
    # Never log request URLs, response bodies or transport exceptions.
    url = f"{endpoint}?{urllib.parse.urlencode(params)}"
    try:
        with urllib.request.urlopen(url, timeout=15) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"HTTP {error.code}") from None
    except TimeoutError:
        raise RuntimeError("요청 시간 초과") from None
    except (OSError, http.client.HTTPException, EOFError) as error:
        if isinstance(error, urllib.error.URLError) and isinstance(error.reason, TimeoutError):
            raise RuntimeError("요청 시간 초과") from None
        raise RuntimeError("네트워크 응답 수신 실패") from None


def _vworld(path, key, **params):
    domain = os.environ.get("VWORLD_DOMAIN", "towninalpafold.158.247.235.31.nip.io")
    return json.loads(_request(f"{VWORLD}/{path}", key=key, format="json", domain=domain, **params))


def _number(value):
    if value in (None, ""):
        return None
    try:
        number = float(str(value).replace(",", "").strip())
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _integer(value):
    value = _number(value)
    return int(value) if value is not None and value.is_integer() else None


def _items(value):
    return [value] if isinstance(value, dict) else (value or [])


def _hash(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _identifier(value):
    return value if re.fullmatch(r"[0-9]{19}", value) else _hash(value)


def _pnu(value):
    if not re.fullmatch(r"[0-9]{10}[12][0-9]{8}", value):
        raise LookupError("유효한 PNU 미확보")
    return value


def _explicit_pnu(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key.lower() == "pnu" and re.fullmatch(r"[0-9]{19}", str(item)):
                return str(item)
        value = value.values()
    elif not isinstance(value, list):
        return None
    return next((pnu for item in value if (pnu := _explicit_pnu(item))), None)


def _parcel_details(response, parcel_lookup):
    refined = response.get("refined") or {}
    structure = refined.get("structure") or response.get("structure") or {}
    parcel = (refined.get("text" if parcel_lookup else "parcel") or "").strip() or None
    code = str(structure.get("level4LC") or "").strip()
    pnu = _explicit_pnu(response)
    lot = re.search(r"(?:^|\s)(산\s*)?(\d{1,4})(?:-(\d{1,4}))?\s*(?:번지)?$", parcel or "")
    if not pnu and lot and re.fullmatch(r"\d{10}", code):
        mountain, main, sub = lot.groups()
        pnu = f"{code}{2 if mountain else 1}{int(main):04}{int(sub or 0):04}"
    if pnu:
        code = pnu[:10]
        main, sub = int(pnu[11:15]), int(pnu[15:19])
        lot_text = f"{'산' if pnu[10] == '2' else ''}{main}" + (f"-{sub}" if sub else "")
    else:
        lot_text = lot[0].strip().removesuffix("번지").strip() if lot else None
    district = structure.get("level4L")
    if not district and parcel:
        district_match = re.search(r"\s(\S+(?:동|읍|면|리|가))\s+(?:산\s*)?\d", parcel)
        district = district_match[1] if district_match else None
    reason = None
    if pnu is None:
        reason = "지번 미확보 — PNU 산출 불가" if re.fullmatch(r"\d{10}", code) else "법정동코드 미확보 — PNU 산출 불가"
    return {"parcel_address": parcel, "lot": lot_text, "pnu": pnu,
            "lawd_cd": code if re.fullmatch(r"\d{10}", code) else None, "district_name": district, "reason": reason}


def resolve_address(addr, *, refresh=False):
    def fetch(key):
        for kind in ("PARCEL", "ROAD"):
            response = _vworld_lookup("req/address", key, (), service="address", request="getcoord",
                                      version="2.0", crs="epsg:4326", type=kind, address=addr,
                                      refine="true", simple="false")
            if response.get("status") != "OK":
                continue
            try:
                point = response["result"]["point"]
                x, y = _number(point["x"]), _number(point["y"])
                if x is None or y is None or not (-180 <= x <= 180 and -90 <= y <= 90):
                    continue
            except (ValueError, TypeError, AttributeError, KeyError):
                continue
            details = _parcel_details(response, kind == "PARCEL")
            if not details["pnu"] or not details["parcel_address"]:
                try:
                    reverse = _vworld_lookup("req/address", key, (), service="address", request="getaddress",
                                             version="2.0", crs="epsg:4326", type="PARCEL", point=f"{x},{y}",
                                             simple="false")
                    for item in _items(reverse.get("result")):
                        if str(item.get("type", "parcel")).lower() != "parcel" or not (item.get("text") or "").strip():
                            continue
                        reverse_details = _parcel_details({"refined": item, **item}, True)
                        details.update({field: value for field, value in reverse_details.items() if value})
                        if details["pnu"]:
                            details["reason"] = None
                            break
                except LookupError as error:
                    return {**details, "x": x, "y": y, "status": "error", "reason": str(error)}
                except (ValueError, TypeError, AttributeError, KeyError):
                    pass
            return {**details, "x": x, "y": y}
        raise LookupError("지번·도로명 주소 조회 실패")

    return _lookup(_hash(addr.strip()), "address:v2", "브이월드 주소", "VWORLD_API_KEY", fetch, refresh)


def _vworld_block(payload, containers):
    if not isinstance(payload, dict):
        raise LookupError("브이월드 응답 형식 오류")
    if ("error" in payload or str(payload.get("status", "")).strip().upper() == "ERROR"
            or any(payload.get(name) not in (None, "", 0, "0", "00") for name in ("resultCode", "errorCode"))
            or "field" in payload):
        return payload
    for name in (*containers, "fields", "response"):
        if isinstance(payload.get(name), dict):
            return payload[name]
    blocks = [value for value in payload.values() if isinstance(value, dict)]
    if len(blocks) == 1:
        return blocks[0]
    if "resultCode" in payload:
        return payload
    raise LookupError("브이월드 응답 항목 미확보")


def _vworld_lookup(path, key, containers, **params):
    delays = VWORLD_RETRY_DELAYS
    for attempt in range(len(delays) + 1):
        if attempt:
            time.sleep(delays[attempt - 1])
        try:
            payload = _vworld(path, key, **params)
        except RuntimeError as error:
            reason = str(error)  # _request has already removed the URL and credentials.
            if reason not in ("요청 시간 초과", "HTTP 408") and not re.fullmatch(r"HTTP 5\d{2}", reason):
                raise LookupError(f"브이월드 요청 실패({reason})") from None
            detail = reason
            continue
        except (json.JSONDecodeError, UnicodeError):
            raise LookupError("브이월드 응답 해석 실패") from None
        block = _vworld_block(payload, containers)
        error = block.get("error")
        has_error = error is not None or str(block.get("status", "")).strip().upper() == "ERROR"
        error_code = (error.get("code") or error.get("resultCode") or error.get("errorCode")
                      if isinstance(error, dict) else error)
        code = str(error_code or block.get("errorCode") or block.get("resultCode")
                   or (block.get("code") if has_error else "") or "").strip().upper()
        if code in ("", "0", "00") and not has_error:
            return block
        if code == "INCORRECT_KEY":
            raise LookupError(f"브이월드 인증 실패({code})")
        if code not in VWORLD_TEMPORARY_CODES:
            if key.upper() not in code and re.fullmatch(r"[A-Z0-9_]{1,64}", code):
                raise LookupError(f"브이월드 응답 오류({code})")
            raise LookupError("브이월드 응답 오류")
        detail = code
    raise LookupError(f"브이월드 일시 오류({detail}, {len(delays) + 1}회 재시도)")


def _vworld_page(endpoint, key, pnu, page, containers):
    return _vworld_lookup(f"ned/data/{endpoint}", key, containers, pnu=pnu, numOfRows=100, pageNo=page)


def _vworld_rows(endpoint, key, pnu, *containers):
    pnu = _pnu(pnu)
    rows = []
    page = 1
    while True:
        block = _vworld_page(endpoint, key, pnu, page, containers)
        fields = block.get("fields")
        batch = _items(fields.get("field") if isinstance(fields, dict) else block.get("field"))
        rows.extend(batch)
        total = _integer(block.get("totalCount"))
        if total is None or len(rows) >= total:
            return rows
        if not batch:
            raise LookupError("브이월드 페이지 항목 누락")
        page += 1


def land_characteristics(pnu, *, refresh=False):
    def fetch(key):
        rows = _vworld_rows("getLandCharacteristics", key, pnu, "landCharacteristicss", "landCharacteristics")
        if not rows:
            raise LookupError("토지특성 항목 없음")
        latest = max(rows, key=lambda row: (_integer(row.get("stdrYear")) or 0,
                                           _integer(row.get("stdrMt")) or 0))
        extra = {name: next((latest[field] for field in fields if latest.get(field) not in (None, "")), None)
                 for name, fields in LAND_EXTRA_FIELDS.items()}
        return {"area_m2": _number(latest.get("lndpclAr")), "land_category": latest.get("lndcgrCodeNm"),
                "official_price_per_m2": _number(latest.get("pblntfPclnd")),
                "year": _integer(latest.get("stdrYear")),
                "zoning": latest.get("prposArea1Nm") or latest.get("prposArea2Nm"), **extra}

    return _lookup_v2(_identifier(pnu), "land", "브이월드 토지특성", "VWORLD_API_KEY", fetch, refresh,
                      LAND_EXTRA_FIELDS)


def land_use(pnu, *, refresh=False):
    def fetch(key):
        rows = _vworld_rows("getLandUseAttr", key, pnu, "landUses", "landUseAttrs")
        zones, districts, plans = [], [], []
        groups = {"지구단위계획": plans, "용도지역": zones, "용도지구·기타": districts}
        designations = []
        for row in rows:
            name = row.get("prposAreaDstrcCodeNm") or row.get("prposAreaDstrcNm")
            if not name:
                continue
            designations.append({"name": name, "conflict": row.get("cnflcAtNm")})
            group = groups[designation_group(name)]
            if name not in group:
                group.append(name)
        return {"zoning": zones, "districts": districts, "district_plan": plans,
                "has_district_plan": bool(plans), "designations": designations}

    result = _lookup(_identifier(pnu), "land_use:v2", "브이월드 토지이용계획", "VWORLD_API_KEY", fetch, refresh)
    # Older v2 caches grouped height restrictions with zoning.
    zones = result.get("zoning") or []
    restrictions = [name for name in zones if is_height_restriction(name)]
    if restrictions:
        result["zoning"] = [name for name in zones if name not in restrictions]
        result["districts"] = list(dict.fromkeys([*result.get("districts", []), *restrictions]))
    return result


def _gov_error(code, message, key):
    def redact(value):
        text = str(value or "")
        decoded = urllib.parse.unquote(key)
        variants = {key, decoded, urllib.parse.quote(decoded, safe=""), urllib.parse.quote_plus(decoded)}
        for secret in sorted(variants - {""}, key=len, reverse=True):
            text = text.replace(secret, "[마스킹]")
        text = re.sub(r"(?i)\b(?:serviceKey|key)\s*=\s*[^\s&]+", "키=[마스킹]", text)
        return " ".join(text.split())

    detail = " ".join(filter(None, (redact(code), redact(message))))
    return LookupError(f"공공데이터포털 응답 오류({detail})" if detail else "공공데이터포털 응답 오류")


def _gov_items(endpoint, key, **params):
    page = 1
    count = 0
    while True:
        raw = _request(f"{DATA}/{endpoint}", serviceKey=urllib.parse.unquote(key), numOfRows=1000,
                       pageNo=page, **params)
        if raw.lstrip().startswith((b"{", b"\xef\xbb\xbf{")):
            response = json.loads(raw)["response"]
            header = response.get("header") or {}
            code = str(header.get("resultCode", "")).strip()
            message = header.get("resultMsg")
            body = response.get("body") or {}
            items = body.get("items") or {}
            batch = _items(items.get("item")) if isinstance(items, dict) else []
            batch = [{name: value.strip() if isinstance(value, str) else value for name, value in item.items()}
                     for item in batch]
            total = _integer(body.get("totalCount"))
        else:
            root = ET.fromstring(raw)
            code = (root.findtext("./header/resultCode") or root.findtext("./cmmMsgHeader/returnReasonCode") or "").strip()
            message = root.findtext("./header/resultMsg") or root.findtext("./cmmMsgHeader/returnAuthMsg")
            batch = [{child.tag: (child.text or "").strip() for child in item}
                     for item in root.findall("./body/items/item")]
            total = _integer(root.findtext("./body/totalCount"))
        if code not in ("00", "000", "0"):
            raise _gov_error(code, message, key)
        yield from batch
        count += len(batch)
        if not batch or (count >= total if total is not None else len(batch) < 1000):
            return
        page += 1


def building_register(pnu, *, refresh=False):
    def fetch(key):
        code = _pnu(pnu)
        params = {"sigunguCd": code[:5], "bjdongCd": code[5:10], "platGbCd": str(int(code[10]) - 1),
                  "bun": code[11:15], "ji": code[15:19], "_type": "json"}
        base = "BldRgstHubService"
        responses, unavailable = {}, {}
        for field, method, label in (("title", "getBrTitleInfo", "표제부"), ("floors", "getBrFlrOulnInfo", "층별개요")):
            try:
                responses[field] = list(_gov_items(f"{base}/{method}", key, **params))
            except (LookupError, RuntimeError) as error:
                unavailable[field] = f"{label}: {error}"
                responses[field] = []
            except (ValueError, TypeError, AttributeError, KeyError, ET.ParseError):
                unavailable[field] = f"{label}: 응답 해석 실패"
                responses[field] = []
            if not responses[field]:
                unavailable.setdefault(field, f"{label} 항목 미확보")
        titles, floors = responses["title"], responses["floors"]
        if not titles and not floors:
            raise LookupError(" / ".join(unavailable.values()))
        title = titles[0] if titles else {}
        title_fields = {"total_area_m2": "totArea", "coverage_pct": "bcRat", "far_pct": "vlRat",
                        "footprint_m2": "archArea"}
        title_values = {name: _number(title.get(field)) for name, field in title_fields.items()}
        title_values.update(main_use=title.get("mainPurpsCdNm"), approval_date=title.get("useAprDay"),
                            above_floors=_integer(title.get("grndFlrCnt")),
                            below_floors=_integer(title.get("ugrndFlrCnt")))
        title_values.update({name: title.get(field) or None for name, field in BUILDING_EXTRA_TEXT_FIELDS.items()})
        violation = title.get("violBldYn") or title.get("violBldYnNm")
        if violation not in (None, ""):
            title_values["violation"] = {"Y": "위반건축물", "N": "위반 표시 없음"}.get(str(violation), violation)
        title_values["structure"] = title_values["structure"] or title.get("etcStrct") or None
        title_values.update({name: _number(title.get(field)) for name, field in BUILDING_EXTRA_MEASUREMENTS.items()})
        title_values.update({name: _integer(title.get(field)) for name, field in BUILDING_EXTRA_COUNTS.items()})
        grouped = {}
        # Prefer the selected building when the provider supplies building identifiers.
        for row in floors:
            if any(title.get(key) and row.get(key) and title[key] != row[key] for key in ("bldNm", "dongNm")):
                continue
            area = _number(row.get("area"))
            floor_no = _integer(row.get("flrNo"))
            level = "below" if str(row.get("flrGbCd")) == "10" or (
                row.get("flrGbCdNm") or "").startswith("지하") or (floor_no is not None and floor_no < 0) else "above"
            name = row.get("flrNoNm") or (f"{'지하 ' if level == 'below' else ''}{abs(floor_no)}층"
                                          if floor_no is not None else None)
            use = row.get("mainPurpsCdNm") or row.get("etcPurps")
            if name and area is not None and area >= 0:
                entry = grouped.setdefault((level, name), {"name": name, "level": level, "area_m2": 0, "uses": []})
                entry["area_m2"] += area
                if use and use not in entry["uses"]:
                    entry["uses"].append(use)
        for floor in grouped.values():
            floor["use"] = " / ".join(floor.pop("uses")) or "미확보"
        status = {}
        if unavailable:
            status = {"status": "partial" if titles else "error", "reason": " / ".join(unavailable.values())}
        return {"title": title_values, "floors": list(grouped.values()), "unavailable": unavailable, **status}

    return _lookup_v2(_identifier(pnu), "building", "국토교통부 건축HUB", "DATA_GO_KR_KEY", fetch, refresh,
                      (*BUILDING_EXTRA_TEXT_FIELDS, *BUILDING_EXTRA_MEASUREMENTS, *BUILDING_EXTRA_COUNTS),
                      section="title")


@lru_cache(maxsize=1)
def _sigungu_codes():
    # 시군구와 시도는 법정동 인구 순위 자료의 stdgCd, ctpvNm, sggNm에서 추출했습니다.
    table = Path(__file__).with_name("sigungu_codes.tsv")
    return [line.split("\t") for line in table.read_text(encoding="utf-8").splitlines()]


_PROVINCE_ALIASES = {
    "서울": "서울특별시", "서울시": "서울특별시",
    "강원": "강원특별자치도", "강원도": "강원특별자치도",
    "전북": "전북특별자치도", "전북도": "전북특별자치도",
    "전라북": "전북특별자치도", "전라북도": "전북특별자치도",
    "제주": "제주특별자치도", "제주도": "제주특별자치도",
    "세종": "세종특별자치시", "세종시": "세종특별자치시",
    **{alias: city + "광역시" for city in ("부산", "대구", "인천", "광주", "대전", "울산")
       for alias in (city, city + "시")},
    **{name: name + "도" for name in ("경기", "충청북", "충청남", "전라남", "경상북", "경상남")},
    **{alias: province for short, province in (
        ("충북", "충청북도"), ("충남", "충청남도"), ("전남", "전라남도"),
        ("경북", "경상북도"), ("경남", "경상남도"),
    ) for alias in (short, short + "도")},
}


def property_trade_code(lawd_cd, pnu, address):
    for value, pattern in ((lawd_cd, r"[0-9]{5}(?:[0-9]{5})?"), (pnu, r"[0-9]{19}")):
        if re.fullmatch(pattern, str(value or "")):
            return str(value)[:5]

    words = (address or "").replace(",", " ").split()
    region = _PROVINCE_ALIASES.get(words[0], words[0]) if words else ""
    # 세종은 별도 시군구 명칭 없이 주소에 시도만 표기합니다.
    if region == "세종특별자치시":
        return "36110"
    matches = []
    for code, province, district in _sigungu_codes():
        parts = district.split()
        if not parts:
            continue
        for i, word in enumerate(words):
            if word != parts[-1]:
                continue
            full_name = words[max(0, i + 1 - len(parts)):i + 1] == parts
            matches.append(((province == region, len(parts) if full_name else 0), code))
    if matches:
        best = max(score for score, _ in matches)
        codes = {code for score, code in matches if score == best}
        if len(codes) == 1:
            return codes.pop()
    return None


def _trade_scope(lawd_cd, months, district_name=None):
    return _hash(f"{lawd_cd}|{district_name or ''}"), f"trades:{months}"


def cached_trade_prices(lawd_cd, months=12):
    identifier, operation = _trade_scope(lawd_cd, months)
    cached = _read_cache(CACHE_DIR / f"{identifier}.json").get(operation)
    if isinstance(cached, dict) and cached.get("status") == "ok" and isinstance(cached.get("trades"), list):
        return cached
    return None


def trade_prices(lawd_cd, months=12, *, district_name=None, refresh=False):
    """Query a district code or filter city-wide results to a named legal dong."""
    today = datetime.now(KST).date()
    month_index = today.year * 12 + today.month - 1

    def fetch(key):
        if not re.fullmatch(r"[0-9]{5}(?:[0-9]{5})?", lawd_cd) or type(months) is not int or not 1 <= months <= 120:
            raise LookupError("유효한 지역코드 또는 조회기간 미확보")
        trades = []
        unresolved_district = False
        for index in range(month_index, month_index - months, -1):
            year, month = divmod(index, 12)
            endpoint = "RTMSDataSvcNrgTrade/getRTMSDataSvcNrgTrade"
            for row in _gov_items(endpoint, key, LAWD_CD=lawd_cd[:5], DEAL_YMD=f"{year}{month + 1:02}"):
                name = (row.get("umdNm") or row.get("법정동") or "").strip()
                code = str(row.get("umdCd") or row.get("bjdongCd") or row.get("법정동코드") or "").strip()
                if len(lawd_cd) == 10:
                    if not code and not district_name:
                        unresolved_district = True
                    matches = code == lawd_cd or (len(code) == 5 and code == lawd_cd[5:])
                    if not matches and not (not code and district_name and name == district_name):
                        continue
                if str(row.get("cdealDay") or "").strip() not in ("", "-"):
                    continue
                amount = _number(row.get("dealAmount") or row.get("거래금액"))
                try:
                    deal_date = date(int(row.get("dealYear") or row.get("년")),
                                     int(row.get("dealMonth") or row.get("월")),
                                     int(row.get("dealDay") or row.get("일"))).isoformat()
                except (TypeError, ValueError):
                    continue
                if amount is not None:
                    trades.append({"date": deal_date, "amount": round(amount * 10_000), "district_name": name,
                                   "land_area_m2": _number(row.get("plottageAr") or row.get("landArea")
                                                           or row.get("대지면적")),
                                   "building_area_m2": _number(row.get("buildingAr") or row.get("buildingArea")
                                                               or row.get("건물면적") or row.get("전용면적")),
                                   "use": row.get("buildingUse") or row.get("buildingUsage") or row.get("건물주용도")})
        if unresolved_district:
            raise LookupError("실거래 조회에 법정동 명칭 필요")
        return {"trades": sorted(trades, key=lambda row: row["date"], reverse=True)}

    identifier, operation = _trade_scope(lawd_cd, months, district_name)
    return _lookup(identifier, operation, "국토교통부 상업업무용 실거래가",
                   "DATA_GO_KR_KEY", fetch, refresh)
