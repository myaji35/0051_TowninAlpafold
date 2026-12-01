import json
import re
from io import BytesIO
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest

from feasibility import web
from feasibility.studio import analyze

HOTEL = "yeoksam_hotel_mg_2026-11-24.json"
OFFICE = "sample_office_lease.json"
YIELDS = (
    "before_interest_on_cost_pct",
    "after_interest_on_cost_pct",
    "after_interest_on_equity_pct",
)


def _preset(name):
    return json.loads((web.PRESETS_DIR / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize(("name", "total"), [(HOTEL, 30_295_800_000), (OFFICE, 1_050_000_000)])
def test_analyze_preset(name, total):
    result = analyze(_preset(name))
    assert result["costs"]["total"] == pytest.approx(total)
    expected = result["annual"]["before_interest"] / total * 100
    assert result["yields"][YIELDS[0]] == pytest.approx(expected)
    expected_after = result["annual"]["net"] / total * 100
    assert result["yields"][YIELDS[1]] == pytest.approx(expected_after)
    assert result["yields"][YIELDS[2]] == pytest.approx(
        result["annual"]["net"] / (total - sum(result["loans"])) * 100
    )
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("data", [{}, {"meta": {"asset_type": "invalid"}}, None])
def test_analyze_invalid_input(data):
    result = analyze(data)
    assert set(result) == {"error"}
    assert any("가" <= char <= "힣" for char in result["error"])


@pytest.fixture
def server(tmp_path):
    return SimpleNamespace(server_port=8765, output_root=tmp_path / "out",
                           presets_dir=web.PRESETS_DIR, base_path="/feasibility", public_origin=None)


def _request(server, method, path, body=b"", headers=None):
    # Exercise HTTP parsing and routing without opening a network socket.
    if isinstance(body, str):
        body = body.encode("utf-8")
    headers = {"Host": f"127.0.0.1:{server.server_port}", "Content-Length": str(len(body)), **(headers or {})}
    head = [f"{method} {path} HTTP/1.1", *(f"{key}: {value}" for key, value in headers.items()), "", ""]
    source = BytesIO("\r\n".join(head).encode("ascii") + body)
    output = BytesIO()

    class Handler(web.ReviewHandler):
        def setup(self):
            self.rfile = source
            self.wfile = output

        def finish(self):
            self.wfile.flush()

    Handler(None, ("127.0.0.1", 1), server)
    head, body = output.getvalue().split(b"\r\n\r\n", 1)
    return int(head.split()[1]), body.decode("utf-8")


def _post(server, path, data, headers=None):
    return _request(server, "POST", path, json.dumps(data), {"Content-Type": "application/json", **(headers or {})})


def test_studio_page_and_presets(server):
    status, page = _request(server, "GET", "/studio")
    assert status == 200 and "HappyBD" in page
    assert 'name="studio-base" content="/feasibility"' in page
    assert HOTEL in page and OFFICE in page
    assert 'href="/feasibility/studio"' in _request(server, "GET", "/")[1]
    status, body = _request(server, "GET", "/api/preset?" + urlencode({"name": OFFICE}))
    assert status == 200 and json.loads(body) == _preset(OFFICE)
    assert _request(server, "GET", "/api/preset?name=../sample_office_lease.json")[0] == 404


def test_studio_land_area_is_in_variables_panel(server):
    status, page = _request(server, "GET", "/studio")
    assert status == 200
    registration = page.split('aria-labelledby="registration-heading">', 1)[1].split("</section>", 1)[0]
    variables = page.split('aria-labelledby="variables-heading">', 1)[1].split("</section>", 1)[0]
    assert "물건 이름" not in registration
    assert "토지 면적" not in registration
    assert 'id="variables"' in variables
    assert '$("variables").append(group)' in page
    render_variables = page.split("function renderVariables() {", 1)[1]
    assert re.search(r'const land = fieldset\("대지"\);.*?numeric\(land, "토지 면적\(㎡\)"',
                     render_variables.split('fieldset("매입")', 1)[0], re.DOTALL)
    assert 'id="name"' not in page and '$("name")' not in page
    assert "site-input" not in page


def test_studio_analysis_tabs_and_evaluation_dialog(server):
    status, page = _request(server, "GET", "/studio")
    assert status == 200
    tablist = re.search(r'<div role="tablist"[^>]*>(.*?)</div>', page, re.DOTALL)
    assert tablist is not None
    tabs = re.findall(r'<button role="tab"[^>]*aria-controls="([^"]+)"[^>]*>([^<]+)</button>', tablist[1])
    assert tabs == [
        ("business-panel", "사업성"),
        ("trades-panel", "주변 실거래 시세"),
        ("district-panel", "상권분석"),
        ("permitting-panel", "용도변경·인허가"),
    ]
    for panel, _ in tabs:
        assert re.search(rf'<section id="{panel}"[^>]*role="tabpanel"', page)
    business = page.split('<section id="business-panel"', 1)[1].split('<section id="trades-panel"', 1)[0]
    assert re.search(r'<iframe id="business-form"[^>]*sandbox="allow-scripts" srcdoc=""', business)
    assert business.index('id="summary-strip"') < business.index('id="business-form"')
    assert business.index('id="business-form"') < business.index('id="comparison"') < business.index('id="warnings"')
    assert "사업비 구성" not in business and "연 수익 구조" not in business
    assert re.search(r'<button[^>]*aria-haspopup="dialog"[^>]*>물건평가 의뢰 · 1건 30만원</button>', page)
    dialog = re.search(r'<dialog id="evaluation-dialog"[^>]*>(.*?)</dialog>', page, re.DOTALL)
    assert dialog is not None
    assert "정식 평가는 담당자가 자료를 확인해 작성합니다. 의뢰 접수 기능은 준비 중입니다." in dialog[1]
    assert not re.search(r'<(?:input|textarea|select)\b|contenteditable', dialog[1])
    assert "주소를 넣으면 바로 분석합니다" in page


def test_analyze_permitting_checks(server):
    data = _preset(OFFICE)
    data["site"].update(zoning="일반상업지역", coverage_limit_pct=60, far_base_pct=50,
                        far_limit_pct=65, height_limit_m=40)
    data["building"]["footprint_m2"] = 320
    data["declared"] = {"coverage_pct": 60}
    status, body = _post(server, "/api/analyze", data)
    assert status == 200
    result = json.loads(body)
    assert result["permitting"] == {
        "zoning": "일반상업지역",
        "coverage_limit_pct": 60,
        "far_base_pct": 50,
        "far_limit_pct": 65,
        "height_limit_m": 40,
        "coverage_pct": 64,
        "far_pct": pytest.approx(66.116),
        "coverage_estimated": False,
    }
    warnings = {warning["code"]: warning for warning in result["warnings"]}
    assert warnings["C8"]["declared"] == {"용적률": 65, "건폐율": 60}
    assert warnings["C10"]["computed"] == {"건폐율": 64}


def test_analyze_trade_comparison_from_input():
    data = _preset(OFFICE)
    assert "reason" in analyze(data)["trade_comparison"]
    data["references"] = {"trade_prices": {"status": "ok", "trades": [
        {"date": "2026-01-01", "land_area_m2": 500, "amount": 1_000_000_000},
        {"date": "2026-02-01", "land_area_m2": 500, "amount": 2_000_000_000},
    ]}}
    comparison = analyze(data)["trade_comparison"]
    assert comparison["count"] == 2
    assert comparison["period"] == ("2026-01", "2026-02")
    assert comparison["q1"] < comparison["median"] < comparison["q3"]
    assert comparison["purchase_ratio"] == pytest.approx(1.5)
    assert comparison["exit_ratio"] == pytest.approx(comparison["median"] / comparison["exit_unit_price"])


def test_analyze_post(server):
    status, body = _post(server, "/api/analyze", _preset(OFFICE))
    assert status == 200 and json.loads(body) == analyze(_preset(OFFICE))
    status, body = _post(server, "/api/analyze", {})
    assert status == 200 and "error" in json.loads(body)


@pytest.mark.parametrize("path", ["/api/form", "/feasibility/api/form"])
def test_form_renders_screen_sheet_with_personal_fields_blank(server, path, tmp_path):
    data = _preset(HOTEL)
    data["meta"].update(author="private-author", contact="010-1234-5678",
                        company="private-company", client="private-client")
    data["references"] = {"registry": {"summary": {
        "current_owner": ["private-owner"],
        "live_mortgages": [{"creditor": "private-creditor", "max_claim": 987_654_321}],
    }}}
    photo = tmp_path / "private.png"
    photo.write_bytes(b"private-photo")
    data["site"]["photo"] = str(photo)
    status, body = _post(server, path, data)
    assert status == 200
    for label in ("프로젝트 타당성분석 자료표", "토지 / 건물 현황", "부동산 매입현황",
                  "사업비", "자금조달", "예상 운영손익", "예상 매각손익", "ARR", "ADR", "OCC"):
        assert label in body
    assert 'id="map"' in body
    assert 'class="got"' in body and 'class="not-got"' in body
    assert "303.0 억원" in body
    assert body.count("HappyBD") == 3
    assert '<th>TEL</th><td colspan="2"></td>' in body
    for label in ("소유자", "저당권"):
        assert f'<th>{label}</th><td colspan="7"></td>' in body
    for private in ("private-", "010-1234-5678", "data:image/png;base64,"):
        assert private not in body


def test_form_uses_current_purchase_price(server):
    data = _preset(HOTEL)
    data["acquisition"]["price"] = 25_000_000_000
    status, body = _post(server, "/api/form", data)
    assert status == 200 and "250 억원" in body
    assert _post(server, "/api/form", {})[0] == 400


@pytest.mark.parametrize("headers", [
    {"Origin": "https://example.invalid"},
    {"Sec-Fetch-Site": "cross-site"},
    {"Host": "example.invalid"},
])
@pytest.mark.parametrize("path", ["/api/analyze", "/api/autofill", "/api/form"])
def test_studio_post_security(server, path, headers):
    assert _post(server, path, {}, headers)[0] == 403


@pytest.mark.parametrize("path", ["/api/analyze", "/api/form"])
def test_studio_post_body_limit_and_json_validation(server, path):
    status, body = _request(server, "POST", path, b"", {"Content-Length": str(1024 * 1024 + 1)})
    assert status == 400 and "1MB" in json.loads(body)["error"]
    assert _request(server, "POST", path, b"{bad")[0] == 400
    assert _post(server, path, [])[0] == 400


def test_autofill_preserves_sources_and_handles_failures(server, monkeypatch):
    address = "가상시 예시동 100-1"
    public = {"kind": "공공", "status": "ok", "source": "시험 자료"}
    prop = _preset(OFFICE)
    prop["site"]["parcels"][0]["source"] = {"area_m2": public}

    def lookup(received, assumptions):
        assert received == address
        assert assumptions["meta"] == {"asset_type": "office", "scheme": "hold"}
        return prop

    payload = {"address": address, "asset_type": "office", "scheme": "hold"}
    monkeypatch.setattr(web, "autofill", lookup)
    status, body = _post(server, "/api/autofill", payload)
    assert status == 200 and json.loads(body) == prop
    assert analyze(json.loads(body))["facts"]["land_area"] == {"value": 500, "public": True}

    def fail(*args):
        raise OSError("private backend details")

    monkeypatch.setattr(web, "autofill", fail)
    status, body = _post(server, "/api/autofill", payload)
    assert status == 200 and "직접 입력" in json.loads(body)["error"]
    assert "private backend details" not in body


def test_studio_groups_pagoda_and_compares_original_presets(server):
    status, page = _request(server, "GET", "/studio")
    assert status == 200
    group = page.split('<optgroup label="종로3가역 낙원동 파고다빌딩">', 1)[1].split("</optgroup>", 1)[0]
    names = re.findall(r'<option value="([^"]+)">', group)
    assert len(names) == 4
    assert 'id="comparison"' in page and 'aria-label="안 비교"' in page
    status, body = _post(server, "/api/compare", {"presets": names})
    assert status == 200
    for name, row in zip(names, json.loads(body), strict=True):
        data = _preset(name)
        result = analyze(data)
        assert row == {"scenario": data["meta"]["scenario"], "total": result["costs"]["total"],
                       "equity": data["financing"]["equity"], "annual_net": result["annual"]["net"],
                       "yields": result["yields"], "exit_profit": result["exit"]["gross_profit"]}


@pytest.mark.parametrize("names", [
    ["mz_pagoda_remodel.json", "../mz_pagoda_split-b.json"],
    ["mz_pagoda_remodel.json", "mz_yeoksam-goodpeople_yeoksam.json"],
    ["mz_pagoda_remodel.json", "mz_pagoda_remodel.json"],
    ["mz_pagoda_remodel.json", {}],
])
def test_compare_rejects_invalid_preset_lists(server, names):
    assert _post(server, "/api/compare", {"presets": names})[0] == 400


def test_compare_uses_studio_post_origin_check(server):
    names = ["mz_pagoda_remodel.json", "mz_pagoda_split-b.json"]
    assert _post(server, "/api/compare", {"presets": names}, {"Origin": "https://elsewhere.test"})[0] == 403


def test_analyze_integrates_district_and_non_lodging_conversion(tmp_path, monkeypatch):
    from feasibility import studio
    from feasibility.district import DistrictData

    report = tmp_path / "vacancy" / "1111010100" / "stores.json"
    report.parent.mkdir(parents=True)
    report.write_text(json.dumps({"items": [{
        "bizesId": "1", "bizesNm": "지역 호텔", "indsLclsNm": "숙박", "lat": 37.5, "lon": 127.0,
    }]}), encoding="utf-8")
    monkeypatch.setattr(studio, "district_data", DistrictData(tmp_path))
    data = _preset(OFFICE)
    data["site"].update(latitude=37.5, longitude=127.0, zoning="일반상업지역")
    data["building"]["main_use"] = "판매시설"
    data["building"]["floors"][0].update(rooms=20, source={"current_use": ["업무시설"]})
    result = analyze(data)

    assert result["district"]["radii"][0]["nearest_lodging"] == [{"name": "지역 호텔", "distance_m": 0}]
    review = result["lodging_review"]
    assert review["title"] == "숙박 전환 시 인허가 검토"
    assert review["rooms"] == 20
    assert review["room_floors"][0]["gross_area_per_room_m2"] == data["building"]["floors"][0]["area_m2"] / 20
    assert "업무시설" in review["current_uses"]
    assert "용도변경 허가" in review["rows"][0]["procedures"]
    assert {"학교 교육환경보호구역", "주차 설치 기준", "소방 및 피난 기준"} == set(review["site_checks"])
