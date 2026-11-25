import io
import json
import socket
from datetime import datetime
from http.client import IncompleteRead
from pathlib import Path
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit

import pytest

from feasibility import fetch
from feasibility.autofill import autofill
from feasibility.cli import main

FIXTURES = Path(__file__).parent / "fixtures" / "feasibility"
ADDRESS = "가상시 가상구 시험동 42-7"
PNU = "9999912345100420007"


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(fetch, "ROOT", tmp_path)
    monkeypatch.setattr(fetch, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(fetch, "VWORLD_FALLBACK", tmp_path / "fallback.env")
    monkeypatch.setattr(fetch, "VWORLD_RETRY_DELAYS", (0, 0, 0, 0))
    for key in ("VWORLD_API_KEY", "DATA_GO_KR_KEY"):
        monkeypatch.delenv(key, raising=False)

    def unexpected_request(*args, **kwargs):
        pytest.fail("실제 네트워크 요청 금지")

    monkeypatch.setattr(fetch.urllib.request, "urlopen", unexpected_request)
    return tmp_path


@pytest.fixture
def fake_api(sandbox, monkeypatch):
    monkeypatch.setenv("VWORLD_API_KEY", "dummy-vworld")
    monkeypatch.setenv("DATA_GO_KR_KEY", "dummy%2Bgov")
    samples = {
        "address": "vworld_address.json",
        "getLandCharacteristics": "vworld_land.json",
        "getLandUseAttr": "vworld_use.json",
        "getBrTitleInfo": "building_title.json",
        "getBrFlrOulnInfo": "building_floors.json",
        "getRTMSDataSvcNrgTrade": "trades.xml",
    }
    calls = []

    class FixedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2025, 1, 28, tzinfo=tz)

    def request(url, timeout):
        url = urlsplit(url)
        endpoint = url.path.rsplit("/", 1)[1]
        query = parse_qs(url.query)
        calls.append((endpoint, query))
        if endpoint == "getRTMSDataSvcNrgTrade" and query["DEAL_YMD"] != ["202501"]:
            return io.BytesIO(b"<response><header><resultCode>000</resultCode></header>"
                              b"<body><totalCount>0</totalCount></body></response>")
        return io.BytesIO((FIXTURES / samples[endpoint]).read_bytes())

    monkeypatch.setattr(fetch, "datetime", FixedClock)
    monkeypatch.setattr(fetch.urllib.request, "urlopen", request)
    return calls


def test_keys_are_optional_and_dotenv_matches_script(sandbox, monkeypatch):
    assert fetch.resolve_address(ADDRESS)["status"] == "missing_key"
    assert fetch.building_register(PNU)["status"] == "missing_key"
    fetch.VWORLD_FALLBACK.write_text("VWORLD_API_KEY='fallback-fake'\n")
    assert fetch.load_api_key("VWORLD_API_KEY") == "fallback-fake"
    (sandbox / ".env").write_text('  VWORLD_API_KEY="repo-fake"\nDATA_GO_KR_KEY=gov-fake\n')
    assert fetch.load_api_key("VWORLD_API_KEY") == "repo-fake"
    assert fetch.load_api_key("DATA_GO_KR_KEY") == "gov-fake"
    monkeypatch.setenv("VWORLD_API_KEY", "  env-fake  ")
    assert fetch.load_api_key("VWORLD_API_KEY") == "env-fake"


