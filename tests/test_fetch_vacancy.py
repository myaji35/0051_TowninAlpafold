import io
import json
from urllib.error import URLError

import pytest

from scripts import fetch_vacancy as vacancy


@pytest.mark.parametrize(("label", "floor"), [
    (" 3 층 ", 3), (" B 2 F ", -2), ("지하 1층", -1),
    ("지상 4층", 4), ("-3", -3), ("", None),
])
def test_normalize_floor(label, floor):
    assert vacancy.normalize_floor(label) == floor


@pytest.mark.parametrize(("label", "ho"), [
    (" 0101 호 ", "101"), (" b 01 호 ", "B1"), ("지하 01호", "B1"),
    (" 101 a 호 ", "101A"), ("호", None), (None, None),
])
def test_normalize_ho(label, ho):
    assert vacancy.normalize_ho(label) == ho


@pytest.mark.parametrize(("land_type", "pnu"), [
    ("0", "4115010900104720001"), ("1", "4115010900204720001"),
])
def test_make_pnu(land_type, pnu):
    assert vacancy.make_pnu({
        "sigunguCd": "41150", "bjdongCd": "10900", "platGbCd": land_type,
        "bun": "472", "ji": "1",
    }) == pnu


def test_floor_and_unit_classification():
    units = [{"floor": 1, "ho": "101"}, {"floor": 2, "ho": "201"},
             {"floor": 3, "ho": "301"}, {"floor": 1, "ho": "102"},
             {"floor": 1, "ho": "103", "purpose": "연립 주택"}, {"floor": 1, "ho": "104"}]
    stores = [
        {"flrNo": "1 층", "hoNo": " 0101호", "bizesId": "S1", "bizesNm": "상점"},
        {"flrNo": "2층", "hoNo": ""},
        {"flrNo": "1", "hoNo": ""},
        {"flrNo": "1", "hoNo": "101"},
        {"flrNo": "1", "hoNo": "999"},
        {"flrNo": "", "hoNo": ""},
    ]
    result = vacancy.analyze_vacancy(units, stores)
    assert [item["status"] for item in result["units"]] == [
        "occupied", "occupied_floor", "vacant_candidate", "unknown", "excluded_non_commercial", "unknown",
    ]
    assert result["units"][0]["evidence"] == {
        "stores": [{"bizesId": "S1", "bizesNm": "상점"}, {"bizesId": None, "bizesNm": None}],
    }
    assert result["units"][3]["evidence"] == {"reason": "partial_floor"}
    assert result["units"][4]["purpose"] == "연립 주택"
    assert "status" not in units[4]
    assert result["stores_without_floor"] == 1
    assert result["stores_total"] == 6
    assert [
        (floor["floor"], floor["commercial_units"], floor["stores_on_floor"],
         floor["status"], floor["est_vacant_units"])
        for floor in result["floors"]
    ] == [
        (3, 1, 0, "vacant_candidate_floor", 1),
        (2, 1, 1, "occupied_full", 0),
        (1, 2, 1, "partial", 1),
    ]
    assert all(floor["uncertain_due_to_unfloored_stores"] for floor in result["floors"])
    assert not any(floor["uncertain_due_to_unfloored_stores"]
                   for floor in vacancy.analyze_vacancy(units, stores[:-1])["floors"])


@pytest.mark.parametrize("purpose", ["업무시설(오피스텔)", "아파트", "생활숙박시설", "기숙사"])
def test_excluded_only_floors_are_not_counted(purpose):
    result = vacancy.analyze_vacancy([{"floor": 4, "ho": "402", "purpose": purpose}], [])
    assert not result["floors"]
    assert result["units"][0]["status"] == "excluded_non_commercial"


def test_failed_store_query_does_not_infer_vacancy():
    units = [{"floor": 3, "ho": "301"}]
    result = vacancy.analyze_vacancy(units, [], complete=False)
    assert result["floors"][0]["status"] == "unknown"
    assert result["floors"][0]["est_vacant_units"] is None
    assert result["units"][0]["status"] == "unknown"
    assert result["units"][0]["evidence"] == {"reason": "incomplete_store_data"}
    assert vacancy.analyze_vacancy(units, [])["units"][0]["status"] == "vacant_candidate"


def test_mask_url():
    url = "https://example.test/?serviceKey=encoded%2B%2F%3D&key=pnu"
    assert vacancy.mask_url(url) == "https://example.test/?serviceKey=***&key=pnu"


def test_enrich_units_uses_recorded_floor_and_private_area():
    unit = {"dong": None, "floor": None, "ho": "305", "purpose": None, "area_m2": None}
    base = {"hoNm": "305호", "flrNo": 3, "mainPurpsCdNm": "소매점"}
    vacancy.enrich_units([unit], [], [
        dict(base, exposPubuseGbCd="1", area="89.74"),
        dict(base, exposPubuseGbCd="2", area="47.72"),
    ])
    assert (unit["floor"], unit["area_m2"], unit["purpose"]) == (3, 89.74, "소매점")


