from pathlib import Path

import pytest

from feasibility import fetch, load_property
from feasibility.autofill import autofill
from feasibility.rules import cost, lodging, tax


def test_every_rule_row_has_unverified_provenance():
    tables = (
        lodging.lodging_requirements(), *lodging.ZONE_PERMISSION.values(),
        tax.ACQUISITION, tax.PROPERTY_TAX, tax.COMPREHENSIVE, tax.TRANSFER, tax.CORPORATE, tax.VAT,
        cost.UNIT_COSTS,
    )
    for table in tables:
        for entry in table.values():
            assert isinstance(entry, dict)
            assert entry["basis"].strip() and entry["as_of"] == "2026-11" and entry["verified"] is False
    rules_dir = Path(lodging.__file__).parent
    assert all("가정" not in path.read_text(encoding="utf-8") for path in rules_dir.glob("*.py"))


def test_lodging_requirements_and_zone_permissions():
    requirements = lodging.lodging_requirements()
    assert len(requirements) == 7
    assert requirements["호스텔업"]["min_rooms"] is None
    assert requirements["가족호텔업"]["min_rooms"] == 30
    assert requirements["가족호텔업"]["min_room_area_m2"] == 19
    assert requirements["소형호텔업"]["max_rooms"] == 29
    assert requirements["일반숙박업"]["procedure"] == "신고"
    address = "서울특별시 강남구 시험동"
    commercial = lodging.zone_permission("도시지역 / 일반상업지역", address)
    assert commercial["관광호텔업"]["status"] == "가능"
    assert "서울특별시 도시계획조례" in commercial["관광호텔업"]["basis"]
    residential = lodging.zone_permission("제2종일반주거지역(7층이하)", address)
    assert residential["호스텔업"]["status"] == "조건부"
    assert "사업계획 승인" in residential["호스텔업"]["condition"]
    assert residential["일반숙박업"]["status"] == "불가"


@pytest.mark.parametrize("zone", ["전용공업", "일반공업", "생산녹지", "생산관리"])
def test_lodging_is_restricted_in_zones_without_a_lodging_allowance(zone):
    rows = lodging.zone_permission(f"{zone}지역", "")
    assert {row["status"] for row in rows.values()} == {"불가"}
    assert {row["condition"] for row in rows.values()} == {"용도지역 기준 불가 — 관광진흥법 등 개별 특례 확인"}


@pytest.mark.parametrize("zone", ["준공업", "자연녹지", "계획관리"])
def test_lodging_still_requires_local_review_in_conditional_zones(zone):
    assert {row["status"] for row in lodging.zone_permission(f"{zone}지역", "").values()} == {"조건부"}


def test_lodging_uses_strictest_permission_across_distinct_zones(monkeypatch):
    monkeypatch.setitem(lodging.ZONE_PERMISSION, "일반주거지역", lodging.ZONE_PERMISSION["전용공업지역"])
    rows = lodging.zone_permission("중심상업지역 / 제1종일반주거지역 / 제1종일반주거지역", "서울특별시 강남구")
    assert rows["관광호텔업"]["status"] == "조건부"
    assert rows["일반숙박업"]["status"] == "불가"
    assert "여러 용도지역 걸침: 중심상업지역, 제1종일반주거지역 — 면적 과반·건축법 제54조 확인" in rows["관광호텔업"]["condition"]


@pytest.mark.parametrize(("main_use", "procedure", "groups"), [
    ("운수시설 및 판매시설", "신고", "산업 등 시설군 / 영업시설군"),
    ("근린생활시설 및 숙박시설", "허가", "근린생활시설군 / 영업시설군"),
    ("운수시설 및 판매시설 및 근린생활시설", "허가", "산업 등 시설군 / 영업시설군 / 근린생활시설군"),
])
def test_use_change_uses_strictest_procedure_for_mixed_facility_groups(main_use, procedure, groups):
    result = lodging.use_change(main_use)
    assert result["procedure"] == procedure
    assert result["current_group"] == groups
    assert "복합 용도 — 용도별 면적 확인" in result["condition"]


