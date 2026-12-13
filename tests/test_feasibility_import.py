import json
import re
from collections import Counter
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from feasibility.import_xls import _floors, find_label, import_sheet
from feasibility.model import load_property
from feasibility.studio import analyze

PRESETS = Path(__file__).resolve().parents[1] / "feasibility" / "presets"

PRIVATE = re.compile(r"TEL|010-|\d{6}-|채권최고액|소유권보존")

# Check known names without storing the worksheet's private text in the repository.
PRIVATE_NAME_DIGESTS = {
    "2200ef76c134ad53760f081bf6673b3ad691ab2374daa39ece529020a5388d17",
    "052c38aa31e316ed6ce3badb7a713c2e36781f1ff0b2202f2fd31e52b7cc7bb4",
    "b99e970ec8dd85ffacbf82cabac02603114902e96f7079b80f7e3abce4fc83ef",
    "409d26f7b7d6814f52e42bd8eb181c0209c7496fcf5fac6e12a1be5f9e9ad6c5",
    "2fdd440dd37c9a9e33336d08285d158d9ed6d798721ca9143312d05ccc5cb066",
    "91e135c50755bfc03a7a105bf06ffb6f84d315274d71c08fb413caf544fd300a",
    "3d3332057f255ff8acdb120cbf85edeb3a7a973c859f48fc662aa10ea7da2dae",
    "f9025f4147fdf6f594c2fbf68e4d013aa810f23de25349ff9adecdff7c59661c",
}


@pytest.mark.parametrize("shift", [0, 1, 3])
def test_find_label_uses_cell_position(shift):
    rows = [["", ""]] * shift + [["주소지", "주      소"], ["시설\n공사비", "호텔 시설공사비"]]
    sheet = SimpleNamespace(nrows=len(rows), ncols=2, cell_value=lambda r, c: rows[r][c])
    assert find_label(sheet, "주소") == (shift, 1)
    assert find_label(sheet, "(?:호텔)?시설공사비", column=1) == (shift + 1, 1)
    assert find_label(sheet, "주소", start=shift + 1) is None
    assert find_label(sheet, "주소", stop=shift) is None


def test_mz_presets_are_public_and_analyzable():
    groups = Counter()
    for path in sorted(PRESETS.glob("mz_*.json")):
        text = path.read_text(encoding="utf-8")
        assert not PRIVATE.search(text)
        names = (match[1] for match in re.finditer(r"(?=([가-힣]{3}))", text))
        assert all(sha256(name.encode()).hexdigest() not in PRIVATE_NAME_DIGESTS for name in names)
        data = json.loads(text)
        prop = load_property(data)
        groups[prop.meta.project_key] += 1
        assert prop.meta.scenario
        assert prop.meta.company == "(주)엠지그룹"
        assert prop.meta.author is prop.meta.contact is prop.meta.client is None
        assert prop.site.latitude and prop.site.longitude
        assert prop.site.source["latitude"] == prop.site.source["longitude"] == "수기·근사"
        result = analyze(data)
        assert "error" not in result
        assert result["costs"]["total"] == pytest.approx(prop.declared.metrics["사업비 계"], abs=1)
        assert any(warning["code"] == "C3" for warning in result["warnings"])
        assert result["annual"]["net"] / 12 - prop.declared.metrics["월수익"] == pytest.approx(0, abs=1)
        assert sum(warning["code"] == "MZ" for warning in result["warnings"]) == 0
    assert groups == {"pagoda": 4, "yeoksam-goodpeople": 1, "sillim-white-tower": 1}


def test_mz_split_b_has_two_active_loans():
    prop = load_property(PRESETS / "mz_pagoda_split-b.json")
    loans = {loan.name: loan for loan in prop.financing.tranches}
    assert loans["부동산담보대출"].amount == 3_700_000_000
    assert loans["관광기금"].interest_rate == 0.0255
    assert loans["관광기금"].amount == pytest.approx(3_662_653_518.06)
    assert sum(floor.rooms or 0 for floor in prop.building.floors) == 27


