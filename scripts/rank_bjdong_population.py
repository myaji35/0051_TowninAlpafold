#!/usr/bin/env python3
"""법정동별 주민등록 인구 순위를 수집한다."""

import argparse
import json
import re
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from http.client import HTTPException
from itertools import count
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from time import sleep
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

if __package__:
    from .fetch_vacancy import ROOT, mask_url, read_key
else:
    from fetch_vacancy import ROOT, mask_url, read_key


POPULATION_URL = "https://apis.data.go.kr/1741000/stdgPpltnHhStus/selectStdgPpltnHhStus"
CODE_URL = "https://apis.data.go.kr/1741000/StanReginCd/getStanReginCdList"
PRIORITY_DIR = ROOT / "data_raw/vacancy/priority"
SIDO_PREFIXES = "11 26 27 28 29 30 31 36 41 43 44 46 47 48 50 51 52".split()
SEJONG_SIDO = "3600000000"
SEJONG = "3611000000"
PARTIAL_SCHEMA = 2


class ApiError(Exception):
    pass


def region_code(value):
    code = str(value)
    if re.fullmatch(r"[0-9]{10}", code) is None:
        raise ValueError("법정동 코드 형식 오류")
    return code


def is_dong(code):
    return code[5:8] != "000" and code.endswith("00")


def population_page(payload):
    response = payload["Response"]
    head = response["head"]
    code = str(head["resultCode"])
    if code == "3":
        return 0, []
    if code != "0":
        raise ApiError("인구 API 결과 오류")
    items = response["items"]
    rows = (items.get("item") or []) if isinstance(items, dict) else items
    return checked_page(head["totalCount"], rows)


def code_page(payload):
    no_data = {"INFO-200", "INFO-3"}
    if "StanReginCd" not in payload and payload.get("RESULT", {}).get("resultCode") in no_data:
        return 0, []
    sections = payload["StanReginCd"]
    head = {key: value for entry in sections[0]["head"] for key, value in entry.items()}
    code = head["RESULT"]["resultCode"]
    if code in no_data:
        return 0, []
    if code != "INFO-0":
        raise ApiError("법정동코드 API 결과 오류")
    rows = sections[1]["row"] if len(sections) > 1 else []
    return checked_page(head["totalCount"], rows)


def checked_page(total, rows):
    total = int(total)
    if isinstance(rows, dict):
        rows = [rows]
    if rows == "":
        rows = []
    if (not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows)
            or total < len(rows) or (total > 0 and not rows)):
        raise ValueError("페이지 형식 오류")
    return total, rows


class PopulationAPI:
    def __init__(self, key, ym):
        self.key = key
        self.ym = ym
        self.calls = 0
        self.lock = Lock()

    def fetch_page(self, endpoint, params, parse):
        url = f"{endpoint}?{urlencode(params)}&serviceKey={self.key}"
        for attempt in range(3):
            with self.lock:
                self.calls += 1
            try:
                with urlopen(url, timeout=60) as response:
                    return parse(json.load(response))
            except HTTPError as exc:
                reason = f"HTTP {exc.code}"
                exc.close()
            except (OSError, HTTPException):
                reason = "네트워크 요청 실패"
            except ApiError as exc:
                reason = str(exc)
            except (ValueError, KeyError, IndexError, TypeError, AttributeError):
                reason = "응답 형식 오류"
            if attempt < 2:
                sleep(2 ** attempt)
        raise ApiError(f"{reason} ({mask_url(url)})")

    def fetch_rows(self, endpoint, params, parse):
        rows = []
        for page in count(1):
            total, batch = self.fetch_page(
                endpoint, dict(params, numOfRows=1000, pageNo=page), parse
            )
            if not batch and rows:
                raise ApiError("페이지 조회 중 데이터가 끊겼습니다")
            rows.extend(batch)
            if len(rows) >= total:
                return rows

    def population(self, code, level):
        params = {"lv": level, "srchFrYm": self.ym, "srchToYm": self.ym,
                  "regSeCd": 1, "type": "JSON"}
        if code is not None:
            params["stdgCd"] = code
        return self.fetch_rows(POPULATION_URL, params, population_page)

    def registered_dongs(self, district, address):
        rows = self.fetch_rows(
            CODE_URL, {"type": "json", "locatadd_nm": address}, code_page
        )
        return sorted({
            code for row in rows
            if is_dong(code := region_code(row["region_cd"])) and in_district(code, district)
        })


def in_district(code, district):
    return code[:5] == district[:5]


