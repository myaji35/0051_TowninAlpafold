import io
import json
import re
import socket
from datetime import datetime
from http.client import IncompleteRead
from pathlib import Path
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit

import pytest

from feasibility import fetch
from feasibility import check, load_property
from feasibility.autofill import autofill
from feasibility.cli import main
from feasibility.render import render_html
from feasibility.zoning_rules import zoning_limits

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


@pytest.mark.parametrize("configured_domain, expected_domain", [
    (None, "towninalpafold.158.247.235.31.nip.io"),
    ("override.example.invalid", "override.example.invalid"),
])
def test_vworld_requests_include_domain(fake_api, monkeypatch, configured_domain, expected_domain):
    if configured_domain is None:
        monkeypatch.delenv("VWORLD_DOMAIN", raising=False)
    else:
        monkeypatch.setenv("VWORLD_DOMAIN", configured_domain)

    fetch.resolve_address(ADDRESS)
    fetch.land_characteristics(PNU)
    fetch.land_use(PNU)

    assert [(endpoint, query["domain"]) for endpoint, query in fake_api] == [
        ("address", [expected_domain]),
        ("getLandCharacteristics", [expected_domain]),
        ("getLandUseAttr", [expected_domain]),
    ]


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
    assert set(cache) == {"land:v2", "land_use:v2"}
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
    assert data["site"]["zoning"] == "일반상업지역"
    assert data["site"]["source"]["zoning"]["status"] == "ok"
    assert data["site"]["parcels"][0]["source"]["area_m2"]["source"] == "브이월드 토지특성"
    assert data["references"]["trade_prices"]["trades"]
    path = tmp_path / "assumptions.json"
    path.write_text(json.dumps(assumptions))
    output = tmp_path / "report"
    assert main(["--address", ADDRESS, "--assumptions", str(path), "--out", str(output), "--no-pdf"]) == 0
    result = json.loads((output / "feasibility.json").read_text())
    assert result["costs"]["purchase"] == 2_000_000_000
    assert result["references"]["trade_prices"]["trades"]
    assert result["property"]["site"]["source"]["zoning"]["status"] == "ok"
    report = (output / "feasibility.html").read_text()
    assert 'id="map"' in report and "주의 C11" in report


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
            payload = {"landCharacteristicss": {"resultCode": "SYSTEM_ERROR"}}
        elif calls == [1, 2, 2]:
            payload = {"resultCode": "TEMPORARY_ERROR"}
        else:
            payload = {"landCharacteristicss": {"resultCode": "", "totalCount": "101", "field": pages[page]}}
        return io.BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(fetch.urllib.request, "urlopen", request)
    result = fetch.land_characteristics(PNU)
    assert (result["status"], result["year"], result["official_price_per_m2"]) == ("ok", 2025, 2_500_000)
    assert calls == [1, 2, 2, 2]


def test_vworld_authentication_fails_once_and_requeries_old_error_cache(fake_api, monkeypatch, capsys):
    path = fetch.CACHE_DIR / f"{PNU}.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"land:v2": {"status": "error", "reason": "오래된 오류"}}))
    original = fetch.urllib.request.urlopen
    attempts = []

    def request(url, timeout):
        if parse_qs(urlsplit(url).query)["key"] == ["fixed-vworld"]:
            return original(url, timeout=timeout)
        attempts.append(url)
        return io.BytesIO(b'{"resultCode":"INCORRECT_KEY","resultMsg":"dummy-vworld"}')

    monkeypatch.setattr(fetch.urllib.request, "urlopen", request)
    failed = fetch.land_characteristics(PNU)
    assert failed["status"] == "error"
    assert failed["reason"] == "브이월드 인증 실패(INCORRECT_KEY)"
    assert len(attempts) == 1
    assert json.loads(path.read_text()) == {"land:v2": {"status": "error", "reason": "오래된 오류"}}
    assert capsys.readouterr() == ("", "")
    monkeypatch.setenv("VWORLD_API_KEY", "fixed-vworld")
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


