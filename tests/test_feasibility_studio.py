import json
import os
import re
from io import BytesIO
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest

from feasibility import web
from feasibility.district import DistrictData
from feasibility.fetch import _trade_scope
from feasibility.map_data import MapData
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
    assert 'id="preset"' not in page
    assert 'id="save"' not in page
    assert 'id="example">전국 지도에서 예시 물건 보기</button>' in page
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
    nav = re.search(r'<nav class="studio-nav"[^>]*>(.*?)</nav>', page, re.DOTALL)
    assert nav is not None
    assert re.findall(r'<a [^>]*href="([^"]+)"[^>]*>([^<]+)</a>', nav[1]) == [
        ("#map", "전국 지도"), ("#analysis", "물건 분석"),
    ]
    assert re.search(r'id="map-menu"[^>]*aria-current="page"', nav[1])
    assert re.search(r'<main id="analysis-view"[^>]* hidden>', page)
    map_view = page.split('<main id="map-panel"', 1)[1].split("</main>", 1)[0]
    assert all(f'id="{id_}"' in map_view for id_ in ("map-filters", "nationwide-map", "map-ranks"))
    assert tabs == [
        ("business-panel", "사업성"),
        ("records-panel", "공적 장부"),
        ("trades-panel", "주변 실거래 시세"),
        ("district-panel", "상권분석"),
        ("permitting-panel", "용도변경·인허가"),
    ]
    assert re.search(r'id="business-tab"[^>]*aria-selected="true"', tablist[1])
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
        "height_limit_m": None,
        "height_display": {"height_base_m": "미확인(고시문 미확보)", "height_limit_m": "미확인(고시문 미확보)"},
        "coverage_pct": 64,
        "far_pct": pytest.approx(66.116),
        "coverage_estimated": False,
    }
    warnings = {warning["code"]: warning for warning in result["warnings"]}
    assert warnings["C8"]["declared"] == {"용적률": 65, "건폐율": 60}
    assert warnings["C10"]["computed"] == {"건폐율": 64}


def test_analyze_verified_height(server):
    data = _preset(OFFICE)
    data["site"].update(height_limit_m=40, source={"height_limit_m": {
        "kind": "공공", "status": "ok", "source": "가상고시", "notice_date": "2025-01-01",
        "url": "https://example.org/notice", "note": "결정도 A구역"}})
    status, body = _post(server, "/api/analyze", data)
    assert status == 200
    permit = json.loads(body)["permitting"]
    assert permit["height_limit_m"] == 40
    assert permit["height_display"]["height_limit_m"].startswith("40m(가상고시")


def test_preset_hides_unverified_heights(server):
    status, body = _request(server, "GET", "/api/preset?" + urlencode({"name": HOTEL}))
    assert status == 200
    site = json.loads(body)["site"]
    assert site["height_base_m"] is None and site["height_limit_m"] is None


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
    prop["site"].update(height_base_m=60, height_limit_m=90)
    prop["site"]["parcels"][0]["source"] = {"area_m2": public}

    def lookup(received, assumptions):
        assert received == address
        assert assumptions["meta"] == {"asset_type": "office", "scheme": "hold"}
        return prop

    payload = {"address": address, "asset_type": "office", "scheme": "hold"}
    monkeypatch.setattr(web, "autofill", lookup)
    status, body = _post(server, "/api/autofill", payload)
    prop["site"].update(height_base_m=None, height_limit_m=None)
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
    groups = page.split('<template id="preset-groups">', 1)[1].split("</template>", 1)[0]
    group = groups.split('<optgroup label="종로3가역 낙원동 파고다빌딩">', 1)[1].split("</optgroup>", 1)[0]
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


def test_import_xls_upload(server, monkeypatch):
    body = bytes.fromhex("D0CF11E0") + b"workbook"
    sheets = [_preset(OFFICE), _preset(HOTEL)]
    calls = []

    def read_workbook(contents):
        calls.append(contents)
        return sheets

    monkeypatch.setattr(web.import_xls, "import_workbook", read_workbook)
    path = "/feasibility/api/import-xls"
    assert _request(server, "POST", path, b"not xls")[0] == 400
    assert _request(server, "POST", path, body, {"Content-Length": str(web.MAX_XLS_BYTES + 1)})[0] == 400
    assert _request(server, "POST", path, body, {"Content-Length": str(len(body) + 1)})[0] == 400
    assert _request(server, "POST", path, body, {"Origin": "https://example.org"})[0] == 403
    assert not calls
    status, response = _request(server, "POST", path, body)
    sheets[1]["site"].update(height_base_m=None, height_limit_m=None)
    assert status == 200 and json.loads(response) == sheets
    assert calls == [body]


def test_import_xls_without_xlrd(server, monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "xlrd", None)
    status, body = _request(server, "POST", "/api/import-xls", bytes.fromhex("D0CF11E0"))
    assert status == 501
    assert json.loads(body) == {"error": "서버에 xlrd 가 설치되지 않았습니다"}