def test_pagination_keeps_partial_data_and_masks_errors(monkeypatch, capsys):
    key = "credential%2B%2F%3D"
    requested = []

    def open_page(url, timeout):
        requested.append(url)
        if len(requested) == 2:
            raise URLError(url + " " + key)
        payload = {"response": {"header": {"resultCode": "00"},
                                "body": {"totalCount": 2, "items": {"item": {"id": 1}}}}}
        return io.BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(vacancy, "urlopen", open_page)
    errors = []
    assert vacancy.request_rows("https://example.test/title", key, {"_type": "json"}, errors) == [{"id": 1}]
    assert all(f"&serviceKey={key}" in url for url in requested)
    assert "pageNo=2" in requested[1]
    assert errors[0]["url"].endswith("serviceKey=***")
    assert key not in capsys.readouterr().err
    assert key not in json.dumps(errors)


def test_select_buildings_excludes_residential_and_promotes_next_rank(monkeypatch):
    titles = [
        {"mgmBldrgstPk": "residential", "bldNm": "아파트", "platPlc": "주소 A",
         "mainPurpsCdNm": "공동주택 및 근린생활시설", "totArea": 1000},
        {"mgmBldrgstPk": "half", "bldNm": "복합", "newPlatPlc": "주소 B",
         "mainPurpsCdNm": "판매시설", "totArea": 900},
        {"mgmBldrgstPk": "commercial", "bldNm": "상가", "platPlc": "주소 C",
         "mainPurpsCdNm": "근린생활시설", "totArea": 800},
    ]

    def collect(building, key, errors, *, shared_blank_dong=False):
        if building["mgmBldrgstPk"] == "half":
            return {}, False, [{"purpose": "오피스텔"}, {"purpose": "소매점"}]
        assert building["mgmBldrgstPk"] == "commercial"
        return {}, False, [{"purpose": "소매점"}]

    monkeypatch.setattr(vacancy, "collect_units", collect)
    selected, excluded = vacancy.select_buildings(titles, 1, "key", [])
    assert [candidate[0]["mgmBldrgstPk"] for candidate in selected] == ["commercial"]
    assert [(entry["name"], entry["address"], entry["reason"]) for entry in excluded] == [
        ("아파트", "주소 A", "residential_main_purpose"),
        ("복합", "주소 B", "residential_unit_ratio_at_least_half"),
    ]
    assert excluded[1]["residential_units"] == 1
    assert excluded[1]["unit_count"] == 2


def test_store_no_data_code_is_success(monkeypatch):
    payload = b'{"header":{"resultCode":"03","resultMsg":"NODATA_ERROR"}}'
    monkeypatch.setattr(vacancy, "urlopen", lambda *args, **kwargs: io.BytesIO(payload))
    errors = []
    assert vacancy.request_rows(vacancy.STORE_URL, "key", {}, errors, store=True) == []
    assert errors == []


@pytest.mark.parametrize("field, value", [
    ("bun", None), ("bun", " "), ("ji", None), ("ji", ""), ("platGbCd", "2"), ("platGbCd", None),
])
def test_invalid_pnu(field, value):
    building = {"sigunguCd": "41150", "bjdongCd": "10900", "bun": "123", "ji": "0", "platGbCd": "0"}
    building[field] = value
    with pytest.raises(ValueError, match="PNU 구성 불가"):
        vacancy.make_pnu(building)


@pytest.mark.parametrize("step", ["getBrExposInfo", "getBrFlrOulnInfo", "getBrExposPubuseAreaInfo"])
def test_building_errors_prevent_vacancy_inference(monkeypatch, tmp_path, step):
    building = {"mgmBldrgstPk": "123", "sigunguCd": "41150", "bjdongCd": "10900",
                "bun": "1", "ji": "0", "platGbCd": "0"}
    monkeypatch.setattr(vacancy, "request_rows", lambda *args, **kwargs: [])
    units = [{"floor": 1, "ho": "101"}]
    summary = vacancy.save_building((building, units, [{"step": step}]), "", tmp_path, "today")
    assert summary["est_vacant_units"] is None
    assert summary["unknown"] == 1


@pytest.mark.parametrize("plat_type", [None, "2"])
def test_save_building_records_invalid_pnu(tmp_path, plat_type):
    building = {"mgmBldrgstPk": "123", "sigunguCd": "41150", "bjdongCd": "10900",
                "bun": "1", "ji": "0"}
    if plat_type is not None:
        building["platGbCd"] = plat_type
    summary = vacancy.save_building((building, [{"floor": 1, "ho": "101"}], []), "", tmp_path, "today")
    assert summary["errors"] == [{"step": "storeListInPnu", "reason": "PNU 구성 불가"}]
    assert summary["est_vacant_units"] is None