@pytest.mark.parametrize(("error_body", "reason"), [
    ({"status": "ERROR"}, "브이월드 응답 오류"),
    ({"error": {"text": "가상 오류"}}, "브이월드 응답 오류"),
    ({"status": "ERROR", "error": {"code": "INCORRECT_KEY"}}, "브이월드 인증 실패(INCORRECT_KEY)"),
    ({"errorCode": "UNREGISTERED_SERVICE"}, "브이월드 응답 오류(UNREGISTERED_SERVICE)"),
])
@pytest.mark.parametrize("lookup", [lambda: fetch.land_use(PNU), lambda: fetch.resolve_address(ADDRESS)])
def test_vworld_response_error_envelope_is_not_cached(fake_api, monkeypatch, error_body, reason, lookup):
    original = fetch.urllib.request.urlopen
    calls = []

    def request(url, timeout):
        calls.append(url)
        if len(calls) == 1:
            return io.BytesIO(json.dumps({"response": error_body}).encode())
        return original(url, timeout=timeout)

    monkeypatch.setattr(fetch.urllib.request, "urlopen", request)
    result = lookup()
    assert result["status"] == "error"
    assert result["reason"] == reason
    assert len(calls) == 1
    assert not list(fetch.CACHE_DIR.glob("*.json"))
    assert lookup()["status"] == "ok"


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


def _report_assumptions(**sections):
    return {
        "meta": {"asset_type": "office", "scheme": "hold"},
        "acquisition": {"price": 2_000_000_000},
        "operation": {"revenue": {"monthly_rent_per_pyeong": 100_000, "vacancy": 0.1}},
        **sections,
    }


def test_autofill_matches_parcel_and_scalar_sources_field_by_field(fake_api):
    assumptions = _report_assumptions(
        site={"parcels": [{"lot": "42-7", "area_m2": 185.9, "official_price_per_m2": 2_600_000}],
              "zoning": "일반상업지역", "district_plan": "수기 계획"},
        building={"total_area_m2": 476, "main_use": "숙박시설"},
    )
    data = autofill(ADDRESS, assumptions)
    site, building = data["site"], data["building"]
    parcel, = site["parcels"]
    assert (parcel["area_m2"], parcel["land_category"], parcel["official_price_per_m2"]) == (185, "대", 2_500_000)
    for source in (parcel["source"]["lot"], parcel["source"]["area_m2"], site["source"]["zoning"],
                   building["source"]["total_area_m2"]):
        assert source["kind"] == "공공" and source["manual_match"] is True
    assert parcel["source"]["land_category"]["kind"] == "공공"
    assert parcel["source"]["official_price_per_m2"]["kind"] == site["source"]["district_plan"]["kind"] == "공공"
    assert building["source"]["main_use"]["kind"] == "공공"
    records = {item["field"]: item for item in data["references"]["source_mismatches"]}
    assert records["site.parcels[0].official_price_per_m2"] == {
        "field": "site.parcels[0].official_price_per_m2", "manual": 2_600_000,
        "public": 2_500_000, "source": "브이월드 토지특성",
    }
    assert records["site.district_plan"]["public"] == "지구단위계획구역"
    assert records["building.main_use"]["public"] == "업무시설"

    prop = load_property(data)
    findings = [warning for warning in check(prop) if warning["code"] == "C11"]
    assert len(findings) == 3
    assert all(warning["severity"] == "warn" for warning in findings)
    assert any(warning["declared"] == 2_600_000 and warning["computed"] == 2_500_000 for warning in findings)
    assert "주의 C11" in render_html(prop)


def test_autofill_pairs_one_parcel_even_when_lot_differs(fake_api):
    data = autofill(ADDRESS, _report_assumptions(site={"parcels": [{"lot": "17-3"}]}))
    parcel, = data["site"]["parcels"]
    assert (parcel["lot"], parcel["area_m2"], parcel["source"]["lot"]["kind"]) == ("42-7", 185, "공공")
    assert parcel["source"]["area_m2"]["kind"] == "공공"
    assert data["references"]["source_mismatches"] == [{
        "field": "site.parcels[0].lot", "manual": "17-3", "public": "42-7", "source": "브이월드 주소",
    }]