def discover_sidos(api, errors):
    for query in (None, "0000000000"):
        try:
            sidos = {
                (SEJONG_SIDO if code == SEJONG else code):
                    row.get("ctpvNm") or row.get("stdgNm") or ""
                for row in api.population(query, 1)
                if ((code := region_code(row["stdgCd"])) == SEJONG
                    or (code.endswith("00000000") and code != "0000000000"))
            }
        except (ApiError, ValueError, KeyError) as exc:
            errors.append({"lv": 1, "stdgCd": query, "reason": safe_reason(exc)})
            continue
        if sidos:
            return sidos, "api_lv1"
    return {prefix + "00000000": "" for prefix in SIDO_PREFIXES}, "fallback_codes"


def district_targets(api, sido, sido_name):
    if sido == SEJONG_SIDO:
        return {SEJONG: (sido_name or "세종특별자치시", [])}
    districts = {}
    hints = defaultdict(list)
    for row in api.population(sido, 2):
        code = region_code(row["stdgCd"])
        if code[:2] != sido[:2]:
            continue
        if is_dong(code):
            hints[code[:5] + "00000"].append(code)
        elif code != sido and code.endswith("00000"):
            province = row.get("ctpvNm") or sido_name
            name = row.get("stdgNm") or row.get("sggNm") or ""
            address = " ".join(part for part in (province, name) if part)
            districts[code] = (row.get("sggNm") or "", address)
    names = {name for name, _ in districts.values() if name}
    return {code: (address, sorted(set(hints[code])))
            for code, (name, address) in districts.items()
            if not name or not any(other.startswith(name + " ") for other in names)}


def normalize_dong(row, district, ym):
    code = region_code(row["stdgCd"])
    if code[5:8] == "000" or not in_district(code, district):
        return None
    if str(row.get("statsYm", ym)) != ym:
        raise ValueError("통계월 불일치")
    population = int(row["totNmprCnt"])
    households = int(row["hhCnt"])
    if min(population, households) < 0:
        raise ValueError("인구 또는 세대수 범위 오류")
    name = row["stdgNm"]
    sgg_name = row.get("sggNm", "") if district == SEJONG else row["sggNm"]
    kind = "dong" if is_dong(code) and not name.endswith(("읍", "면")) else "eupmyeon"
    return {"stdgCd": code, "ctpvNm": row["ctpvNm"], "sggNm": sgg_name,
            "stdgNm": name, "population": population, "households": households,
            "kind": kind}


def fetch_district(api, district, address, hints):
    def lookup(code):
        skipped = 0
        direct = {}
        aggregated = {}
        aggregated_li_codes = set()
        for row in api.population(code, 3):
            row_code = region_code(row["stdgCd"])
            if row_code[5:8] == "000" or not in_district(row_code, district):
                continue
            if any(row[field] == "" for field in ("totNmprCnt", "hhCnt")):
                skipped += 1
                continue
            item = normalize_dong(row, district, api.ym)
            if is_dong(row_code):
                direct.setdefault(row_code, item)
                continue
            if row_code in aggregated_li_codes:
                continue
            aggregated_li_codes.add(row_code)
            parent = row_code[:8] + "00"
            if parent not in aggregated:
                aggregated[parent] = dict(item, stdgCd=parent, li_count=0,
                                          population=0, households=0)
            group = aggregated[parent]
            group["population"] += item["population"]
            group["households"] += item["households"]
            group["li_count"] += 1
        for parent, item in aggregated.items():
            if parent in direct:
                direct[parent]["kind"] = "eupmyeon"
            else:
                direct[parent] = item
        return list(direct.values()), skipped

    rows, skipped = lookup(district)
    for code in hints:
        if rows:
            break
        rows, skipped = lookup(code)
    if rows:
        return rows, skipped
    tried = set(hints)
    for code in api.registered_dongs(district, address):
        if code not in tried:
            rows, skipped = lookup(code)
            if rows:
                return rows, skipped
    return [], 0