def test_rooftop_and_basement_fallback(monkeypatch):
    rows = [{"flrGbCd": "30", "flrNoNm": "1층", "dongNm": " a 동 ", "hoNm": "R1호"},
            {"flrGbCd": "10", "flrNo": 0, "flrNoNm": "2층", "dongNm": "a 동", "hoNm": "B201"}]
    monkeypatch.setattr(vacancy, "request_rows", lambda *args, **kwargs: rows)
    building = {"regstrKindCd": "3", "dongNm": "A동",
                **dict.fromkeys(("sigunguCd", "bjdongCd", "bun", "ji"), "1")}
    _, _, units = vacancy.collect_units(building, "", [])
    assert units[0]["dong"] == "A동"
    assert units[0]["floor_label"] == "옥탑"
    assert units[1]["floor"] == -2
    result = vacancy.analyze_vacancy(units, [])
    assert result["units"][0]["evidence"] == {"reason": "rooftop"}
    assert result["units"][0]["status"] == "excluded_non_commercial"
    assert [floor["floor"] for floor in result["floors"]] == [-2]


def test_blank_dong_and_pk_scoping(monkeypatch):
    rows = [{"dongNm": "A동", "mgmBldrgstPk": "123"}, {"dongNm": " ", "mgmBldrgstPk": "456"}]
    monkeypatch.setattr(vacancy, "request_rows", lambda *args, **kwargs: rows)
    building = {"mgmBldrgstPk": "123", "dongNm": " "}
    assert vacancy.building_rows(building, "endpoint", {}, "", []) == rows
    assert vacancy.building_rows(building, "endpoint", {}, "", [], shared_blank_dong=True) == rows[:1]


def test_ambiguous_blank_dong_is_excluded(monkeypatch):
    def request(url, *args, **kwargs):
        assert url.endswith("getBrFlrOulnInfo")
        return [{"flrNo": 1, "mgmBldrgstPk": "unrelated"}]

    monkeypatch.setattr(vacancy, "request_rows", request)
    parcel = {"sigunguCd": "41150", "bjdongCd": "10900", "bun": "1", "ji": "0", "platGbCd": "0",
              "mainPurpsCdNm": "판매시설", "platPlc": "주소"}
    titles = [dict(parcel, mgmBldrgstPk=pk, bldNm=pk) for pk in ("123", "456")]
    selected, excluded = vacancy.select_buildings(titles, 1, "", [])
    assert not selected
    assert [entry["reason"] for entry in excluded] == ["ambiguous_dong", "ambiguous_dong"]


def test_enrich_units_prefers_largest_private_use_and_keeps_other_uses():
    unit = {"dong": "a 동", "floor": 3, "ho": "305", "purpose": "기존 용도", "area_m2": None}
    base = {"dongNm": " A동 ", "hoNm": "305호", "flrNo": 3}
    vacancy.enrich_units([unit], [], [
        dict(base, exposPubuseGbCd="1", area="10", mainPurpsCdNm="오피스텔 (발코니)"),
        dict(base, exposPubuseGbCd="1", area="80", mainPurpsCdNm="소매점"),
        dict(base, exposPubuseGbCd="2", area="100", mainPurpsCdNm="시청"),
    ])
    assert (unit["purpose"], unit["area_m2"]) == ("소매점", 90)
    assert vacancy.analyze_vacancy([unit], [])["units"][0]["evidence"] == {"reason": "non_commercial_purpose"}
    assert vacancy.purpose_label("오피스텔 (발코니)") == "오피스텔"


def test_general_building_merges_split_sections_and_excludes_ancillary(monkeypatch):
    rows = [
        {"flrNo": 1, "mainPurpsCdNm": "소매점", "area": 50},
        {"flrNo": 1, "mainPurpsCdNm": "소매점 (부가어)", "area": 20},
        {"flrNo": 1, "mainPurpsCdNm": "화장실", "area": 10},
        {"flrNo": 2, "mainPurpsCdNm": "소매점", "area": 30},
    ]
    monkeypatch.setattr(vacancy, "request_rows", lambda *args, **kwargs: rows)
    building = dict.fromkeys(("sigunguCd", "bjdongCd", "bun", "ji"), "1")
    _, _, units = vacancy.collect_units(building, "", [])
    result = vacancy.analyze_vacancy(units, [])
    assert [(unit["floor"], unit["area_m2"]) for unit in units] == [(1, 70), (1, 10), (2, 30)]
    assert result["units"][1]["evidence"] == {"reason": "ancillary"}
    assert [floor["commercial_units"] for floor in result["floors"]] == [1, 1]


def test_archive_preserves_previous_outputs_and_collision(tmp_path):
    for name in ("current", "old", "_excluded/old"):
        path = tmp_path / name
        path.mkdir(parents=True)
        (path / "building.json").write_text(name)
    vacancy.archive_unselected_buildings(tmp_path, [{"mgmBldrgstPk": "current"}])
    assert (tmp_path / "current/building.json").exists()
    assert not (tmp_path / "old").exists()
    assert (tmp_path / "_excluded/old/building.json").read_text() == "_excluded/old"
    assert (tmp_path / "_excluded/old.1/building.json").read_text() == "old"