def test_vworld_profiles_merge_in_pnu_cache(fake_api):
    resolved = fetch.resolve_address(ADDRESS)
    assert (resolved["lot"], resolved["pnu"], resolved["lawd_cd"], resolved["x"], resolved["y"]) == (
        "42-7", PNU, "9999912345", 127.02, 37.51)
    land = fetch.land_characteristics(PNU)
    assert (land["year"], land["area_m2"], land["official_price_per_m2"]) == (2025, 185, 2_500_000)
    uses = fetch.land_use(PNU)
    assert uses["districts"] == ["방화지구"]
    assert uses["has_district_plan"] is True
    assert uses["designations"] == [
        {"name": "일반상업지역", "conflict": "포함"},
        {"name": "방화지구", "conflict": "저촉"},
        {"name": "지구단위계획구역", "conflict": "접합"},
    ]
    assert all(result["status"] == "ok" and result["fetched_at"] and result["source"]
               for result in (resolved, land, uses))
    cache = json.loads((fetch.CACHE_DIR / f"{PNU}.json").read_text())
    assert set(cache) == {"land", "land_use:v2"}
    assert fetch.resolve_address(ADDRESS) == resolved
    assert fetch.land_characteristics(PNU) == land
    assert len(fake_api) == 3
    assert fetch.land_characteristics(PNU, refresh=True)["status"] == "ok"
    assert len(fake_api) == 4


def test_road_address_falls_back_to_reverse_parcel(sandbox, monkeypatch):
    monkeypatch.setenv("VWORLD_API_KEY", "dummy-vworld")
    types = []

    def request(url, timeout):
        query = parse_qs(urlsplit(url).query)
        types.append((query["request"][0], query["type"][0]))
        if "point" in query:
            response = json.loads((FIXTURES / "vworld_address.json").read_text())["response"]
            response = {"status": "OK", "result": [response["refined"]]}
        elif query["type"] == ["ROAD"]:
            response = {"status": "OK", "result": {"point": {"x": 127.02, "y": 37.51}}}
        else:
            response = {"status": "NOT_FOUND"}
        return io.BytesIO(json.dumps({"response": response}).encode())

    monkeypatch.setattr(fetch.urllib.request, "urlopen", request)
    result = fetch.resolve_address("가상시 시험로 90")
    assert result["pnu"] == PNU and result["parcel_address"] == ADDRESS
    assert types == [("getcoord", "PARCEL"), ("getcoord", "ROAD"), ("getaddress", "PARCEL")]


def test_building_and_same_district_trades(fake_api):
    building = fetch.building_register(PNU)
    assert building["status"] == "ok"
    assert building["title"]["total_area_m2"] == 475
    assert building["title"]["coverage_pct"] == 78.37
    assert building["floors"][0]["level"] == "below"
    assert building["floors"][1]["area_m2"] == 150
    assert building["floors"][1]["use"] == "업무시설 / 공용"
    title_query = fake_api[0][1]
    assert title_query["serviceKey"] == ["dummy+gov"]
    assert (title_query["sigunguCd"], title_query["bjdongCd"], title_query["bun"], title_query["ji"]) == (
        ["99999"], ["12345"], ["0042"], ["0007"])
    trades = fetch.trade_prices("9999912345", months=1, district_name="시험동")
    assert trades["status"] == "ok"
    assert trades["trades"] == [{"date": "2025-01-17", "amount": 1_234_000_000, "district_name": "시험동",
                                 "land_area_m2": 182.5, "building_area_m2": 350.2, "use": "업무시설"}]
    assert fake_api[-1][1]["LAWD_CD"] == ["99999"]
    assert fetch.trade_prices("9999912345", months=2, district_name="시험동")["trades"] == trades["trades"]
    assert fake_api[-1][1]["DEAL_YMD"] == ["202412"]


def test_failed_refresh_is_sanitized_and_keeps_offline_cache(fake_api, monkeypatch, capsys):
    previous = fetch.land_characteristics(PNU)

    def fail(url, timeout):
        raise URLError(url)

    monkeypatch.setattr(fetch.urllib.request, "urlopen", fail)
    result = fetch.land_characteristics(PNU, refresh=True)
    assert result["status"] == "error"
    assert "dummy" not in str(result)
    assert fetch.land_characteristics(PNU) == previous
    assert capsys.readouterr() == ("", "")