def write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                delete=False) as stream:
            temp_path = Path(stream.name)
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        temp_path.replace(path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def cached_rows(path, district, ym):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if (data["schema"] != PARTIAL_SCHEMA or data["stats_ym"] != ym
                or data["stdgCd"] != district):
            return None
        rows = data["items"]
        skipped = data["skipped_empty_numeric"]
        if not isinstance(rows, list) or type(skipped) is not int or skipped < 0:
            return None
        normalized = []
        for row in rows:
            if not is_dong(region_code(row["stdgCd"])) or row["kind"] not in ("dong", "eupmyeon"):
                return None
            item = normalize_dong(dict(row, totNmprCnt=row["population"], hhCnt=row["households"]),
                                  district, ym)
            if item is None:
                return None
            item["kind"] = row["kind"]
            if "li_count" in row:
                li_count = row["li_count"]
                if item["kind"] != "eupmyeon" or type(li_count) is not int or li_count < 1:
                    return None
                item["li_count"] = li_count
            normalized.append(item)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return normalized, skipped


def collect_district(api, partial_dir, code, address, hints):
    path = partial_dir / f"{code}.json"
    cached = cached_rows(path, code, api.ym)
    if cached is not None:
        return cached
    rows, skipped = fetch_district(api, code, address, hints)
    write_json(path, {"schema": PARTIAL_SCHEMA, "stats_ym": api.ym, "stdgCd": code,
                      "items": rows, "skipped_empty_numeric": skipped})
    return rows, skipped


def rank_rows(rows):
    unique = {}
    for item in rows:
        unique.setdefault(item["stdgCd"], item)
    ordered = sorted(unique.values(), key=lambda item: (-item["population"], item["stdgCd"]))
    total = sum(item["population"] for item in ordered)
    top_count = (3 * len(ordered) + 9) // 10
    cumulative = 0
    ranked = []
    for rank, item in enumerate(ordered, 1):
        cumulative += item["population"]
        ranked.append(dict(item, rank=rank, cum_ratio=cumulative / total if total else 0.0,
                           top30=rank <= top_count))
    return {"total_population": total, "count": len(ranked), "top30_count": top_count,
            "items": ranked}


def safe_reason(exc):
    if isinstance(exc, ApiError):
        return str(exc)
    if isinstance(exc, OSError):
        return "부분 저장 파일 처리 실패"
    return "응답 데이터 형식 오류"


def collect(api, partial_dir, limit_sido=None, workers=4):
    errors = []
    sidos, source = discover_sidos(api, errors)
    if limit_sido is not None:
        sidos = {code: sidos.get(code, "") for code in limit_sido}
    targets = {}
    rows = []
    with ThreadPoolExecutor(max_workers=workers) as executor:
        province_jobs = {
            code: executor.submit(district_targets, api, code, name)
            for code, name in sorted(sidos.items())
        }
        for code, job in province_jobs.items():
            try:
                targets.update(job.result())
            except (ApiError, KeyError, TypeError, ValueError) as exc:
                errors.append({"lv": 2, "stdgCd": code, "reason": safe_reason(exc)})
        district_jobs = {
            code: executor.submit(collect_district, api, partial_dir, code, address, hints)
            for code, (address, hints) in sorted(targets.items())
        }
        for code, job in district_jobs.items():
            try:
                items, skipped = job.result()
                rows.extend(items)
                if skipped:
                    errors.append({"lv": 3, "stdgCd": code,
                                   "reason": f"숫자 필드가 빈 행 {skipped}개 건너뜀"})
            except (ApiError, OSError, KeyError, TypeError, ValueError) as exc:
                errors.append({"lv": 3, "stdgCd": code, "reason": safe_reason(exc)})
    return {"generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "stats_ym": api.ym, "source": source, "api_calls": api.calls,
            **rank_rows(rows), "errors": errors}


def default_ym(today=None):
    today = today or date.today()
    year, month = divmod(today.year * 12 + today.month - 3, 12)
    return f"{year:04d}{month + 1:02d}"


def parse_sido(values):
    codes = set()
    for value in values:
        for code in value.split(","):
            if not re.fullmatch(r"[0-9]{2}(?:00000000)?", code) or code[:2] == "00":
                raise ValueError("시도 코드는 두 자리 또는 열 자리여야 합니다")
            codes.add(code[:2] + "00000000")
    return codes


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ym", default=default_ym())
    parser.add_argument("--limit-sido", nargs="+", metavar="CODE")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--out", type=Path, default=PRIORITY_DIR / "bjdong_population_rank.json")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[0-9]{4}(0[1-9]|1[0-2])", args.ym) or args.ym[:4] == "0000":
        parser.error("--ym은 YYYYMM 형식이어야 합니다")
    if args.workers < 1:
        parser.error("--workers는 1 이상이어야 합니다")
    try:
        limit_sido = parse_sido(args.limit_sido) if args.limit_sido is not None else None
    except ValueError as exc:
        parser.error(str(exc))
    key = read_key()
    if not key:
        parser.error("DATA_GO_KR_KEY가 필요합니다")
    result = collect(PopulationAPI(key, args.ym), PRIORITY_DIR / "_partial",
                     limit_sido, args.workers)
    write_json(args.out, result)
    print(f"{result['count']}개 법정동, API {result['api_calls']}회, 오류 {len(result['errors'])}건",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
