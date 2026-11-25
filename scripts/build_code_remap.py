"""인구 순위표의 법정동 코드를 현행 법정동 코드에 대응시킨다."""

import json
from functools import lru_cache

if __package__:
    from .rank_bjdong_population import CODE_URL, ApiError, PopulationAPI, code_page, region_code
else:
    from rank_bjdong_population import CODE_URL, ApiError, PopulationAPI, code_page, region_code


INCHEON_SUCCESSOR_DISTRICTS = {
    "28110": {"28125", "28155"},
    "28140": {"28125", "28155"},
    "28260": {"28275", "28290"},
}
HWASEONG_SUCCESSOR_DISTRICTS = {"41591", "41593", "41595", "41597"}
SUCCESSOR_DISTRICTS = {**INCHEON_SUCCESSOR_DISTRICTS, "41590": HWASEONG_SUCCESSOR_DISTRICTS}

DEFAULT_MANUAL_REMAP = {
    "4159012900": {
        "new_stdgCds": ["4159710400", "4159711500"],
        "method": "manual",
        "note": "2026-03 동탄구 여울동 신설·개칭 추정, 상가 ldongCd 4159710400 잔존",
    },
}


def load_manual_remap(path):
    overrides = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    return DEFAULT_MANUAL_REMAP | overrides


def mapped_codes(mapping, old_code):
    return mapping.get("new_stdgCds") or [mapping.get("new_stdgCd") or old_code]


def current_lookup(key):
    api = PopulationAPI(key, None)

    @lru_cache(maxsize=None)
    def lookup(name):
        return {
            region_code(row["region_cd"]): " ".join(row["locatadd_nm"].split())
            for row in api.fetch_rows(CODE_URL, {"type": "json", "locatadd_nm": name}, code_page)
        }

    return lookup


def in_current_district(item, code, address):
    old_district = str(item["stdgCd"])[:5]
    province = item["ctpvNm"]
    district = item["sggNm"]
    if old_district in INCHEON_SUCCESSOR_DISTRICTS:
        return address.startswith("인천광역시 ") and code[:5] in INCHEON_SUCCESSOR_DISTRICTS[old_district]
    if old_district == "41590":
        return code[:5] in HWASEONG_SUCCESSOR_DISTRICTS and address.startswith("경기도 화성시 ")
    if old_district[:2] in {"29", "46"}:
        province = "전남광주통합특별시"
    return address.startswith(" ".join((province, district)).strip() + " ")


def match_remap(item, lookup):
    old_code = str(item["stdgCd"])
    name = item["stdgNm"]
    searches = [(name, "name")]
    if name.endswith(("읍", "면")):
        searches.append((name[:-1] + ("읍" if name.endswith("면") else "면"), "eupmyeon_rename"))
    for name, method in searches:
        candidates = [
            (code, address) for code, address in lookup(name).items()
            if code[5:8] != "000" and code[8:] == "00"
            and address.split()[-1:] == [name]
            and in_current_district(item, code, address)
        ]
        if candidates:
            if len(candidates) == 1:
                code, address = candidates[0]
                return {"new_stdgCd": code, "new_address": address,
                        "method": "current" if code == old_code else method}
            successors = SUCCESSOR_DISTRICTS.get(old_code[:5], set())
            if all(code[:5] in successors for code, _ in candidates):
                return {"new_stdgCds": sorted(code for code, _ in candidates), "method": "split"}
            break
    return {"new_stdgCd": None, "new_address": None, "method": "unmapped"}


def update_remap(items, remap, verified, nodata, lookup):
    """확인한 현행 코드와 대응 결과를 갱신한다."""
    for item in items:
        code = str(item["stdgCd"])
        if code in remap:
            continue
        district = code[:5]
        # 세종처럼 시군구명이 없는 경우 시도 자체가 상위 법정구역이다.
        district_code = district + "00000" if item["sggNm"] else district[:2] + "00000000"
        search_name = item["stdgNm"]

        def lookup_item(name):
            nonlocal search_name
            search_name = name
            return lookup(name)

        try:
            if district not in nodata:
                if district_code in verified and code in verified:
                    continue
                address = f'{item["ctpvNm"]} {item["sggNm"]}'.strip()
                current = lookup_item(address)
                verified.update({district_code, code} & current.keys())
                if district_code in current and code in current:
                    continue
            remap[code] = match_remap(item, lookup_item)
        except (ApiError, KeyError, TypeError, ValueError, AttributeError) as error:
            detail = str(error) if isinstance(error, ApiError) else "응답 형식 오류"
            remap[code] = {
                "new_stdgCd": None, "new_address": None, "method": "unmapped",
                "reason": f"법정동 코드 조회 실패 ({search_name}: {detail})",
            }
        if remap[code]["method"] == "current":
            verified.add(code)