def test_planned_floors_keep_existing_building_summary(fake_api):
    assumptions = _report_assumptions(building={
        "main_use": "계획 숙박시설",
        "floors": [{"name": "계획 1층", "area_m2": 80, "level": "above", "use": "업무시설"}],
    })
    data = autofill(ADDRESS, assumptions)
    floor, = data["building"]["floors"]
    assert floor["name"] == "계획 1층"
    assert floor["source"] == {key: "수기" for key in ("name", "area_m2", "level", "use")}
    existing = data["references"]["existing_building"]
    assert (existing["approval_date"], existing["main_use"], existing["above_floors"],
            existing["below_floors"], existing["total_area_m2"], existing["floor_count"]) == (
                "20250101", "업무시설", 2, 1, 475, 3)
    assert existing["source"]["kind"] == "공공"
    report = render_html(load_property(data))
    assert '기존 건물(건축물대장)</th><td><span class="got"' in report
    assert "2025-01-01 사용승인 · 업무시설 · 지상2/지하1 · 475㎡" in report
    assert '연면적</th><td><span class="not-got">80.0㎡' in report


def test_html_source_legend_counts_rendered_values(fake_api):
    report = render_html(load_property(autofill(ADDRESS, _report_assumptions())))
    assert '</h1><div class="legend"' in report
    got, not_got = (len(re.findall(f'<span class="{kind}"', report)) for kind in ("got", "not-got"))
    assert got > 0 and not_got > 0
    assert f"가져옴 {got}칸 · 못 가져옴 {not_got}칸" in report
    assert 'title="브이월드 토지특성 · 2025-01-28T00:00:00+09:00"' in report
    assert '토지 면적 합계</th><td><span class="got">' in report
    assert '총 사업비</th><td><span class="not-got">' in report
    assert ">브이월드 토지특성" not in report and ">2025-01-28T" not in report
    assert "가정" not in report and 'class="badge' not in report and "<small" not in report


def test_manual_hotel_cli_report_marks_address_got_and_project_metadata_plain(tmp_path):
    hotel = Path(__file__).resolve().parents[1] / "feasibility" / "presets" / "yeoksam_hotel_mg_2026-11-24.json"
    assert main(["--input", str(hotel), "--out", str(tmp_path), "--no-pdf"]) == 0
    report = (tmp_path / "feasibility.html").read_text()
    assert '주소</th><td><span class="got" title="입력 주소">서울 강남구 역삼동 678-8' in report
    assert "프로젝트명</th><td>역삼역 신축호텔</td>" in report
    assert '건축물개요 · 매매가</th><td><span class="not-got">' in report
    assert "가정" not in report and 'class="badge' not in report and "<small" not in report


def test_yeoksam_lookup_wins_and_only_lot_triggers_c11(monkeypatch):
    hotel = Path(__file__).resolve().parents[1] / "feasibility" / "presets" / "yeoksam_hotel_mg_2026-11-24.json"
    assumptions = json.loads(hotel.read_text())
    address = assumptions["site"]["address"]
    pnu = "9999912345106780008"
    monkeypatch.setattr(fetch, "resolve_address",
                        lambda *args, **kwargs: {"status": "ok", "lot": "678-8", "pnu": pnu,
                                                 "source": "브이월드 주소"})
    monkeypatch.setattr(fetch, "land_characteristics",
                        lambda *args, **kwargs: {"status": "ok", "area_m2": 332.9, "land_category": "대",
                                                 "official_price_per_m2": 25_190_000})
    monkeypatch.setattr(fetch, "land_use",
                        lambda *args, **kwargs: {"status": "ok", "zoning": ["도시지역", "일반상업지역", "기타지역"],
                                                 "district_plan": ["지구단위계획구역"]})
    monkeypatch.setattr(fetch, "building_register", lambda *args, **kwargs: {"status": "error"})
    prop = load_property(autofill(address, assumptions))
    assert prop.site.parcels[0].lot == "678-8"
    assert prop.site.zoning == "도시지역 / 일반상업지역 / 기타지역"
    assert prop.site.district_plan == "지구단위계획구역"
    findings = [warning for warning in check(prop) if warning["code"] in ("C1", "C11")]
    assert findings == [{
        "code": "C11", "severity": "warn", "declared": "826-7", "computed": "678-8",
        "message": "직접 입력값이 공공데이터와 다릅니다(site.parcels[0].lot) — 조회값 사용",
    }]


