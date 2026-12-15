import json
import re
from pathlib import Path

import pytest

from feasibility import calculate, load_property
from feasibility import cli, fetch
from feasibility.render_form import render_form

PRESETS = Path(__file__).parents[1] / "feasibility" / "presets"
HOTEL = PRESETS / "yeoksam_hotel_mg_2026-11-24.json"
ADDRESS = "서울특별시 강남구 역삼동 678-8"


def test_form_from_address_keeps_original_labels_and_factual_sources(tmp_path, monkeypatch):
    source = {"status": "ok", "source": "가상 토지특성", "fetched_at": "2026-11-25"}
    monkeypatch.setattr(fetch, "resolve_address", lambda *args, **kwargs: {
        **source, "lot": "678-8", "pnu": "9999912345106780008",
    })
    monkeypatch.setattr(fetch, "land_characteristics", lambda *args, **kwargs: {
        **source, "zoning": "일반상업지역", "year": 2026, "area_m2": 332.9, "official_price_per_m2": 25_190_000,
    })
    monkeypatch.setattr(fetch, "land_use", lambda *args, **kwargs: {**source, "zoning": [], "district_plan": []})
    monkeypatch.setattr(fetch, "building_register", lambda *args, **kwargs: {
        **source, "title": {"total_area_m2": 85, "main_use": "숙박시설"},
        "floors": [{"name": "1층", "level": "above", "area_m2": 85, "use": "숙박시설"}],
    })
    cli.generate(address=ADDRESS, out=tmp_path, pdf=False)
    report = (tmp_path / "form.html").read_text()
    for label in ("프로젝트명", "개발 목적", "주 소", "고객 정보", "토지 / 건물 현황 (등기부등본, 건축물대장 기준)",
                  "부동산 매입현황", "갑 구", "을 구", "건축물개요", "지역/지구", "연면적", "건폐율", "용적률",
                  "건축 면적", "주 용 도", "층 수", "사용승인일", "공시지가", "사업비", "자금조달",
                  "예상 운영손익", "예상 매각손익", "합 계"):
        assert label in report
    assert re.search(r'class="got"[^>]*>일반상업지역</span>', report)
    assert re.search(r'class="got"[^>]*>2,519 만원/㎡</span>', report)
    assert "가정" not in report and 'class="badge"' not in report
    assert "검산 경고 없음" in report
    assert "사진 미첨부" in report and 'class="not-got">—' in report


def test_form_preset_calculations_and_nine_column_grid():
    data = json.loads(HOTEL.read_text())
    report = render_form(data, calculate(load_property(data)))
    for indicator in ("303.0 억원", "월 71,400 만원", "월 60,690 만원", "15.4%", "297.0 억원", "60.0억투자로"):
        assert indicator in report
    assert "가정" not in report
    first = report.split("<tbody><tr>", 1)[1].split("</tr>", 1)[0]
    assert len(re.findall(r"<t[dh]\b", first)) == 5
    assert 'colspan="2"' in first and 'colspan="4"' in first
    assert 'colspan="4" rowspan=' in report and 'colspan="3" rowspan=' in report


def test_form_caps_floor_schedule_at_twenty_and_orders_basements():
    data = {"building": {"floors": [
        {"name": f"{level}층", "level": "above", "area_m2": 100, "use": "층별용도"}
        for level in range(24, 0, -1)
    ] + [{"name": "지하1층", "level": "below"}, {"name": "지하2층", "level": "below"}]}}
    report = render_form(data)
    assert report.index("지2층</span>") < report.index("지1층</span>") < report.index(">1층</span>")
    assert "외 7개 층" in report


def test_rooftops_follow_highest_numbered_floor():
    floors = [{"name": name, "level": level} for name, level in (
        ("PH1", "above"), ("3층", "above"), ("지하 1층", "below"),
        ("옥탑", "above"), ("지하 2층", "below"), ("1층", "above"),
    )]
    report = render_form({"building": {"floors": floors}})
    labels = ("지2층", "지1층", "1층", "3층", "PH1", "옥탑")
    positions = [report.index(f">{label}</span>") for label in labels]
    assert positions == sorted(positions)


def test_form_simplifies_zoning_row_and_preserves_compact_limit_notation():
    data = json.loads(HOTEL.read_text())
    data["meta"]["note"] = "건축 검토 비고"
    data["site"].update(zoning="도시지역 / 일반상업지역 / 가로구역별 높이 제한",
                        district_plan="지구단위계획구역", districts="대공방어협조구역 / 다른 지정 구역")
    prop = load_property(data)
    assert prop.meta.note == "건축 검토 비고"
    report = render_form(data)
    region = next(row for row in report.split("</tr>") if ">지역/지구</th>" in row)
    assert "일반상업지역" in region and "지구단위계획구역" in region and 'class="remark"' in region
    assert "건축 검토 비고" in region
    assert all(name not in region for name in ("도시지역", "가로구역별", "대공방어협조구역", "다른 지정 구역"))
    overview = next(row for row in report.split("</tr>") if ">* 건축물개요</th>" in row)
    assert "건60%, 용(기준800%,허용880%),높이(기준 미확인(고시문 미확보),최고 미확인(고시문 미확보))" in re.sub("<[^>]+>", "", overview)