@pytest.mark.parametrize(("main_use", "procedure"), [
    ("업무시설(오피스텔)", "허가"), ("공장", "신고"), ("숙박시설(관광호텔)", "기재변경"),
    ("제2종 근린생활시설(다중생활시설)", "기재변경"), ("유스호스텔", "허가"), (None, None),
])
def test_use_change_compares_facility_groups(main_use, procedure):
    result = lodging.use_change(main_use)
    assert result["procedure"] == procedure
    assert result["target_group"] == "영업시설군"
    assert result["verified"] is False


def test_special_zone_flags_note_education_review_and_prohibited_uses():
    flags = lodging.special_zone_flags([
        {"name": "상대 교육환경보호구역", "conflict": "저촉"},
        {"name": "지구단위계획구역", "conflict": "포함"},
        {"name": "일반상업지역", "conflict": "포함"},
    ])
    first, second = flags
    assert "제8조·제9조" in first["basis"] and "심의" in first["message"]
    assert "불허용도" in second["message"]
    assert all(item["as_of"] == "2026-11" and item["verified"] is False for item in flags)


def test_acquisition_tax_components_and_unconfirmed_rate():
    assert tax.ACQUISITION["유상"]["total_rate"] == 0.046
    assert tax.ACQUISITION["원시취득"]["total_rate"] == 0.0316
    assert tax.acquisition_tax(100_000_000, "유상") == 4_600_000
    assert tax.acquisition_tax(100_000_000, "원시취득") == pytest.approx(3_160_000)
    assert tax.acquisition_tax(100_000_000, "대도시 법인 중과") is None


@pytest.mark.parametrize(("taxable", "expected"), [
    (0, 0), (100_000_000, 200_000), (200_000_000, 400_000), (500_000_000, 1_300_000),
    (1_000_000_000, 2_800_000), (1_500_000_000, 4_800_000),
])
def test_land_property_tax_applies_progressive_brackets_to_seventy_percent(taxable, expected):
    assert tax.land_property_tax(taxable / 0.70) == pytest.approx(expected)


def test_cost_range_preserves_missing_endpoints_and_scales_provided_rates(monkeypatch):
    assert all(cost.cost_range(100, kind) == (None, None) for kind in cost.UNIT_COSTS)
    row = cost.UNIT_COSTS["신축 호텔"]
    monkeypatch.setitem(row, "min_per_m2", 1_000_000)
    assert cost.cost_range(100, "신축 호텔") == (100_000_000, None)
    monkeypatch.setitem(row, "max_per_m2", 1_500_000)
    assert cost.cost_range(100, "신축 호텔") == (100_000_000, 150_000_000)