def test_failed_lookup_and_null_fields_do_not_create_mismatches(fake_api, monkeypatch):
    monkeypatch.setattr(fetch, "land_characteristics",
                        lambda *args, **kwargs: {"status": "error", "area_m2": 185, "official_price_per_m2": None})
    monkeypatch.setattr(fetch, "land_use",
                        lambda *args, **kwargs: {"status": "ok", "zoning": [], "district_plan": []})
    data = autofill(ADDRESS, _report_assumptions(site={
        "parcels": [{"lot": "42-7", "area_m2": 80, "official_price_per_m2": 123}], "zoning": "직접 입력",
    }))
    parcel, = data["site"]["parcels"]
    assert (parcel["area_m2"], parcel["official_price_per_m2"], data["site"]["zoning"]) == (80, 123, "직접 입력")
    assert parcel["source"]["area_m2"] == parcel["source"]["official_price_per_m2"] == "수기"
    assert "source_mismatches" not in data["references"]


@pytest.mark.parametrize(("status", "title", "has_existing"), [
    ("ok", {"approval_date": "19801215", "above_floors": 5, "below_floors": None}, True),
    ("ok", {"approval_date": None, "above_floors": None, "below_floors": None}, False),
    ("error", {"approval_date": "19801215", "above_floors": 5, "below_floors": 1}, False),
])
def test_existing_building_omits_null_fields_and_failed_lookups(fake_api, monkeypatch, status, title, has_existing):
    monkeypatch.setattr(fetch, "building_register",
                        lambda *args, **kwargs: {"status": status, "title": title, "source": "건축HUB",
                                                 "floors": [{"name": "1층", "level": "above",
                                                             "area_m2": 80, "use": "업무시설"}]})
    data = autofill(ADDRESS, _report_assumptions(building={
        "floors": [{"name": "계획 1층", "level": "above", "area_m2": 80, "use": "업무시설"}],
    }))
    existing = data["references"].get("existing_building")
    assert bool(existing) == has_existing
    if has_existing:
        assert "below_floors" not in existing and "floor_count" not in existing
        assert "1980-12-15 사용승인" in render_html(load_property(data))


@pytest.mark.parametrize(("zoning", "address", "limits"), [
    ("도시지역 / 일반상업지역 / 가로구역별 높이 제한", "서울 강남구 시험동", (60, 800)),
    ("도시지역 / 제2종일반주거지역(7층이하)", "서울특별시 강남구 시험동", (60, 200)),
    ("준주거지역 / 제3종일반주거지역", "서울 강남구 시험동", (50, 250)),
    ("중심상업지역", "서울 종로구 시험동", (60, 800)),
    ("일반상업지역", "서울특별시 중구 시험동", (60, 600)),
    ("근린상업지역", "서울 중구 시험동", (60, 500)),
    ("유통상업지역", "서울 중구 시험동", (60, 600)),
    ("일반상업지역", "부산광역시 중구 시험동", (80, 1300)),
])
def test_zoning_table_matches_combined_names_and_downtown_exception(zoning, address, limits):
    result = zoning_limits(zoning, address)
    assert (result["coverage_limit_pct"], result["far_base_pct"]) == limits
    if address.startswith("서울") and "강남구" not in address and not zoning.startswith("유통"):
        assert "도심부 예외(4대문 안 여부 확인)" in result["source"]["far_base_pct"]["note"]
    else:
        assert "도심부 예외" not in result["source"]["far_base_pct"]["note"]
    assert zoning_limits("미분류지역", address) == {}