@pytest.fixture
def scenario_rows():
    rows = [
        {0: "프로젝트명", 2: "공개 프로젝트"},
        {0: "개발목적", 2: "용도변경"},
        {0: "주소", 2: "서울 낙원동 150-1번지"},
        {0: "토지", 1: "150-1", 2: 300},
        {1: "계"},
        {0: "지역/지구", 1: "상업지역", 5: "지구단위계획", 6: "건폐율60%"},
        {0: "연면적", 1: 200, 3: 50, 4: 10},
        {0: "1층", 1: 100, 3: "사무실", 4: "호텔 객실10"},
        {0: "건폐율", 1: 0.5, 3: "용적율", 4: 200},
        {0: "건축면적", 1: 50},
        {0: "∎ 사업비"},
        {0: "부동산금액", 3: 100},
        {1: "취득세", 2: 0.05},
        {0: "호텔시설공사비", 1: 50, 2: 100, 3: 0.5},
        {5: "총자기자본금", 8: 20},
        {1: "사업비계", 3: 110},
        {0: "수입", 1: 10, 5: "매각금액", 7: 100, 8: 130},
        {1: "객단가", 2: 10, 4: .05, 5: "OCC", 6: .8},
        {5: "매각이익(매각금액-총사업비)", 8: 20},
        {1: "월운영비", 2: .38},
        {0: "-금융이자", 1: 80, 2: .04},
        {1: "월수익", 3: 10, 5: "◐ADR", 6: 8},
        {1: "월수익(금융이자제외)", 3: 20, 5: "◐ARR", 6: 10},
    ]
    return rows


def import_rows(rows, *, name="공개 시나리오", width=9, unreadable=()):
    def cell_value(r, c):
        assert 0 <= r < len(rows) and 0 <= c < width
        assert (r, c) not in unreadable
        return rows[r].get(c, "")

    return import_sheet(SimpleNamespace(
        name=name, nrows=len(rows), ncols=width, cell_value=cell_value,
    ))


@pytest.mark.parametrize("private", [
    "02-123-4567", "051-1234-5678", "901231-", "901231-1",
    "채권최고액", "소유자", "소유권", "지분", "상속", "임차인",
])
def test_import_redacts_private_strings(scenario_rows, private):
    for row, col in [(0, 2), (1, 2), (2, 2), (5, 1), (7, 3), (7, 4)]:
        scenario_rows[row][col] += f" ({private})"
    name, data = import_rows(scenario_rows, name=f"시나리오 {private}")
    assert private not in json.dumps(data, ensure_ascii=False)
    assert private not in name


@pytest.mark.parametrize("label", ["갑 구", "을 구", "고객 정보", "TEL"])
def test_import_ignores_private_rows(scenario_rows, label):
    scenario_rows.insert(6, {0: label, 5: "지구단위계획", 6: "건폐율99%"})
    _, data = import_rows(scenario_rows, unreadable={(6, 5), (6, 6)})
    assert data["site"]["coverage_limit_pct"] == 60


def test_shared_address_row_ignores_tel_block(scenario_rows):
    scenario_rows[2].update({6: "TEL", 7: "02-123-4567"})
    _, data = import_rows(scenario_rows, unreadable={(2, 7)})
    assert data["site"]["address"] == "서울 낙원동 150-1번지"


def test_private_birth_pattern_is_not_imported_as_a_parcel(scenario_rows):
    scenario_rows.insert(4, {1: "901231-1", 2: 100})
    _, data = import_rows(scenario_rows)
    assert [parcel["lot"] for parcel in data["site"]["parcels"]] == ["150-1"]


def test_optional_work_and_medical_floor(scenario_rows):
    scenario_rows[13][1] = 0
    scenario_rows.insert(17, {0: "1. 메디컬 임대수익 예상", 3: 500})
    _, data = import_rows(scenario_rows)
    assert data["construction"] == {"area_pyeong": 0, "cost_per_pyeong": 0}
    assert "revenue" not in data["building"]["floors"][0]


@pytest.mark.parametrize(("row", "col", "value", "width", "label"), [
    (8, 4, "미정", 9, "용적"),
    (16, 8, "", 8, "매각금액"),
    (20, 1, "미정", 9, "금융이자"),
    (12, 1, "", 9, "취득세"),
])
def test_required_value_errors(scenario_rows, row, col, value, width, label):
    scenario_rows[row][col] = value
    with pytest.raises(ValueError, match=label):
        import_rows(scenario_rows, width=width)


@pytest.mark.parametrize(("value", "label", "rate"), [
    (1, "취득세", 1), (1, "취득세(%)", 0.01), (4.6, "취득세", .046),
    ("4.6%", "취득세", .046),
])
def test_unformatted_rate(scenario_rows, value, label, rate):
    scenario_rows[12].update({1: label, 2: value})
    _, data = import_rows(scenario_rows)
    assert data["acquisition"]["tax_rate"] == pytest.approx(rate)
    assert data["building"]["far_pct"] == 200


def test_searches_stay_in_their_sections(scenario_rows):
    scenario_rows[6].update({7: "지구단위계획", 8: "건폐율99%"})
    scenario_rows[13].update({2: 100, 4: "총자기자본금", 7: 999})
    scenario_rows[16][4] = "객단가"
    scenario_rows[16][3] = "◐ADR"
    scenario_rows[17][0] = "◐ARR"
    scenario_rows[17][2] = 10
    scenario_rows[18][0] = "매각이익(매각금액-총사업비)"
    del scenario_rows[8][3]
    scenario_rows.insert(9, {3: "용적률", 4: 200})
    _, data = import_rows(scenario_rows)
    assert data["building"]["far_pct"] == 200
    assert data["site"]["coverage_limit_pct"] == 60
    assert data["financing"]["equity"] == 2_000_000_000
    assert data["declared"]["metrics"]["ADR"] == 80_000
    assert data["declared"]["metrics"]["ARR"] == 100_000
    assert data["operation"]["revenue"]["adr"] == 100_000
    assert data["declared"]["exit_profit"] == 2_000_000_000