def test_lookup_extensions_are_versioned_and_stay_in_autofill_references(tmp_path, monkeypatch):
    pnu = "9999912345100420007"
    monkeypatch.setattr(fetch, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(fetch, "load_api_key", lambda name: "dummy")
    (tmp_path / f"{pnu}.json").write_text('{"land":{"status":"ok"},"building":{"status":"ok"}}')
    monkeypatch.setattr(fetch, "resolve_address", lambda *args, **kwargs: {
        "status": "ok", "pnu": pnu, "lot": "42-7", "lawd_cd": "9999912345",
    })
    monkeypatch.setattr(fetch, "trade_prices", lambda *args, **kwargs: {"status": "ok", "trades": []})
    designations = [{"name": "지구단위계획구역", "conflict": "포함"}]
    monkeypatch.setattr(fetch, "land_use", lambda *args, **kwargs: {
        "status": "ok", "district_plan": ["지구단위계획구역"], "designations": designations,
    })
    monkeypatch.setattr(fetch, "_vworld_rows", lambda *args: [
        {"stdrYear": "2024", "lndpclAr": "200", "roadSideCodeNm": "세로(가)"},
        {"stdrYear": "2025", "lndpclAr": "185", "roadSideCodeNm": "중로각지",
         "tpgrphHgCodeNm": "평지", "tpgrphFrmCodeNm": "정방형", "ladUseSittnCodeNm": "상업용"},
    ])
    title = {"strctCdNm": "철근콘크리트구조", "bldNm": "가상 건물", "heit": "14.2", "platArea": "185",
             "indrAutoUtcnt": "3", "indrMechUtcnt": "0", "oudrAutoUtcnt": "4", "oudrMechUtcnt": "1",
             "rideUseElvtCnt": "2"}
    floors = [{"flrNoNm": "1층", "flrGbCd": "20", "area": "110", "mainPurpsCdNm": "업무시설"}]
    monkeypatch.setattr(fetch, "_gov_items", lambda endpoint, *args, **kwargs: [title] if endpoint.endswith("getBrTitleInfo") else floors)
    data = autofill("가상시 시험동 42-7", {
        "meta": {"asset_type": "office", "scheme": "hold"}, "acquisition": {"price": 100_000_000},
        "operation": {"revenue": {"monthly_rent_per_pyeong": 100_000, "vacancy": 0.1}},
    })
    refs = load_property(data).references
    assert refs["land_use"]["designations"] == designations
    assert set(refs["land_extra"]) == {
        "road_frontage", "topography_elevation", "topography_shape", "land_use_status", "source",
    }
    assert refs["land_extra"]["road_frontage"] == "중로각지"
    assert refs["land_extra"]["topography_elevation"] == "평지"
    assert refs["land_extra"]["topography_shape"] == "정방형"
    assert refs["land_extra"]["land_use_status"] == "상업용"
    extra = refs["building_extra"]
    assert extra["structure"] == "철근콘크리트구조" and extra["building_name"] == "가상 건물"
    assert extra["height_m"] == 14.2 and extra["land_area_m2"] == 185
    assert [extra[key] for key in ("parking_indoor_self", "parking_indoor_mechanical",
                                  "parking_outdoor_self", "parking_outdoor_mechanical")] == [3, 0, 4, 1]
    assert extra["elevators_passenger"] == 2 and extra["elevators_emergency"] is None
    assert not fetch.building_register(pnu)["unavailable"]
    cached = fetch._read_cache(tmp_path / f"{pnu}.json")
    assert cached["land:v2"]["road_frontage"] == "중로각지"
    assert cached["building:v2"]["title"]["elevators_emergency"] is None


def test_conversion_review_combines_zoning_room_limits_floor_area_and_procedures():
    rows = {row["name"]: row for row in lodging.conversion_review(
        "일반상업지역", "서울특별시 종로구", ["제2종근린생활시설", "운수시설"], 22, [18, 24],
    )}
    assert rows["소형호텔업"]["status"] == "가능"
    assert rows["소형호텔업"]["procedures"][:2] == ["용도변경 허가", "용도변경 신고"]
    assert rows["소형호텔업"]["procedures"][-1] == "소형호텔업 등록"
    assert rows["의료관광호텔업"]["status"] == "불가"
    assert any("면적" in note and "미달" in note for note in rows["의료관광호텔업"]["notes"])
    assert rows["가족호텔업"]["status"] == "불가"
    assert rows["일반숙박업"]["procedures"][-1] == "일반숙박업 신고"
    assert lodging.USE_CHANGE_BASIS in rows["일반숙박업"]["basis"]


def test_conversion_review_keeps_zoning_prohibitions_and_marks_missing_information():
    unknown = lodging.conversion_review(None, "", [], None, [])
    assert {row["status"] for row in unknown} == {"확인 필요"}
    residential = {row["name"]: row for row in lodging.conversion_review(
        "제2종일반주거지역", "", ["업무시설"], 30, [30],
    )}
    assert residential["일반숙박업"]["status"] == "불가"
    assert residential["가족호텔업"]["status"] == "조건부"
    assert any("개별 객실 면적" in note for note in residential["가족호텔업"]["notes"])