def test_autofill_adds_confirmed_seoul_rules_and_preserves_other_limits(fake_api):
    data = autofill("서울 강남구 시험동 42-7", _report_assumptions(site={
        "coverage_limit_pct": 60, "far_limit_pct": 880, "height_limit_m": 90,
    }))
    site = data["site"]
    assert (site["coverage_limit_pct"], site["far_base_pct"], site["far_limit_pct"], site["height_limit_m"]) == (60, 800, 880, 90)
    assert site["source"]["coverage_limit_pct"]["manual_match"] is True
    assert site["source"]["far_limit_pct"] == site["source"]["height_limit_m"] == "수기"
    assert "source_mismatches" not in data["references"]
    report = render_html(load_property(data))
    assert ('용적률 기준 / 허용</th><td><span class="got" '
            'title="서울특별시 도시계획조례(용도지역 기준) · 제55조 용적률">800%</span> / '
            '<span class="not-got">880%</span>') in report
    assert 'title="서울특별시 도시계획조례(용도지역 기준) · 제54조 건폐율">60%' in report


def test_non_seoul_zoning_caps_are_faint_with_ordinance_note(fake_api):
    data = autofill("부산 중구 시험동 42-7", _report_assumptions())
    site = data["site"]
    assert (site["coverage_limit_pct"], site["far_base_pct"]) == (80, 1300)
    assert site["source"]["far_base_pct"]["kind"] == "법정상한"
    assert "far_limit_pct" not in site and "height_limit_m" not in site
    report = render_html(load_property(data))
    assert ('용적률 기준 / 허용</th><td><span class="not-got" '
            'title="국토계획법 시행령 상한(시·군 조례 확인 필요) · 제85조 용적률">1,300%') in report


@pytest.mark.parametrize(("address", "baseline", "source_kind"), [
    ("서울 강남구 시험동 42-7", 800, "공공"), ("부산 중구 시험동 42-7", 1300, "법정상한"),
])
def test_manual_zoning_limits_override_different_baseline_with_c11(fake_api, address, baseline, source_kind):
    data = autofill(address, _report_assumptions(site={"far_base_pct": 700}))
    assert data["site"]["far_base_pct"] == 700 and data["site"]["source"]["far_base_pct"] == "수기"
    mismatch, = data["references"]["source_mismatches"]
    assert (mismatch["manual"], mismatch["public"], mismatch["used"], mismatch["source_kind"]) == (
        700, baseline, "manual", source_kind)
    prop = load_property(data)
    finding, = [row for row in check(prop) if row["code"] == "C11"]
    assert finding["message"].endswith("— 직접 입력값 사용")
    article = "제55조" if source_kind == "공공" else "제85조"
    assert article in render_html(prop)


def test_rules_require_successful_zoning_lookup(fake_api, monkeypatch):
    monkeypatch.setattr(fetch, "land_characteristics",
                        lambda *args, **kwargs: {"status": "error", "area_m2": 185, "zoning": "일반상업지역"})
    monkeypatch.setattr(fetch, "land_use", lambda *args, **kwargs: {"status": "error", "zoning": ["일반상업지역"]})
    site = autofill("서울 강남구 시험동 42-7", _report_assumptions(
        site={"zoning": "일반상업지역"},
    ))["site"]
    assert "coverage_limit_pct" not in site and "far_base_pct" not in site