def test_search_does_not_use_late_tax_or_monthly_income(scenario_rows):
    scenario_rows[12].clear()
    scenario_rows.append({1: "취득세", 2: .05})
    with pytest.raises(ValueError, match="취득세"):
        import_rows(scenario_rows)
    scenario_rows[12].update({1: "취득세", 2: .05})
    del scenario_rows[21][1]
    scenario_rows.extend([{}] * 8 + [{1: "월수익", 3: 10}])
    with pytest.raises(ValueError, match="월수익"):
        import_rows(scenario_rows)


@pytest.mark.parametrize("same_row", [True, False])
def test_tourism_loan_uses_local_label(scenario_rows, same_row):
    scenario_rows[14][4] = "관광기금"
    scenario_rows[21:21] = [
        {1: 99, 2: .02, 3: 50},
        {0: "관광기금", **({1: 10, 2: .02, 3: 20} if same_row else {})},
        *([] if same_row else [{1: 10, 2: .02, 3: 20}]),
    ]
    _, data = import_rows(scenario_rows)
    assert data["financing"]["tranches"][-1]["amount"] == 1_000_000_000


def test_tourism_budget_label_does_not_activate_unrelated_loan(scenario_rows):
    scenario_rows[14][5] = "관광기금"
    scenario_rows.insert(15, {5: "총자기자본금", 8: 20})
    scenario_rows.insert(22, {1: 99, 2: .02, 3: 50})
    _, data = import_rows(scenario_rows)
    assert len(data["financing"]["tranches"]) == 1


def test_floor_subtotal_and_short_rows():
    rows = [["1층", 100, "", "사무실"], ["", 50], ["", 50, "소계"],
            ["", 20, "", "", "호텔 객실2"], ["", 99, "", "합계"]]
    sheet = SimpleNamespace(nrows=len(rows), ncols=5,
                            cell_value=lambda r, c: rows[r][c])
    floor, = _floors(sheet, 0, len(rows), False)
    assert floor["area_m2"] == 120


@pytest.mark.parametrize(("label", "adjacent", "expected"), [
    ("건축면적(평)", 30, 165.29),
    ("건축면적(㎡)", "", 50),
    ("건축면적", "㎡", 50),
])
def test_footprint_units(scenario_rows, label, adjacent, expected):
    scenario_rows[9].update({0: label, 2: adjacent})
    _, data = import_rows(scenario_rows)
    assert data["building"]["footprint_m2"] == pytest.approx(expected, abs=.01)


@pytest.mark.parametrize(("address", "matches"), [
    ("서울 낙원동 150-1번지", True), ("서울 낙원동 150-10", False),
    ("서울 낙원동 150-1-2", False), ("서울 새낙원동 150-1", False),
])
def test_location_requires_lot_boundary(scenario_rows, address, matches):
    scenario_rows[2][2] = address
    _, data = import_rows(scenario_rows)
    assert ("latitude" in data["site"]) == matches


def test_white_tower_charges_hotel_expense_once():
    from feasibility import calculate

    data = json.loads((PRESETS / "mz_sillim-white-tower_yeoksam.json").read_text())
    result = calculate(load_property(data))
    hotel = 107 * 150_000 * 30 * .75
    medical = 25_000_000
    assert result["monthly"]["revenue"] == pytest.approx(hotel + medical)
    assert result["monthly"]["expense"] == pytest.approx(hotel * .36)
    assert result["lease"]["noi"] == pytest.approx(medical * 12)
    assert result["annual"]["net"] == pytest.approx(2_048_440_000, abs=1)

    # Legacy mixed-use inputs still apply the rate to all revenue.
    data["operation"].pop("expense_scope")
    legacy = calculate(load_property(data))
    assert result["monthly"]["net"] - legacy["monthly"]["net"] == pytest.approx(9_000_000)


def test_import_separates_medical_income_from_hotel_expenses(scenario_rows):
    scenario_rows[7][4] = "메디컬"
    scenario_rows.insert(17, {0: "1. 메디컬 임대수익 예상", 3: 500})
    _, data = import_rows(scenario_rows)
    assert data["building"]["floors"][0]["revenue"]["monthly_management_income"] == 5_000_000
    assert data["operation"].get("expense_scope") == "hotel"