def test_scenario_and_excel_controls(server):
    _, page = _request(server, "GET", "/studio")
    assert '<button id="add-scenario">안 추가</button>' in page
    assert '<button id="import-xls">자료표 엑셀(.xls) 올리기</button>' in page
    assert 'id="xls-file" type="file" accept=".xls"' in page
    assert "운영자가 실거래 자료를 준비하면 표시됩니다" in page


@pytest.mark.parametrize("site_fields", [
    {"address": "서울 강남구 역삼동 678-8"},
    {"address": "사용자 주소", "lawd_cd": "11680"},
])
def test_analyze_uses_trade_cache_without_network(tmp_path, monkeypatch, site_fields):
    from feasibility import fetch

    monkeypatch.setattr(fetch, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(fetch, "_request", lambda *a, **kw: pytest.fail("실거래 네트워크 호출"))
    data = _preset(OFFICE)
    data["site"].update(site_fields)
    missing = analyze(data)["trade_comparison"]
    assert not missing["has_cache"] and not missing["recent_trades"]

    trades = [{"date": f"2026-01-{day:02}", "land_area_m2": 500, "amount": day * 100_000_000,
               "use": "업무", "private": "공개 금지"} for day in range(1, 13)]
    trades += [{"date": "2026-02-01", "land_area_m2": None, "amount": 100_000_000}]
    identifier = fetch._hash("11680|")
    (tmp_path / f"{identifier}.json").write_text(json.dumps({
        "trades:12": {"status": "ok", "trades": trades}
    }), encoding="utf-8")
    comparison = analyze(data)["trade_comparison"]
    assert comparison["has_cache"] and comparison["count"] == 12
    recent = comparison["recent_trades"]
    assert [row["date"] for row in recent] == [f"2026-01-{day:02}" for day in range(12, 2, -1)]
    assert recent[0] == {"date": "2026-01-12", "land_area_m2": 500,
                         "unit_price": pytest.approx(1_200_000_000 / (500 / 3.3058)), "use": "업무"}


def test_prefetch_presets_fetches_each_known_district_once(monkeypatch):
    from feasibility import prefetch_trades

    calls = []

    def fetch_trades(code, *, refresh):
        calls.append((code, refresh))
        return {"status": "ok", "trades": []}

    monkeypatch.setattr(prefetch_trades, "trade_prices", fetch_trades)
    assert prefetch_trades.main(["--presets"]) == 0
    assert calls == [("11110", True), ("11620", True), ("11680", True)]


@pytest.mark.parametrize(("defect", "script"), [
    ("studio-navigation", """
        initializeStudioView();
        assert.equal(window.location.hash, "#map");
        assert.equal($("analysis-view").hidden, true);
        assert.equal($("map-menu").attrs["aria-current"], "page");
        assert.equal(mapShows, 1);

        await openProperty({type:"예시 물건", id:"example.json"});
        assert.equal(window.location.hash, "#analysis");
        assert.equal($("map-panel").hidden, true);
        assert.equal($("analysis-menu").attrs["aria-current"], "page");
        assert.equal(activeTab, $("business-tab"));
        assert.equal(mapShows, 1);

        window.location.hash = "#map";
        window.hashchange();
        assert.equal($("map-panel").hidden, false);
        assert.equal(mapShows, 2);

        $("map-search").value = "지도에서 검색한 주소";
        $("map-search-form").onsubmit({preventDefault() {}});
        await $("autofill").clickTask;
        assert.equal(window.location.hash, "#analysis");
        assert.equal(activeTab, $("business-tab"));
        assert.equal(property.site.address, "지도에서 검색한 주소");

        window.location.hash = "#map";
        window.hashchange();
        openSaved(seed());
        assert.equal(window.location.hash, "#analysis");
        assert.equal(activeTab, $("business-tab"));

        initializeStudioView();
        assert.equal($("analysis-view").hidden, false);
        window.location.search = "?start=register";
        window.location.hash = "#map";
        initializeStudioView();
        openEntryLink();
        assert.equal($("analysis-view").hidden, true);
        assert.equal($("address").focused, undefined);
    """),
    ("registration-link", """
        const address = "<img src=x onerror=alert(1)>" + "가".repeat(200);
        const home = "https://townin.net/happyBD";
        window.location.search = new URLSearchParams({start:"register", address, asset:"hotel", home});
        initializeStudioView();
        await openEntryLink();
        assert.equal(window.location.hash, "#analysis");
        assert.equal($("analysis-view").hidden, false);
        assert.equal($("happybd-home").href, home);
        assert.deepEqual($("address").focused, {preventScroll:true});
        assert.deepEqual($("registration").scrolled, {block:"start"});
        assert.equal($("address").classList.has("register-highlight"), true);
        assert.equal(window.timer.delay, 2000);
        window.timer.callback();
        assert.equal($("address").classList.size, 0);
        assert.equal($("address").value, address.slice(0, 200));
        assert.deepEqual(autofillPayload, {
            address:address.slice(0, 200), asset_type:"hotel", scheme:"hold"
        });
        assert.equal(property.operation.revenue.kind, "hotel");
        assert.equal(assetControls[0].checked, true);
        assert.equal(activeTab, $("business-tab"));
    """),
    ("registration-link-desktop", """
        window.wide = true;
        for (const home of ["https://townin.net.evil.test", "https://townin.net@evil.test",
                            "http://townin.net/happyBD", "javascript:alert(1)",
                            "https://townin.net/" + "x".repeat(200)]) {
            window.location.search = new URLSearchParams({start:"register", address:" ",
                                                         asset:"invalid", home});
            initializeStudioView();
            await openEntryLink();
            assert.equal($("happybd-home").href, undefined);
        }
        assert.deepEqual($("address").focused, {preventScroll:true});
        assert.equal($("registration").scrolled, undefined);
        assert.equal(property.meta.asset_type, "office");
        assert.equal(calls.includes("/api/autofill"), false);
        assert.equal(activeTab, $("business-tab"));
    """),
    ("ordinary-studio-link", """
        window.location.search = "?address=ignored&asset=hotel&home=https://townin.net/happyBD";
        openEntryLink();
        assert.equal($("happybd-home").href, "https://townin.net/happyBD");
        assert.equal($("address").value, "");
        assert.equal($("address").focused, undefined);
        assert.equal(property.meta.asset_type, "office");
        assert.equal(calls.includes("/api/autofill"), false);
    """),
    ("rename", """
        seed();
        baseline = null;
        $("saved").children[0].children[1].click();
        assert.equal(records[0].property.meta.scenario, "새 이름");
        assert.equal(property.meta.scenario, "새 이름");
    """),
    ("delete", """
        const first = seed();
        $("add-scenario").onclick();
        const second = selected;
        $("saved").children[0].children[2].click();
        assert.equal(selected, second);
        assert.equal(records.length, 1);
        $("saved").children[0].children[2].click();
        assert.equal(selected, null);
        assert.equal(property.site.address, "");
        assert.equal(property.meta.project_key, undefined);
        assert.equal($("comparison").hidden, true);
        $("address").value = property.site.address = first.address;
        $("add-scenario").onclick();
        assert.deepEqual(records.map(item => item.property.meta.scenario), ["1안", "2안"]);
        assert.notEqual(property.meta.project_key, first.property.meta.project_key);
    """),
    ("delete-switch", """
        const first = seed();
        $("add-scenario").onclick();
        $("saved").children[1].children[2].click();
        assert.equal(selected, first.id);
        assert.equal(property.meta.scenario, "1안");
    """),
    ("add-from-preset", """
        const existing = seed();
        install(existing.property, "preset");
        selected = null;
        $("add-scenario").onclick();
        const added = records.filter(item => item.id !== existing.id);
        assert.deepEqual(added.map(item => item.property.meta.scenario), ["1안", "2안"]);
        assert.equal(added[0].property.meta.project_key, added[1].property.meta.project_key);
        assert.notEqual(added[0].property.meta.project_key, existing.property.meta.project_key);
    """),
    ("autofill", """
        seed();
        await $("autofill").onclick();
        assert.notEqual(selected, null);
        $("address").value = property.site.address = "다른 주소"; // 주소 change 처리 후
        await $("autofill").onclick();
        assert.equal(selected, null);
        assert.equal(property.meta.project_key, undefined);
        assert.equal(property.meta.scenario, undefined);
        assert.equal($("saved").children[0].children[0].attrs["aria-current"], "false");
    """),
    ("asset-chip-selection-and-display-precision", """
        $("assets").onclick({target:assetControls[1]});
        assert.equal(property.references.assumption_sources["meta.asset_type"], "수기");
        property.references.ledger_estimates = {
            source:"추정", construction_cost:9000000,
            hotel_conversion:{area_m2:460, cost_per_pyeong:3500000},
            operations:{hotel:{rooms:9}, office:{area_m2:460}},
        };
        $("assets").onchange({target:assetControls[0]});
        assert.equal(property.meta.asset_type, "hotel");
        assert.equal(property.operation.revenue.rooms, 9);
        assert.equal(property.meta.scheme, "remodel");
        assert.equal($("scheme").value, "remodel");
        assert.equal(property.construction.cost_per_pyeong, 3500000);
        assert.equal(property.construction.area_m2, 460);
        assert.equal(property.references.assumption_sources["construction.area_m2"], "추정");

        const parent = new Element("div");
        let stored = 12501;
        const field = () => parent.children.at(-1).children[0].children[0].children.at(-1);
        const setMoney = numeric(parent, "금액", stored, value => stored = value, moneyInput);
        assert.equal(field().value, "1");
        setMoney(15501);
        assert.equal(field().value, "2");
        assert.equal(stored, 12501);
        field().value = "1.55";
        field().valueAsNumber = 1.55;
        field().validity = {valid:true};
        field().input();
        field().change();
        assert.equal(field().value, "2");
        assert.equal(stored, 15500);
        numeric(parent, "면적", 12.1, () => {}, areaInput);
        assert.equal(field().value, "12.10");
        numeric(parent, "비율", .045, () => {}, rateInput);
        assert.equal(field().value, "4.50");
    """),
    ("comparison", """
        seed();
        $("add-scenario").onclick();
        preset = "a";
        presetGroups.set("a", ["a", "b"]);
        calls.length = 0;
        await renderComparison();
        assert.deepEqual(calls, ["/api/analyze", "/api/analyze"]);
        assert.equal($("comparison-status").textContent, "저장한 입력값 기준");
        selected = null;
        calls.length = 0;
        await renderComparison();
        assert.deepEqual(calls, ["/api/compare"]);
        assert.equal($("comparison-status").textContent, "예시 안의 원본 입력값 기준");
    """),
    ("autosave", """
        $("address").value = "자동 등록 주소";
        await $("autofill").onclick();
        assert.equal(records.length, 0);
        assert.equal(timer.delay, 1000);
        const outdated = timer;
        edit(() => property.acquisition.price = 100);
        edit(() => property.acquisition.price = 200);
        assert.equal(outdated.cancelled, true);
        await outdated.callback();
        assert.equal(records.length, 0);
        await timer.callback();
        assert.equal(records.length, 1);
        const id = selected;
        assert.equal(records[0].property.acquisition.price, 200);
        assert.equal(JSON.parse(stored)[0].id, id);
        assert.equal($("save-status").textContent, "저장됨");
        await $("autofill").onclick();
        await timer.callback();
        assert.equal(records.length, 1);
        assert.equal(selected, id);
        await openProperty({type:"의뢰 물건", id:"map-1"});
        await timer.callback();
        assert.equal(records.length, 2);
        const mapId = selected;
        assert.equal(records[0].address, "지도 물건");
        await openProperty({type:"의뢰 물건", id:"map-1"});
        await timer.callback();
        assert.equal(records.length, 2);
        assert.equal(selected, mapId);
    """),
    ("example-autosave", """
        $("example").onclick();
        assert.equal(window.location.hash, "#map");
        assert.equal($("analysis-view").hidden, true);
        assert.equal($("map-show-properties").checked, true);
        await openProperty({type:"예시 물건", id:"example.json"});
        assert.equal(timer.delay, 300);
        await timer.callback();
        assert.equal(records.length, 0);
        edit(() => property.acquisition.price = 0);
        await timer.callback();
        assert.equal(records.length, 0);
        edit(() => property.acquisition.price = 300);
        assert.equal(timer.delay, 1000);
        await timer.callback();
        assert.equal(records.length, 1);
        assert.equal(records[0].property.meta.project_key, undefined);
        assert.equal(records[0].property.acquisition.price, 300);
        await loadPreset("example.json");
        await timer.callback();
        assert.equal(records[0].property.acquisition.price, 300);
        edit(() => property.acquisition.price = 400);
        await timer.callback();
        assert.equal(records.length, 1);
        assert.equal(records[0].property.acquisition.price, 400);
    """),
    ("analysis-failure", """
        await loadPreset("example.json");
        failAnalysis = true;
        edit(() => property.acquisition.price = 42);
        await assert.rejects(timer.callback(), /analysis failed/);
        assert.equal(records.length, 0);
        failAnalysis = false;
        edit(() => property.acquisition.price = 43);
        await timer.callback();
        assert.equal(records[0].property.acquisition.price, 43);
    """),
    ("excel-autosave", """
        const upload = async () => {
            $("xls-file").files = [{size:100}];
            const task = $("xls-file").onchange();
            await Promise.resolve();
            assert.equal(timeout.delay, 1000);
            timeout.callback();
            await task;
        };
        await upload();
        assert.equal(records.length, 2);
        const ids = records.map(record => record.id);
        assert.equal($("save-status").textContent, "저장됨");
        await upload();
        assert.deepEqual(records.map(record => record.id), ids);
    """),
    ("recent-trades", """
        const sample = {count:2, period:["2026-01", "2026-02"], q1:1e5, q3:3e5, median:2e5,
            recent_trades:[{date:"small", land_area_m2:32.99}, {date:"kept", land_area_m2:33}]};
        renderTrade(sample);
        const content = JSON.stringify($("recent-trades").children);
        assert.match(content, /대지 33㎡ 미만 1건 제외/);
        assert.doesNotMatch(content, /"small"/);
        assert.match(content, /"kept"/);
        assert.equal(tradeStats[0][1], "2건 · 2026-01 ~ 2026-02");
        assert.equal(tradeStats[2][1], "20만원/평");
    """),
])
def test_studio_client_regressions(server, defect, script):
    import shutil
    import subprocess

    node_path = shutil.which("node")
    if node_path is None:
        pytest.skip("Node.js is required for studio JavaScript tests")
    _, page = _request(server, "GET", "/studio")

    def section(start, end):
        return page[page.index(start):page.index(end, page.index(start))]

    harness = r"""
        const assert = require("node:assert/strict");
        class Element {
            constructor(tag) { this.tag = tag; this.children = []; this.attrs = {}; }
            classList = Object.assign(new Set(), {
                remove(value) { this.delete(value); },
                toggle(value, force) { if (force) this.add(value); else this.delete(value); },
            });
            focus(options) { this.focused = options; }
            scrollIntoView(options) { this.scrolled = options; }
            append(...children) { this.children.push(...children); }
            replaceChildren(...children) { this.children = children; }
            setAttribute(key, value) { this.attrs[key] = value; }
            getAttribute(key) { return this.attrs[key]; }
            click() { this.clickTask = this.onclick(); }
            dispatchEvent(event) { this["on" + event.type]?.(event); }
            addEventListener(action, handler) { this[action] = handler; }
        }
        const elements = new Map();
        const $ = id => {
            if (!elements.has(id)) elements.set(id, new Element(id));
            return elements.get(id);
        };
        const document = {createElement: tag => new Element(tag)};
        const window = {
            prompt: () => "새 이름",
            location: {search:"", hash:""},
            history: {
                pushState: (_, __, hash) => window.location.hash = hash,
                replaceState: (_, __, hash) => window.location.hash = hash,
            },
            addEventListener: (type, handler) => window[type] = handler,
            matchMedia: query => {
                assert.equal(query, "(min-width: 1024px)");
                return {matches:window.wide};
            },
            setTimeout: (callback, delay) => window.timer = {callback, delay},
        };
        $("preset-groups").content = {querySelectorAll: () => []};
        let timeout, stored, pendingForm, failAnalysis;
        const setTimeout = (callback, delay) => timeout = {callback, delay};
        const clearTimeout = task => { if (task) task.cancelled = true; };
        const localStorage = {getItem: () => null, setItem: (_, value) => { stored = value; }};
        const storageKey = "test";
        const copy = data => structuredClone(data);
        const num = String, amount = String, percent = String;
        const status = (id, message) => $(id).textContent = message;
        const assetControls = ["hotel", "office", "retail", "residential", "other"].map(value => ({value}));
        const tabs = [$("business-tab")];
        $("business-tab").setAttribute("aria-controls", "business-panel");
        let tradeStats, mapShows = 0;
        const province = {}, district = {}, properties = [];
        const selectedDistricts = () => [];
        const fillTable = (id, rows) => tradeStats = rows;
        const renderAnalysis = () => {}, renderVariables = () => {};
        const updateDerivedControls = () => {}, showForm = () => {}, clearForm = () => {};
        const requestForm = async () => "";
        const matchMedia = () => ({matches:false});
        function exampleProperty() {
            const data = blankProperty();
            data.site = {address:"지도 물건", parcels:[{area_m2:100}]};
            return data;
        }
        const request = async path => {
            if (path === "/api/import-xls") {
                return ["1안", "2안"].map(scenario => {
                    const data = exampleProperty();
                    data.meta.scenario = scenario;
                    return data;
                });
            }
            if (path === "/api/admin/map/cases/map-1") return exampleProperty();
            assert.match(path, /^\/api\/preset\?/);
            const data = exampleProperty();
            Object.assign(data.meta, {project_key:"sample", scenario:"원본"});
            return data;
        };
        const reportError = (id, error) => { throw error; };
        const calls = [];
        let autofillPayload;
        const post = async (path, payload) => {
            calls.push(path);
            if (path === "/api/autofill") {
                autofillPayload = payload;
                const found = blankProperty();
                found.meta.asset_type = payload.asset_type;
                return {...found, site:{address:payload.address, parcels:[{area_m2:100}]}};
            }
            if (path === "/api/compare") return [{scenario:"예시", yields:{}}];
            if (failAnalysis) throw new Error("analysis failed");
            return {costs:{}, annual:{}, yields:{}, exit:{}};
        };
        function seed() {
            const data = blankProperty();
            data.site.address = "첫 주소";
            Object.assign(data.meta, {project_key:"original", scenario:"1안"});
            const record = projectRecord(data);
            records = [record];
            selected = record.id;
            install(data);
            showSaved();
            return record;
        }
    """
    _, map_script = _request(server, "GET", "/studio-map.js")
    map_open = map_script[map_script.index("async function openProperty("):
                          map_script.index("function refreshMarkers(")]
    map_search = map_script[map_script.index('$("map-search-form").onsubmit'):
                            map_script.index("  return {show, refreshProperties};")]
    client = (
        map_open
        + map_search
        + section("function node(", "function status(")
        + section("function initialRevenue(", "function numeric(")
        + section("function numeric(", "const derivedControls")
        + section("let activeTab = tabs[0];", "function renderTrade(")
        + section("function renderTrade(", "function renderDistrict(")
        + section('$("assets").onchange', '$("autofill").onclick')
        + section('$("autofill").onclick', '$("pdf").onclick')
        + section("function openEntryLink(", "install(blankProperty());\nnationwideMap")
        + "\nnationwideMap = {show: () => mapShows++, refreshProperties() {}};"
        + "\ninstall(blankProperty());\n"
    )
    run = subprocess.run([node_path], input=harness + client + "\n(async () => {" + script + "})();",
                         text=True, capture_output=True, check=False)
    assert run.returncode == 0, f"{defect}\n{run.stderr}"


def test_studio_comparison_table_scrolls_without_wrapped_cells(server):
    _, page = _request(server, "GET", "/studio")
    assert re.search(r'\.table-scroll\{[^}]*overflow-x:auto', page)
    assert re.search(r'\.table-scroll[^{}]*\bth\b[^{}]*\{[^}]*white-space:nowrap', page)
    assert re.search(r'<div class="table-scroll"[^>]*>\s*<table aria-label="안 비교"', page)


def test_server_warms_map_in_background(monkeypatch):
    from threading import Event

    started = Event()
    release = Event()
    finished = Event()

    def summary():
        started.set()
        release.wait(timeout=5)
        finished.set()

    def serve_forever(_server, poll_interval):
        assert poll_interval == 0.01
        assert started.wait(timeout=5)
        assert not finished.is_set()

    monkeypatch.setattr(web.ThreadingHTTPServer, "serve_forever", serve_forever)
    server = web.ReviewServer.__new__(web.ReviewServer)
    server.map_data = SimpleNamespace(summary=summary)
    try:
        server.serve_forever(poll_interval=0.01)
    finally:
        release.set()
    assert finished.wait(timeout=5)


@pytest.fixture
def map_server(server, tmp_path):
    server.map_data = MapData(DistrictData(tmp_path), tmp_path / "feasibility/cache")
    return server


def _write_map_fixture(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    previous = path.stat().st_mtime_ns if path.exists() else None
    path.write_text(json.dumps(data), encoding="utf-8")
    if previous is not None:
        os.utime(path, ns=(previous + 1_000_000_000,) * 2)


def test_map_summary_format_and_cache_invalidation(map_server, tmp_path, monkeypatch):
    source = tmp_path / "vacancy/district/11110/stores.json"
    lodging = {"bizesId": "a", "bizesNm": "숙박시설", "indsLclsNm": "숙박", "ldongNm": "장사동",
               "lat": 37.570043, "lon": 126.990023}
    other = {**lodging, "bizesId": "b", "indsLclsNm": "음식"}
    _write_map_fixture(source, {"signguCd": "11110", "stdrYm": "202611", "items": [lodging, other]})
    _write_map_fixture(tmp_path / "vacancy/runs/1111010100/stores.json",
                       {"stdrYm": "202610", "items": [lodging]})
    identifier, operation = _trade_scope("11110", 12)
    trade_path = map_server.map_data.cache / f"{identifier}.json"
    trade = {"date": "2026-11-28", "amount": 300_000_000, "land_area_m2": 99.174}

    def write_trades(rows):
        _write_map_fixture(trade_path, {operation: {
            "status": "ok", "fetched_at": "2026-12-01T13:00:00+09:00", "trades": rows,
        }})

    def get_summary():
        status, body = _request(map_server, "GET", "/feasibility/api/map/summary")
        assert status == 200
        return json.loads(body)

    def jongno(summary):
        return next(row for row in summary["districts"] if row["code"] == "11110")

    write_trades([trade, {**trade, "amount": 900_000_000}])
    first = get_summary()
    assert set(first) == {"districts", "lodging_dongs"}
    assert len({row["province"] for row in first["districts"]}) == 17
    assert first["lodging_dongs"] == [{"code": "11110", "name": "장사동", "count": 1,
                                      "lat": 37.57, "lon": 126.99}]
    assert jongno(first) == {
        "code": "11110", "province": "서울특별시", "district": "종로구",
        "bounds": jongno(first)["bounds"], "lat": 37.57, "lon": 126.99,
        "trade_count": 2, "median_price_per_pyeong": 20_000_000,
        "lodging_count": 1, "store_count": 2, "trade_date": "2026-12-01", "store_date": "2026-11",
    }
    assert len(jongno(first)["bounds"]) == 4
    assert all(value == round(value, 4) for value in jongno(first)["bounds"])
    assert next(row for row in first["districts"] if row["code"] == "11140")["store_count"] is None

    def fail_aggregate(*args):
        pytest.fail("unchanged data must reuse its cached summary")

    with monkeypatch.context() as patch:
        patch.setattr(MapData, "_aggregate", fail_aggregate)
        assert get_summary() == first
        map_server.map_data = MapData(DistrictData(tmp_path), trade_path.parent)
        assert get_summary() == first
    write_trades([trade])
    with monkeypatch.context() as patch:
        def fail_store_snapshot(*args):
            pytest.fail("trade updates must reuse unchanged store totals")

        patch.setattr("feasibility.map_data._store_snapshot", fail_store_snapshot)
        assert jongno(get_summary())["trade_count"] == 1
    _write_map_fixture(source, {"signguCd": "11110", "stdrYm": "202612", "items": [lodging]})
    updated = get_summary()
    assert jongno(updated)["store_count"] == 1
    assert jongno(updated)["store_date"] == "2026-12"
    assert json.loads(map_server.map_data.summary_path.read_text())["summary"] == updated


@pytest.mark.parametrize("query", ["", "bbox=", "bbox=1,2,3", "bbox=NaN,0,1,2",
                                     "bbox=0,0,1,91", "bbox=3,0,2,1", "bbox=0,0,1,1&bbox=0,0,1,1"])
def test_map_lodging_rejects_invalid_bbox(map_server, query):
    status, body = _request(map_server, "GET", "/api/map/lodging?" + query)
    assert status == 400
    assert json.loads(body)["error"]


def test_map_lodging_caps_results_and_only_returns_public_fields(map_server, tmp_path):
    lodgings = [{"bizesId": str(index), "bizesNm": f"숙박 {index}", "indsMclsNm": "일반 숙박",
                 "lat": 37.5, "lon": 127, "telephone": "비공개"} for index in range(2001)]
    _write_map_fixture(tmp_path / "vacancy/11110/stores.json", [
        {**lodgings[0], "bizesId": "outside", "lon": 129},
        {**lodgings[0], "bizesId": "food", "indsMclsNm": "한식"},
        *lodgings,
    ])
    status, body = _request(map_server, "GET", "/api/map/lodging?bbox=126,37,128,38")
    assert status == 200
    result = json.loads(body)
    assert result["truncated"] is True
    assert len(result["points"]) == 2000
    assert result["points"][0] == {"name": "숙박 0", "lat": 37.5, "lon": 127}
    assert all(set(point) == {"name", "lat", "lon"} for point in result["points"])


def test_map_case_data_requires_operator(map_server, tmp_path):
    map_server.admin_token = "operator-token"
    map_server.case_root = tmp_path / "happybd/cases"
    number = "HBD-20261201-001"
    prop = _preset(HOTEL)
    prop["meta"]["project_name"] = "지도 전용 비공개 의뢰 물건"
    _write_map_fixture(map_server.case_root / number / "property.json", prop)
    endpoint = "/feasibility/api/admin/map/cases"
    for path in (endpoint, endpoint + "/" + number):
        status, body = _request(map_server, "GET", path)
        assert status == 401
        assert prop["meta"]["project_name"] not in body
    for path in ("/feasibility/studio", "/feasibility/api/map/summary", "/feasibility/api/map/lodging?bbox=126,37,128,38"):
        status, body = _request(map_server, "GET", path)
        assert status == 200 and prop["meta"]["project_name"] not in body
    assert 'id="send-case"' not in _request(map_server, "GET", "/feasibility/studio")[1]
    auth = {"Authorization": "Bearer " + map_server.admin_token}
    status, body = _request(map_server, "GET", endpoint, headers=auth)
    assert status == 200
    marker, = json.loads(body)["cases"]
    assert marker["name"] == prop["meta"]["project_name"] and marker["id"] == number
    status, body = _request(map_server, "GET", endpoint + "/" + number, headers=auth)
    prop["site"].update(height_base_m=None, height_limit_m=None)
    assert status == 200 and json.loads(body) == prop


@pytest.mark.parametrize(("body", "headers", "message"), [
    (b"%PDF invalid", {}, "올바른 등기부 PDF"),
    (b"", {}, "올바른 등기부 PDF"),
    (b"%PDF-", {"Content-Length": str(web.MAX_PDF_BYTES + 1)}, "20MB"),
])
def test_registry_upload_rejects_invalid_body(server, monkeypatch, body, headers, message):
    def unexpected(_body):
        pytest.fail("invalid upload reached the parser")

    monkeypatch.setattr(web.registry, "parse_registry_pdf", unexpected)
    status, response = _request(server, "POST", "/feasibility/api/registry", body, headers)
    assert status == 400 and message in json.loads(response)["error"]


def test_registry_upload_masking_checks_and_no_file(server, monkeypatch, capsys):
    from pathlib import Path

    fixture = Path(__file__).parent / "fixtures" / "feasibility" / "registry_sample_678-8.txt"
    body = b"%PDF-1.7 fixture"
    text = fixture.read_text() + "\n채권자 가상별 900101-1234567 010-1234-5678"

    def extract(argv, **kwargs):
        assert argv == ["pdftotext", "-layout", "-enc", "UTF-8", "-", "-"]
        assert kwargs["input"] == body
        return SimpleNamespace(stdout=text.encode())

    monkeypatch.setattr(web.registry.subprocess, "run", extract)
    path = "/feasibility/api/registry"
    assert _request(server, "POST", path, body, {"Sec-Fetch-Site": "cross-site"})[0] == 403
    status, response = _request(server, "POST", path, body)
    assert status == 200 and "홍○○" in response
    assert json.loads(response)["summary"]["live_mortgage_total"] == 9_600_000_000
    for value in ("가상별", "홍길동", "991399", "900101-1234567", "010-1234-5678", "주식회사가짜은행"):
        assert value not in response
    assert not list(server.output_root.parent.iterdir())
    assert capsys.readouterr() == ("", "")
    prop = _preset(OFFICE)
    prop["registry"] = json.loads(response)
    result = analyze(prop)
    assert {"C12", "C13", "C14"} <= {row["code"] for row in result["warnings"]}
    assert result["costs"] == analyze(_preset(OFFICE))["costs"]

    code, html_response = _post(server, "/feasibility/api/ledgers", prop)
    page = json.loads(html_response)["html"]
    assert code == 200 and "홍○○" in page and "14,200,000,000원" in page
    assert "말소되지 않은 권리" in page and "9,600,000,000원" in page
    restriction_row = (
        "<td>말소되지 않은 처분제한(가압류·가처분·압류·경매)</td>"
        "<td>1건 (가압류 1건 · 가처분 0건 · 압류 0건 · 경매개시결정 0건)</td>"
    )
    assert restriction_row in page

    from feasibility.report_happybd import render_report

    report = render_report(prop, number="HBD-20261201-001")
    assert "<h2>공적 장부 근거</h2>" in report and "9,600,000,000원" in report
    assert restriction_row in report
    assert "최신 등기부등본 원문" in report
    assert all(value not in report for value in ("홍○○", "홍길동", "010-1234-5678"))


def test_registry_upload_scanned_pdf(server, monkeypatch):
    monkeypatch.setattr(web.registry.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(stdout=b"\f\n"))
    status, response = _request(server, "POST", "/api/registry", b"%PDF-1.7")
    assert status == 400 and json.loads(response)["error"] == "글자 추출이 안 되는 스캔본입니다"


def test_public_ledger_cards_render_lookup_references_and_valid_pnu(server):
    _, studio = _request(server, "GET", "/studio")
    assert "등기부등본 PDF 첨부(선택)" in studio
    assert "주소로 공공데이터를 불러오면 장부 자료가 채워집니다" in studio
    assert 'href="https://www.iros.go.kr"' in studio
    assert "토지이음에서 원문 보기" not in studio

    prop = _preset(OFFICE)
    pnu = "1168010100106780008"
    prop["site"]["pnu"] = pnu
    prop["building"]["total_area_m2"] = 9_999
    source = {"kind": "공공", "status": "ok", "fetched_at": "2026-12-01T11:55:00+09:00"}
    prop["references"] = {
        "building_title": {"total_area_m2": 1_234, "above_floors": 3, "below_floors": 0},
        "building_extra": {"structure": "철근콘크리트", "violation": "위반건축물", "source": source},
        "building_floors": [{"name": "1층", "use": "업무시설", "area_m2": 354}],
        "land_parcel": {"lot": "678-8", "land_category": "대", "official_price_per_m2": 12_000, "year": 2026},
        "land_extra": {"road_frontage": "광대로", "source": source},
        "land_use": {"designations": [{"name": name, "conflict": "포함"} for name in
                                      ("일반상업지역", "방화지구", "지구단위계획구역", "<기타>")], "source": source},
    }
    code, response = _post(server, "/feasibility/api/ledgers", prop)
    html = json.loads(response)["html"]
    assert code == 200
    assert html.count('data-state="ok"') == 2 and 'data-state="error"' in html
    for label in ("1,234㎡", "0층", "철근콘크리트", "위반건축물 표시", "층별개요", "공시지가 기준연도",
                  "2026년", "일반상업지역", "방화지구", "지구단위계획구역", "&lt;기타&gt;", source["fetched_at"]):
        assert label in html
    assert "9,999" not in html
    assert ('target="_blank" rel="noopener" href="https://www.eum.go.kr/web/ar/lu/luLandDet.jsp'
            f'?isNoScr=script&amp;mode=search&amp;pnu={pnu}"') in html
    prop["site"]["pnu"] = pnu + '" onclick="alert(1)'
    assert "토지이음에서 원문 보기" not in _post(server, "/api/ledgers", prop)[1]