def test_autofill_and_cli_keep_trades_in_references(fake_api, tmp_path):
    assumptions = {"meta": {"asset_type": "office", "scheme": "hold"},
                   "site": {"zoning": "수기 용도지역"}, "acquisition": {"price": 2_000_000_000},
                   "operation": {"revenue": {"monthly_rent_per_pyeong": 100_000, "vacancy": 0.1}}}
    data = autofill(ADDRESS, assumptions)
    assert data["site"]["zoning"] == "수기 용도지역"
    assert data["site"]["source"]["zoning"] == "수기"
    assert data["site"]["parcels"][0]["source"]["area_m2"]["source"] == "브이월드 토지특성"
    assert data["references"]["trade_prices"]["trades"]
    path = tmp_path / "assumptions.json"
    path.write_text(json.dumps(assumptions))
    output = tmp_path / "report"
    assert main(["--address", ADDRESS, "--assumptions", str(path), "--out", str(output), "--no-pdf"]) == 0
    result = json.loads((output / "feasibility.json").read_text())
    assert result["costs"]["purchase"] == 2_000_000_000
    assert result["references"]["trade_prices"]["trades"]
    assert result["property"]["site"]["source"]["zoning"] == "수기"
    report = (output / "feasibility.html").read_text()
    assert 'id="map"' in report and "수기 용도지역" in report


def test_address_without_keys_or_assumptions_writes_incomplete_report(sandbox):
    output = sandbox / "report"
    assert main(["--address", ADDRESS, "--out", str(output), "--no-pdf"]) == 0
    result = json.loads((output / "feasibility.json").read_text())
    assert result["status"] == "incomplete"
    assert result["property"]["acquisition"] == {}
    assert "미확보(VWORLD_API_KEY 미설정)" in (output / "feasibility.html").read_text()


@pytest.mark.parametrize("error_type", [IncompleteRead, socket.timeout])
def test_network_read_failures_return_safe_error_status(fake_api, monkeypatch, capsys, error_type):
    class BrokenResponse(io.BytesIO):
        def read(self):
            raise error_type(b"dummy-vworld dummy+gov")

    monkeypatch.setattr(fetch.urllib.request, "urlopen", lambda *args, **kwargs: BrokenResponse())
    with pytest.raises(RuntimeError, match="네트워크 응답 수신 실패|요청 시간 초과") as error:
        fetch._request("https://api.example.invalid", key="dummy-vworld")
    assert error.value.__suppress_context__
    for result in (fetch.resolve_address(ADDRESS), fetch.land_characteristics(PNU), fetch.building_register(PNU)):
        assert result["status"] == "error"
        assert "dummy" not in str(result)
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("valid_candidate", [False, True])
def test_reverse_lookup_discards_parcel_without_text(sandbox, monkeypatch, valid_candidate):
    monkeypatch.setenv("VWORLD_API_KEY", "dummy-vworld")
    road = "가상시 가상구 시험로 90"

    def request(url, timeout):
        query = parse_qs(urlsplit(url).query)
        if "point" in query:
            candidates = [{"type": "parcel", "text": "  ", "pnu": "9999912345100900000"}]
            if valid_candidate:
                candidates.append({"type": "parcel", "text": ADDRESS, "pnu": PNU})
            response = {"status": "OK", "result": candidates}
        elif query["type"] == ["ROAD"]:
            response = {"status": "OK", "result": {"point": {"x": 127.02, "y": 37.51}}}
        else:
            response = {"status": "NOT_FOUND"}
        return io.BytesIO(json.dumps({"response": response}).encode())

    monkeypatch.setattr(fetch.urllib.request, "urlopen", request)
    result = fetch.resolve_address(road)
    assert (result["parcel_address"], result["pnu"]) == ((ADDRESS, PNU) if valid_candidate else (None, None))
    assert (result["x"], result["y"]) == (127.02, 37.51)