@pytest.mark.parametrize("legacy_exists", [True, False])
def test_land_v2_authentication_failure_reuses_legacy_success(fake_api, monkeypatch, legacy_exists):
    path = fetch.CACHE_DIR / f"{PNU}.json"
    legacy = {"status": "ok", "source": "기존 토지특성", "fetched_at": "2025-01-15T09:00:00+09:00", "reason": None,
              "area_m2": 332.9, "land_category": "대", "official_price_per_m2": 25_190_000}
    if legacy_exists:
        path.parent.mkdir()
        path.write_text(json.dumps({"land": legacy}))
    calls = []

    def request(url, timeout):
        calls.append(url)
        return io.BytesIO(b'{"resultCode":"INCORRECT_KEY"}')

    monkeypatch.setattr(fetch.urllib.request, "urlopen", request)
    result = fetch.land_characteristics(PNU, refresh=True)
    assert len(calls) == 1
    if legacy_exists:
        assert result == {**legacy, **dict.fromkeys(fetch.LAND_EXTRA_FIELDS)}
        assert json.loads(path.read_text()) == {"land": legacy}
    else:
        assert result["status"] == "error"
        assert "INCORRECT_KEY" in result["reason"]
        assert not path.exists()


@pytest.mark.parametrize("failure", ["partial", "error", "missing_key"])
@pytest.mark.parametrize("legacy_exists", [True, False])
def test_building_v2_failure_reuses_legacy_success(fake_api, monkeypatch, failure, legacy_exists):
    path = fetch.CACHE_DIR / f"{PNU}.json"
    legacy = {"status": "ok", "source": "기존 건축HUB", "fetched_at": "2025-01-15T09:00:00+09:00",
              "reason": None, "title": {"total_area_m2": 500}, "floors": [], "unavailable": {}}
    if legacy_exists:
        path.parent.mkdir()
        path.write_text(json.dumps({"building": legacy}))
    mock_request = fetch.urllib.request.urlopen
    if failure == "missing_key":
        monkeypatch.delenv("DATA_GO_KR_KEY")

    def request(url, timeout):
        if failure == "partial" and urlsplit(url).path.endswith("getBrTitleInfo"):
            return mock_request(url, timeout)
        return io.BytesIO(b'{"response":{"header":{"resultCode":"22","resultMsg":"LIMIT EXCEEDED"}}}')

    monkeypatch.setattr(fetch.urllib.request, "urlopen", request)
    result = fetch.building_register(PNU)
    if legacy_exists:
        extras = (*fetch.BUILDING_EXTRA_TEXT_FIELDS, *fetch.BUILDING_EXTRA_MEASUREMENTS, *fetch.BUILDING_EXTRA_COUNTS)
        assert result == {**legacy, "title": {**legacy["title"], **dict.fromkeys(extras)}}
        assert json.loads(path.read_text()) == {"building": legacy}
    else:
        assert result["status"] == failure
        assert not path.exists()


@pytest.mark.parametrize(("address", "code"), [
    ("서울시 중구 세종대로 1", "11140"),
    ("부산시 중구 중앙대로 1", "26110"),
    ("부산시 동구 중앙대로 1", "26170"),
    ("강원도 고성군 간성읍", "51820"),
    ("전라북도 전주시 완산구", "52111"),
    ("충북 청주시 상당구", "43111"),
    ("경남 고성군 고성읍", "48820"),
    ("중구 중앙대로 1", None),
])
def test_property_trade_code_normalizes_province(address, code):
    assert fetch.property_trade_code(None, None, address) == code


def test_ledger_snapshot_preserves_form_sources_and_area_mismatch(fake_api):
    from feasibility.calc import calculate
    from feasibility.ledgers import render_ledgers
    from feasibility.render_form import render_form

    data = autofill(ADDRESS, _report_assumptions(building={"total_area_m2": 999}))
    assert data["references"]["building_title"]["total_area_m2"] == 475
    assert data["references"]["building_floors"]
    prop = load_property(data)
    mismatch, = [row for row in check(prop) if row["code"] == "C11"]
    assert (mismatch["declared"], mismatch["computed"]) == (999, 475)
    sheet = render_form(data, calculate(prop), screen=True)
    assert re.search(r'<span class="got"[^>]*>185(?:\.00)? ㎡</span>', sheet)
    assert "475" in render_ledgers(data)