def test_only_form_with_coordinates_opts_in_to_print_map_wait():
    form = render_form({"site": {"latitude": 37.5, "longitude": 127.0}})
    assert 'data-print-map="1"' in form
    assert "zoom: 15," in form
    assert "map.once('idle'" in form and "document.documentElement.dataset.mapReady = '1'" in form
    assert "preserveDrawingBuffer: true" in form and "canvas.toDataURL('image/png')" in form
    assert "data-print-map" not in render_form({})


def test_form_preserves_fractional_rates_and_eok_amounts():
    result = {"costs": {"purchase": 1_000_000_000, "acquisition_tax": 46_000_000},
              "financing": {"equity": 1_250_000_000, "tranches": [{"name": "대출", "interest_rate": 0.0255}]},
              "exit": {"price": 1_250_000_000}}
    report = render_form({"site": {"coverage_limit_pct": 60}}, result)
    assert ">4.6%</span>" in report and ">60%</span>" in report
    assert ">2.6%</span>" in report
    assert ">12.5억투자로</span>" in report and ">12.5 억원</span>" in report
    assert ">10 억원</span>" in report
    result["costs"]["acquisition_tax"] = 50_000_000
    assert ">5%</span>" in render_form({}, result)


def test_form_repeats_two_official_price_rows_for_at_most_three_parcels():
    parcels = [{"lot": f"555-{index}", "area_m2": 100, "official_price_per_m2": index * 1_000_000}
               for index in range(1, 6)]
    report = render_form({"site": {"parcels": parcels}})
    block = report.split(">공시지가 X 1.0</th>", 1)[1].split('<tbody class="finance-block">', 1)[0]
    assert block.count('rowspan="2"') == 3
    assert all(f"555-{index}</span>" in block for index in range(1, 4))
    assert "555-4" not in block and "555-5" not in block and "외 2필지" in block


@pytest.mark.parametrize(("use", "rooms_source", "label", "style"), [
    ("숙박시설", "수기", "숙박시설 4실", "not-got"),
    (None, "공공", "4실", "not-got"),
    ("숙박시설", "공공", "숙박시설 4실", "got"),
])
def test_floor_use_combines_provenance_for_use_and_room_count(use, rooms_source, label, style):
    public = {"kind": "공공", "status": "ok"}
    source = {"use": public, "rooms": public if rooms_source == "공공" else rooms_source}
    data = {"building": {"floors": [{"name": "1층", "level": "above", "use": use, "rooms": 4, "source": source}]}}
    report = render_form(data)
    assert f'<td class="use"><span class="{style}">{label}</span>' in report


def test_registry_nullable_title_and_owner_privacy():
    summary = {"status": "ok", "title": None, "summary": {
        "current_owner": ["가상별 (991397)", "허○○"], "live_mortgages": None, "restrictions": None,
    }}
    report = render_form({}, summary=summary)
    assert "가○○ / 허○○" in report
    assert "가상별" not in report and "991397" not in report and "None" not in report


@pytest.mark.parametrize("kind", ["hotel", "lease", "sale"])
def test_nullable_result_blocks_and_fields_are_rendered_as_missing(kind):
    data = {"operation": {"revenue": {"kind": kind}}}
    blocks = ("areas", "costs", "financing", "monthly", "annual", "yields", "hotel", "revenue_rows")
    report = render_form(data, dict.fromkeys(blocks))
    assert "None" not in report and '<span class="not-got">—</span>' in report
    result = dict.fromkeys(blocks)
    result["monthly"] = dict.fromkeys(("full_revenue", "revenue", "expense", "interest"))
    result["annual"] = {"before_interest": None, "interest": None}
    result["financing"] = {"total": 10, "tranches": [{"name": "대출", "amount": None,
                                                    "monthly_interest": None, "interest_rate": None}]}
    result["revenue_rows"] = [{"kind": kind, "name": "기본 운영", "available_room_nights": None,
                               "occupancy": None, "area_pyeong": None}]
    result["hotel"] = {"rooms": 5, "revpar": 100_000} if kind == "hotel" else None
    result["costs"] = {"total": 100}
    report = render_form(data, result)
    assert "None" not in report
    assert '총 월지출</th><td class="emphasis"><span class="not-got">—</span>' in report


def test_public_land_area_and_recorded_building_total_keep_provenance():
    public = {"kind": "공공", "status": "ok", "source": "가상 건축물대장"}
    data = {"site": {"parcels": [{"area_m2": 330.58, "source": {"area_m2": public}}]},
            "building": {"total_area_m2": 450, "above_floors": 3, "below_floors": None,
                         "source": {"total_area_m2": public, "above_floors": public}}}
    report = render_form(data)
    assert '토지 <span class="got">100.00 평</span>' in report
    report = render_form(data, {"areas": {"total_m2": 450}})
    assert '<span class="got" title="가상 건축물대장">450.00 ㎡</span>' in report
    assert '<span class="got" title="가상 건축물대장">지상3층</span>' in report
    floor_count = next(row for row in report.split("</tr>") if ">층 수</th>" in row)
    assert "지하" not in floor_count