def test_vworld_retries_only_failed_page_and_uses_latest_year(fake_api, monkeypatch):
    calls = []
    fields = json.loads((FIXTURES / "vworld_land.json").read_text())["landCharacteristicss"]["field"]
    pages = {1: [fields[0]] * 100, 2: [fields[1]]}

    def request(url, timeout):
        query = parse_qs(urlsplit(url).query)
        assert query["numOfRows"] == ["100"]
        page = int(query["pageNo"][0])
        calls.append(page)
        if calls == [1, 2]:
            payload = {"landCharacteristicss": {"resultCode": "INCORRECT_KEY", "resultMsg": "인증키 정보 오류"}}
        elif calls == [1, 2, 2]:
            payload = {"resultCode": "TEMPORARY_ERROR"}
        else:
            payload = {"landCharacteristicss": {"resultCode": "", "totalCount": "101", "field": pages[page]}}
        return io.BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(fetch.urllib.request, "urlopen", request)
    result = fetch.land_characteristics(PNU)
    assert (result["status"], result["year"], result["official_price_per_m2"]) == ("ok", 2025, 2_500_000)
    assert calls == [1, 2, 2, 2]


def test_vworld_exhausts_retries_and_requeries_old_error_cache(fake_api, monkeypatch, capsys):
    path = fetch.CACHE_DIR / f"{PNU}.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"land": {"status": "error", "reason": "오래된 오류"}}))
    original = fetch.urllib.request.urlopen
    attempts = []

    def request(url, timeout):
        if len(attempts) == 5:
            return original(url, timeout=timeout)
        attempts.append(url)
        return io.BytesIO(b'{"resultCode":"INCORRECT_KEY","resultMsg":"dummy-vworld"}')

    monkeypatch.setattr(fetch.urllib.request, "urlopen", request)
    failed = fetch.land_characteristics(PNU)
    assert failed["status"] == "error"
    assert failed["reason"] == "브이월드 인증 실패(INCORRECT_KEY, 5회 재시도)"
    assert len(attempts) == 5
    assert capsys.readouterr() == ("", "")
    recovered = fetch.land_characteristics(PNU)
    assert recovered["status"] == "ok"
    assert len(fake_api) == 1
    assert fetch.land_characteristics(PNU) == recovered
    assert len(fake_api) == 1


@pytest.mark.parametrize("wrapper", ["landCharacteristics", "providerVariant"])
def test_vworld_accepts_legacy_and_single_dictionary_wrappers(fake_api, monkeypatch, wrapper):
    fixture = json.loads((FIXTURES / "vworld_land.json").read_text())
    payload = {"metadata": "가상", wrapper: fixture["landCharacteristicss"]}
    monkeypatch.setattr(fetch.urllib.request, "urlopen",
                        lambda *args, **kwargs: io.BytesIO(json.dumps(payload).encode()))
    assert fetch.land_characteristics(PNU)["year"] == 2025


@pytest.mark.parametrize("error_body", [
    {"status": "ERROR"},
    {"error": {"text": "가상 오류"}},
    {"status": "ERROR", "error": {"code": "INCORRECT_KEY"}},
])
def test_vworld_response_error_envelope_is_not_cached(fake_api, monkeypatch, error_body):
    original = fetch.urllib.request.urlopen
    calls = []
    auth_error = error_body.get("error", {}).get("code") == "INCORRECT_KEY"
    failing_calls = 5 if auth_error else 1

    def request(url, timeout):
        calls.append(url)
        if len(calls) <= failing_calls:
            return io.BytesIO(json.dumps({"response": error_body}).encode())
        return original(url, timeout=timeout)

    monkeypatch.setattr(fetch.urllib.request, "urlopen", request)
    result = fetch.land_use(PNU)
    assert result["status"] == "error"
    if auth_error:
        assert result["reason"] == "브이월드 인증 실패(INCORRECT_KEY, 5회 재시도)"
    assert len(calls) == failing_calls
    assert not (fetch.CACHE_DIR / f"{PNU}.json").exists()
    assert fetch.land_use(PNU)["status"] == "ok"


