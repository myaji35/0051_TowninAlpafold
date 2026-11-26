import json
import re
from pathlib import Path

import pytest

from feasibility import cli, fetch, review as review_module
from feasibility.render_review import render_review
from feasibility.review import TITLES, build_review
from feasibility.rules import lodging, tax

FIXTURES = Path(__file__).parent / "fixtures" / "feasibility"
PRESET = Path(__file__).parents[1] / "feasibility" / "presets" / "yeoksam_hotel_mg_2026-11-24.json"
ADDRESS = "서울 강남구 역삼동 678-8"


@pytest.fixture
def offline(tmp_path, monkeypatch):
    monkeypatch.setattr(fetch, "ROOT", tmp_path)
    monkeypatch.setattr(fetch, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(fetch, "VWORLD_FALLBACK", tmp_path / "fallback.env")
    for key in ("VWORLD_API_KEY", "DATA_GO_KR_KEY"):
        monkeypatch.delenv(key, raising=False)

    def no_network(*args, **kwargs):
        pytest.fail("실제 API 호출 금지")

    monkeypatch.setattr(fetch.urllib.request, "urlopen", no_network)


@pytest.fixture
def mock_lookup(offline, monkeypatch):
    origin = {"status": "ok", "source": "가상 공개 자료", "fetched_at": "2026-11-25T12:00:00+09:00"}
    responses = {
        "resolve_address": {"pnu": "9999912345106780008", "lot": "678-8", "lawd_cd": "9999912345"},
        "land_characteristics": {"area_m2": 332.9, "official_price_per_m2": 25_190_000, "year": 2026,
                                 "zoning": "일반상업지역", "road_frontage": "중로각지"},
        "land_use": {"zoning": ["일반상업지역"], "district_plan": ["지구단위계획구역"],
                     "districts": ["교육환경보호구역"],
                     "designations": [{"name": "교육환경보호구역", "conflict": "저촉"}]},
        "building_register": {"title": {"approval_date": "19801215", "total_area_m2": 185, "floor_count": 1,
                                        "far_pct": 100, "main_use": "업무시설", "height_m": 17,
                                        "above_floors": 1, "below_floors": 0, "structure": "철근콘크리트"},
                              "floors": [{"name": "1층", "area_m2": 185, "level": "above", "use": "업무시설"}]},
        "trade_prices": {"trades": [{"date": "2025-01-01", "amount": 1_000_000_000, "land_area_m2": 100,
                                     "building_area_m2": 185, "district_name": "역삼동", "use": "업무시설"}]},
    }
    for name, response in responses.items():
        monkeypatch.setattr(fetch, name, lambda *args, response=response, **kwargs: {**origin, **response})


def _review_section(report, title):
    return report.split(f'<section class="review-section"><h2>{title}</h2>', 1)[1].split(
        '<section class="review-section">', 1)[0].split("<footer>", 1)[0]


def test_address_review_contains_all_sections_and_source_styles(tmp_path, mock_lookup):
    assert cli.main(["--address", ADDRESS, "--out", str(tmp_path), "--no-pdf"]) == 0
    report = (tmp_path / "review.html").read_text()
    positions = [report.index(f"<h2>{title}</h2>") for title in TITLES]
    assert positions == sorted(positions)
    finance = _review_section(report, TITLES[5])
    assert '<span class="not-got">입력하면 계산됨</span>' in finance
    land = _review_section(report, TITLES[2])
    assert re.search(r'용도지역</th><td><span class="got"[^>]*>일반상업지역</span>', land)
    assert re.search(r'공시지가 \(원/㎡\)</th><td><span class="got"[^>]*>25,190,000</span>', land)
    assert "입력 지번 1필지 기준" in land and "교육환경보호구역" in land
    assert "확보 조건: 인터넷등기소 등기사항증명서 글자 PDF 첨부" in _review_section(report, TITLES[0])
    assert 'class="checks"' in report and "공공데이터 조회 내역" in report[positions[-1]:]
    assert "세무사 확인 전 참고용" in report
    assert re.search(r"가져옴 \d+칸 · 못 가져옴 \d+칸", report)
    assert "가정" not in report and 'class="badge"' not in report and "<small" not in report
    legacy = json.loads((tmp_path / "feasibility.json").read_text())
    assert legacy["status"] == "incomplete" and "운영 수입 입력값" in legacy["missing_inputs"]


def test_review_without_keys_still_writes_all_sections(tmp_path, offline):
    assert cli.main(["--address", ADDRESS, "--out", str(tmp_path), "--no-pdf"]) == 0
    report = (tmp_path / "review.html").read_text()
    assert all(f"<h2>{title}</h2>" in report for title in TITLES)
    assert "미확보(VWORLD_API_KEY 미설정)" in report
    assert "가정" not in report


def test_registry_attachment_populates_only_the_land_column(tmp_path, mock_lookup):
    output = cli.generate(address=ADDRESS, registry=FIXTURES / "registry_sample_678-8.txt", out=tmp_path, pdf=False)
    first = _review_section((output / "review.html").read_text(), TITLES[0])
    assert 'class="got" title="등기부(첨부 TXT)">홍○○' in first
    assert 'class="got" title="등기부(첨부 TXT)">1건 · 채권최고액 합계 96.0억 원' in first
    assert "홍길동" not in first
    assert "확보 조건: 인터넷등기소 등기사항증명서 글자 PDF 첨부" in first.split("건물 등기부", 1)[1]


def test_review_finance_matches_existing_calculations_and_renders_both_pdfs(tmp_path, mock_lookup, monkeypatch):
    calls = []
    monkeypatch.setattr(cli, "print_pdf", lambda html, pdf: calls.append((html.name, pdf.name)))
    assert cli.generate(address=ADDRESS, assumptions=PRESET, out=tmp_path) == tmp_path.resolve()
    assert calls == [("feasibility.html", "feasibility.pdf"), ("review.html", "review.pdf"), ("form.html", "form.pdf")]
    legacy = json.loads((tmp_path / "feasibility.json").read_text())
    review = json.loads((tmp_path / "review.json").read_text())
    finance = {cell["label"]: cell["value"] for block in review["sections"][TITLES[5]]["blocks"]
               for cell in block.get("cells", [])}
    assert finance["총 사업비 (원)"] == legacy["costs"]["total"]
    assert finance["이자 전 / 사업비 (%)"] == legacy["yields"]["before_interest_on_cost_pct"]
    assert finance["이자 후 / 사업비 (%)"] == legacy["yields"]["after_interest_on_cost_pct"]
    assert finance["이자 후 / 자기자본 (%)"] == legacy["yields"]["after_interest_on_equity_pct"]
    html = _review_section((tmp_path / "review.html").read_text(), TITLES[5])
    assert f'{legacy["costs"]["total"]:,.2f}'.rstrip("0").rstrip(".") in html


def test_rules_only_show_as_got_after_verification(mock_lookup, monkeypatch):
    data = cli.autofill(ADDRESS)
    report = render_review(build_review(data, None))
    for title in (TITLES[3], TITLES[7]):
        text = _review_section(report, title)
        text = re.sub(r"<p>판정 기준 용도지역: .*?</p>", "", text)
        assert 'class="not-got"' in text and 'class="got"' not in text
    monkeypatch.setitem(lodging.LODGING_TYPES["호스텔업"], "verified", True)
    monkeypatch.setitem(tax.ACQUISITION["유상"], "verified", True)
    report = render_review(build_review(data, None))
    assert re.search(r'class="got"[^>]*>호스텔업</span>', _review_section(report, TITLES[3]))
    assert re.search(r'class="got"[^>]*>취득세 · 유상</span>', _review_section(report, TITLES[7]))


def test_input_only_generates_existing_artifacts(tmp_path, offline):
    cli.generate(input_path=PRESET, out=tmp_path, pdf=False)
    assert {path.name for path in tmp_path.iterdir()} == {"feasibility.json", "feasibility.html", "form.html"}


def test_incomplete_review_calculates_ltv_from_explicit_loan_and_price(tmp_path, mock_lookup):
    assumptions = {"acquisition": {"price": 1_000_000_000},
                   "financing": {"tranches": [{"name": "담보대출", "amount": 600_000_000, "interest_rate": 0.05}]}}
    cli.generate(address=ADDRESS, assumptions=assumptions, out=tmp_path, pdf=False)
    report = _review_section((tmp_path / "review.html").read_text(), TITLES[5])
    assert 'LTV (%)</th><td><span class="not-got">60</span>' in report
    assert '이자보상배율 (배)</th><td><span class="not-got">입력하면 계산됨</span>' in report


def test_review_shows_up_to_ten_recent_whole_building_trades(mock_lookup, monkeypatch):
    trades = [
        {"date": f"2026-01-{day:02}", "amount": 1_000_000_000 + day, "land_area_m2": 120.25,
         "building_area_m2": 200.4, "use": "숙박시설" if day in (1, 2) else "업무시설", "district_name": "역삼동"}
        for day in range(1, 13)
    ]
    trades.append({"date": "2026-01-31", "amount": 100_000_000, "use": "업무시설", "district_name": "역삼동"})
    monkeypatch.setattr(fetch, "trade_prices", lambda *args, **kwargs: {"status": "ok", "trades": trades})
    section = _review_section(render_review(build_review(cli.autofill(ADDRESS), None)), TITLES[6])
    overview, table = section.split('<section class="review-block"><h2>주변 상업업무용 실거래</h2>', 1)
    assert '전체 거래 (건)</th><td><span class="got">13</span>' in overview
    assert '토지면적 있는 거래 (건)</th><td><span class="got">12</span>' in overview
    assert all(f"토지평당가 {label}" in overview for label in ("중앙값", "하위 25%", "상위 25%"))
    assert overview.count("같은 용도(숙박) 최근 사례") == 1 and "2026-01-02" in overview
    assert "2026-01-01" not in overview
    rows = table.split("<tbody>", 1)[1].split("</tbody>", 1)[0]
    assert rows.count("<tr>") == 10
    assert re.findall(r"2026-01-\d\d", rows) == [f"2026-01-{day:02}" for day in range(12, 2, -1)]
    assert "토지평당가 (원/평)" in table


def test_review_rounds_won_and_retains_area_share_and_ratio_decimals(mock_lookup):
    review = build_review(cli.autofill(ADDRESS), None)
    cells = (
        {"label": "실거래 예시 (원)", "value": 122_651_087.8, "source": "수기"},
        {"label": "토지평당가 예시 (원/평)", "value": 22_280_102.8, "source": "수기"},
        {"label": "면적 예시 (㎡)", "value": 22.284, "source": "수기"},
        {"label": "수익률 예시 (%)", "value": 12.56, "source": "수기"},
        {"label": "비율 예시 (배)", "value": 1.25, "source": "수기"},
    )
    review["sections"][TITLES[6]]["blocks"].append({"title": "표시 예시", "cells": cells})
    report = render_review(review)
    assert "122,651,088</span>" in report and "22,280,103</span>" in report
    assert all(f">{value}</span>" in report for value in ("22.28", "12.56", "1.25"))
    assert "122,651,087.8" not in report and "22,280,102.8" not in report


def test_review_combines_unavailable_cost_columns_and_shows_confirmed_zoning(mock_lookup):
    report = render_review(build_review(cli.autofill(ADDRESS), None))
    costs = _review_section(report, TITLES[4]).split("<h2>공종별 단가·공사비 범위</h2>", 1)[1]
    table = costs.split("</table>", 1)[0]
    assert table.count("확보 조건: 단가 미확보(시공사 견적 2곳 확보)") == 5
    assert table.count('<td colspan="6"><span class="not-got"') == 5
    permits = _review_section(report, TITLES[3])
    assert re.search(r'<h2>용도지역별 허용 판정</h2><p>판정 기준 용도지역: <span class="got"[^>]*>'
                     r'일반상업지역</span></p><table>', permits)


@pytest.mark.parametrize("value", [None, "", [], {}])
@pytest.mark.parametrize("source", ["got", {"kind": "공공", "status": "ok"}])
def test_empty_review_values_are_always_not_got(mock_lookup, value, source):
    review = build_review(cli.autofill(ADDRESS), None)
    cell = review_module._cell("빈 값 예시", value, source, "확보 조건: 원본 확인")
    review["sections"][TITLES[0]]["blocks"].append({"title": "원본 확인", "cells": [cell]})
    assert '빈 값 예시</th><td><span class="not-got">확보 조건: 원본 확인</span>' in render_review(review)


def test_missing_trade_median_does_not_calculate_converted_prices(mock_lookup, monkeypatch):
    data = cli.autofill(ADDRESS)
    data["references"]["trade_prices"]["trades"] = []
    monkeypatch.setattr(review_module, "trade_comparison", lambda *args: {"count": 0, "median": None})
    report = render_review(build_review(data, None))
    assert '실거래 환산가 (원)</th><td><span class="not-got">확보 조건: 실거래·대지면적 조회' in report
    assert '실거래 참고가 (중앙 토지평당가 × 대지 평수, 원)</th><td><span class="not-got">' in report


def test_review_handles_null_children_and_non_mapping_sources():
    data = {
        "site": {"address": ADDRESS, "parcels": None, "source": "수기"},
        "building": {"floors": None, "source": None},
        "references": dict.fromkeys(("land_parcel", "land_extra", "building_extra", "land_use", "lookup_status")),
        "financing": {"tranches": None},
    }
    review = build_review(data, None, result={"annual": None, "financing": None, "costs": None})
    assert tuple(review["sections"]) == TITLES
    assert all(f"<h2>{title}</h2>" in render_review(review) for title in TITLES)


def test_review_formats_boolean_and_list_values(mock_lookup):
    review = build_review(cli.autofill(ADDRESS), None)
    cell = review_module._cell("표시 예시", [True, False, "조회 내용"], "수기")
    review["sections"][TITLES[0]]["blocks"].append({"title": "표시 예시", "cells": [cell]})
    assert ">예 / 아니오 / 조회 내용</span>" in render_review(review)


def test_review_header_prefers_entered_address_over_preset_without_changing_feasibility(tmp_path, mock_lookup):
    office = PRESET.with_name("sample_office_lease.json")
    preset_address = "가상시 예시동 100-1"
    cli.generate(address=ADDRESS, assumptions=office, out=tmp_path, pdf=False)
    review = json.loads((tmp_path / "review.json").read_text())
    header = (tmp_path / "review.html").read_text().split("<header>", 1)[1].split("</header>", 1)[0]
    assert f'주소</th><td><span class="got" title="입력 주소">{ADDRESS}</span>' in header
    assert f'입력 자료 주소</th><td><span class="not-got">{preset_address}</span>' in header
    findings = [warning for warning in review["warnings"] if warning["message"] == "입력 주소와 입력 자료(프리셋) 주소가 다름"]
    assert len(findings) == 1
    assert (findings[0]["severity"], findings[0]["declared"], findings[0]["computed"]) == ("warn", preset_address, ADDRESS)
    legacy = json.loads((tmp_path / "feasibility.json").read_text())
    assert legacy["property"]["site"]["address"] == preset_address
    assert findings[0] not in legacy["warnings"]
    assert "일반상업지역" in _review_section((tmp_path / "review.html").read_text(), TITLES[2])


def test_review_addresses_differing_only_in_whitespace_have_no_mismatch(mock_lookup):
    data = cli.autofill(ADDRESS)
    data["site"]["address"] = "".join(ADDRESS.split())
    review = build_review(data, None, address=ADDRESS)
    assert review["header"][0]["value"] == ADDRESS
    assert "입력 자료 주소" not in {cell["label"] for cell in review["header"]}
    assert review["warnings"] == []
