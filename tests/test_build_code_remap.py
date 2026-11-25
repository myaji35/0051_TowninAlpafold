import io
import json
from urllib.parse import parse_qs, urlsplit

import pytest

from scripts import build_code_remap
from scripts import rank_bjdong_population


@pytest.mark.parametrize(("old", "province", "district", "name", "new", "address"), [
    ("2826012200", "인천광역시", "서구", "청라동", "2827511100", "인천광역시 서해구 청라동"),
    ("2914010400", "광주광역시", "서구", "쌍촌동", "1224010400", "전남광주통합특별시 서구 쌍촌동"),
])
def test_missing_district_maps_unique_current_dong(old, province, district, name, new, address):
    item = dict(stdgCd=old, ctpvNm=province, sggNm=district, stdgNm=name, kind="dong")
    rows = {f"{province} {district}": {}, name: {new: address, "1111010100": f"서울특별시 서구 {name}"}}
    remap = {}
    build_code_remap.update_remap([item], remap, set(), set(), rows.__getitem__)
    assert remap[old] == {"new_stdgCd": new, "new_address": address, "method": "name"}


@pytest.mark.parametrize("no_data_code", ["INFO-200", "INFO-3"])
def test_yangji_myeon_falls_back_to_eup_in_current_district(monkeypatch, no_data_code):
    old = "4146136000"
    new = "4146126200"
    district = "경기도 용인시 처인구"
    item = dict(stdgCd=old, ctpvNm="경기도", sggNm="용인시 처인구", stdgNm="양지면", kind="eupmyeon")
    rows = {
        district: {"4146100000": district, new: f"{district} 양지읍"},
        "양지읍": {new: f"{district} 양지읍"},
    }
    searches = []

    def open_fake(url, *, timeout):
        name = parse_qs(urlsplit(url).query)["locatadd_nm"][0]
        searches.append(name)
        if name == "양지면":
            return io.StringIO(json.dumps({
                "RESULT": {"resultCode": no_data_code, "resultMsg": "데이터없음 에러"},
            }))
        matches = rows[name]
        return io.StringIO(json.dumps({"StanReginCd": [
            {"head": [{"totalCount": len(matches)}, {"RESULT": {"resultCode": "INFO-0"}}]},
            {"row": [{"region_cd": code, "locatadd_nm": address} for code, address in matches.items()]},
        ]}))

    monkeypatch.setattr(rank_bjdong_population, "urlopen", open_fake)
    remap = {}
    build_code_remap.update_remap([item], remap, set(), set(), build_code_remap.current_lookup("key"))
    assert searches == [district, "양지면", "양지읍"]
    assert remap[old] == {
        "new_stdgCd": new, "new_address": f"{district} 양지읍", "method": "eupmyeon_rename",
    }


@pytest.mark.parametrize(("old_district", "district", "successor", "unrelated"), [
    ("28110", "중구", "28125", "28275"),
    ("28110", "중구", "28155", "28290"),
    ("28140", "동구", "28125", "28290"),
    ("28140", "동구", "28155", "28275"),
    ("28260", "서구", "28275", "28125"),
    ("28260", "서구", "28290", "28155"),
])
def test_incheon_remap_uses_only_successor_districts(old_district, district, successor, unrelated):
    item = dict(stdgCd=old_district + "10100", ctpvNm="인천광역시", sggNm=district, stdgNm="중앙동")
    matches = {
        successor + "10100": "인천광역시 후속구 중앙동",
        unrelated + "10100": "인천광역시 다른구 중앙동",
    }
    assert build_code_remap.match_remap(item, lambda name: matches)["new_stdgCd"] == successor + "10100"


def test_lookup_failure_records_reason_and_continues_with_missing_dong():
    district = "경기도 수원시 영통구"
    old = "4111710100"
    new = "4111710200"
    missing = dict(stdgCd=old, ctpvNm="경기도", sggNm="수원시 영통구", stdgNm="매탄동", kind="dong")
    failed = dict(missing, stdgCd="4111710300", stdgNm="원천동")

    def lookup(name):
        if name == "원천동":
            raise rank_bjdong_population.ApiError("HTTP 503")
        return {
            district: {"4111700000": district},
            "매탄동": {new: f"{district} 매탄동"},
        }[name]

    remap = {}
    build_code_remap.update_remap([failed, missing], remap, set(), set(), lookup)
    assert remap[failed["stdgCd"]]["method"] == "unmapped"
    assert remap[failed["stdgCd"]]["reason"] == "법정동 코드 조회 실패 (원천동: HTTP 503)"
    assert remap[old]["new_stdgCd"] == new


def test_only_self_candidate_records_current():
    code = "4111710100"
    address = "경기도 수원시 영통구 매탄동"
    item = dict(stdgCd=code, ctpvNm="경기도", sggNm="수원시 영통구", stdgNm="매탄동")
    remap = {}
    verified = set()
    build_code_remap.update_remap([item], remap, verified, {"41117"}, lambda name: {code: address})
    assert remap[code] == {"new_stdgCd": code, "new_address": address, "method": "current"}
    assert verified == {code}


def test_current_lookup_paginates_and_preserves_encoded_key(monkeypatch):
    calls = []

    def open_fake(url, *, timeout):
        calls.append(url)
        code = "4159325000" if len(calls) == 1 else "4159325025"
        return io.StringIO(json.dumps({"StanReginCd": [
            {"head": [{"totalCount": 2}, {"RESULT": {"resultCode": "INFO-0"}}]},
            {"row": [{"region_cd": code, "locatadd_nm": "경기도 화성시 효행구 봉담읍"}]},
        ]}))

    monkeypatch.setattr(rank_bjdong_population, "urlopen", open_fake)
    lookup = build_code_remap.current_lookup("test%2Bkey%3D")
    assert set(lookup("봉담읍")) == {"4159325000", "4159325025"}
    lookup("봉담읍")
    assert calls == [
        f"{build_code_remap.CODE_URL}?type=json&locatadd_nm=%EB%B4%89%EB%8B%B4%EC%9D%8D"
        f"&numOfRows=1000&pageNo={page}&serviceKey=test%2Bkey%3D"
        for page in (1, 2)
    ]