def test_land_use_bypasses_legacy_empty_cache(fake_api):
    path = fetch.CACHE_DIR / f"{PNU}.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"land_use": {"status": "ok", "zoning": [], "designations": []}}))
    assert fetch.land_use(PNU)["zoning"] == ["일반상업지역"]
    assert len(fake_api) == 1


@pytest.mark.parametrize(("code", "message"), [
    ("30", "SERVICE KEY IS NOT REGISTERED"),
    ("22", "LIMITED NUMBER OF SERVICE REQUESTS EXCEEDS ERROR"),
])
def test_building_register_returns_sanitized_provider_errors(fake_api, monkeypatch, code, message):
    payload = {"response": {"header": {"resultCode": code,
                                        "resultMsg": f"{message}: serviceKey=dummy%2Bgov (dummy+gov)"}}}
    monkeypatch.setattr(fetch.urllib.request, "urlopen",
                        lambda *args, **kwargs: io.BytesIO(json.dumps(payload).encode()))
    result = fetch.building_register(PNU)
    assert result["status"] == "error"
    assert f"{code} {message}" in result["reason"]
    assert "dummy" not in result["reason"]


def test_building_register_keeps_title_when_floors_fail_without_caching(fake_api, monkeypatch):
    original = fetch.urllib.request.urlopen
    failure = b"<response><header><resultCode>22</resultCode><resultMsg>LIMIT EXCEEDED</resultMsg></header></response>"

    def request(url, timeout):
        if "getBrFlrOulnInfo" in urlsplit(url).path:
            return io.BytesIO(failure)
        return original(url, timeout=timeout)

    monkeypatch.setattr(fetch.urllib.request, "urlopen", request)
    result = fetch.building_register(PNU)
    assert result["status"] == "partial"
    assert result["title"]["total_area_m2"] == 475
    assert result["floors"] == []
    assert "22 LIMIT EXCEEDED" in result["reason"]
    assert not (fetch.CACHE_DIR / f"{PNU}.json").exists()
    monkeypatch.setattr(fetch.urllib.request, "urlopen", original)
    assert fetch.building_register(PNU)["status"] == "ok"


def test_building_json_trims_fields_and_ignores_blank_identifiers(fake_api, monkeypatch):
    def request(url, timeout):
        title = urlsplit(url).path.endswith("getBrTitleInfo")
        if title:
            items = [{"bldNm": " 가상업무동 ", "dongNm": " 가동 ", "mainPurpsCdNm": " 업무시설 "}]
        else:
            items = [
                {"bldNm": "가상업무동", "dongNm": "가동 ", "flrGbCd": " 20 ", "flrNoNm": " 1층 ", "area": " 100 "},
                {"bldNm": "  ", "dongNm": " ", "flrNoNm": " 2층 ", "area": " 80 "},
                {"bldNm": "다른건물", "dongNm": "가동", "flrNoNm": "3층", "area": "80"},
            ]
        payload = {"response": {"header": {"resultCode": " 00 "}, "body": {"items": {"item": items}}}}
        return io.BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(fetch.urllib.request, "urlopen", request)
    result = fetch.building_register(PNU)
    assert result["title"]["main_use"] == "업무시설"
    assert [(row["name"], row["area_m2"]) for row in result["floors"]] == [("1층", 100), ("2층", 80)]


def test_address_does_not_derive_pnu_from_admin_district_code(fake_api, monkeypatch):
    fixture = json.loads((FIXTURES / "vworld_address.json").read_text())
    fixture["response"]["refined"]["structure"].pop("level4LC")

    def request(url, timeout):
        query = parse_qs(urlsplit(url).query)
        payload = fixture if "point" not in query else {"response": {"status": "NOT_FOUND"}}
        return io.BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(fetch.urllib.request, "urlopen", request)
    result = fetch.resolve_address(ADDRESS)
    assert result["pnu"] is None and result["lawd_cd"] is None
    assert result["lot"] == "42-7"
    assert "법정동코드 미확보" in result["reason"]
