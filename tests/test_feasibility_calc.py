import json
from pathlib import Path

import pytest

from feasibility import calculate, load_property
from feasibility.render import render_html

PRESETS = Path(__file__).resolve().parents[1] / "feasibility" / "presets"
HOTEL = PRESETS / "yeoksam_hotel_mg_2026-11-24.json"
OFFICE = PRESETS / "sample_office_lease.json"


def test_yeoksam_hotel():
    prop = load_property(HOTEL)
    result = calculate(prop)
    assert result["costs"]["total"] / 1e8 == pytest.approx(302.96, abs=0.01)
    monthly = result["monthly"]
    assert monthly["full_revenue"] / 10_000 == 71_400
    assert monthly["revenue"] / 10_000 == 60_690
    assert monthly["expense"] / 10_000 == pytest.approx(21_848, abs=0.5)
    assert monthly["interest"] / 10_000 == pytest.approx(7_600, abs=2)
    assert result["annual"]["net"] / 1e8 == pytest.approx(37.5, abs=0.05)
    assert result["annual"]["before_interest"] / 1e8 == pytest.approx(46.6, abs=0.05)
    assert [round(value, 1) for value in result["yields"].values()] == [15.4, 12.4, 62.5]
    assert result["exit"]["gross_profit"] / 1e8 == pytest.approx(297, abs=0.1)
    assert result["exit"]["equity_recovery"] == 35_700_000_000
    assert result["exit"]["cost"] is None
    assert result["exit"]["tax"] is None
    assert result["exit"]["net_profit"] is None
    assert result["exit"]["net_status"] == "매각비용·세금 미입력(순액 미산출)"
    assert result["hotel"]["revpar"] == 238_000
    assert result["areas"]["floor_rooms"] == 85
    assert result["areas"]["total_m2"] == 3073
    html = render_html(prop, result)
    for marker in ("303", "37.5", "62.5", "238,000", "C1", "C6", "좌표 미확보", "미반영",
                   "총액 차익", "매각비용·세금 미입력(순액 미산출)", "대출 상환 후 자기자본 회수액"):
        assert marker in html


def test_office_hold():
    result = calculate(load_property(OFFICE))
    assert result["hotel"] is None
    assert result["monthly"]["revenue"] == 10_000_000
    assert result["lease"]["noi"] == 96_000_000
    assert result["annual"]["net"] == 72_000_000
    assert list(result["yields"].values()) == pytest.approx(
        [96 / 1050 * 100, 72 / 1050 * 100, 72 / 550 * 100]
    )
    sale = result["exit"]
    assert sale["price"] == 1_600_000_000
    assert sale["gross_profit"] == 550_000_000
    assert sale["cost"] == 32_000_000
    assert sale["tax"] == 103_600_000
    assert sale["net_profit"] == 414_400_000
    assert sale["net_status"] is None
    assert sale["equity_recovery"] == 964_400_000


@pytest.mark.parametrize(("missing_rate", "label"), [("cost_rate", "매각비용"), ("tax_rate", "세금")])
def test_exit_net_profit_requires_both_rates(missing_rate, label):
    data = json.loads(OFFICE.read_text())
    del data["exit"][missing_rate]

    sale = calculate(load_property(data))["exit"]
    assert sale["net_profit"] is None
    assert sale["net_status"] == f"{label} 미입력(순액 미산출)"


def test_exit_accepts_zero_cost_and_tax_rates():
    data = json.loads(OFFICE.read_text())
    data["exit"].update(cost_rate=0, tax_rate=0)

    sale = calculate(load_property(data))["exit"]
    assert sale["net_profit"] == sale["gross_profit"] == 550_000_000
    assert sale["net_status"] is None


def test_floor_overrides_and_one_time_sales():
    data = json.loads(HOTEL.read_text())
    del data["operation"]["revenue"]["rooms"]
    data["building"]["floors"][2]["revenue"] = {
        "kind": "lease", "monthly_rent_per_pyeong": 100_000, "vacancy": 0.1
    }
    data["building"]["floors"][-1]["revenue"] = {
        "kind": "sale", "price_per_pyeong": 50_000_000, "sale_rate": 0.8, "sale_cost": 500_000
    }
    result = calculate(load_property(data))
    assert result["hotel"]["rooms"] == 81
    assert result["lease"]["noi"] == pytest.approx(70 / 3.3058 * 90_000 * 0.64 * 12)
    assert result["sale"]["profit"] == pytest.approx(
        185 / 3.3058 * 50_000_000 * 0.8 - 30_295_800_000 - 500_000
    )


def test_per_pyeong_exit_requires_basis():
    data = json.loads(OFFICE.read_text())
    data["exit"] = {"method": "price_per_pyeong", "price_per_pyeong": 15_000_000}
    with pytest.raises(ValueError, match="exit.basis"):
        load_property(data)
    data["exit"]["basis"] = "building"
    assert calculate(load_property(data))["exit"]["price"] == 1_500_000_000


def test_lease_area_falls_back_per_eligible_floor():
    data = json.loads(OFFICE.read_text())
    data["building"]["floors"] = [
        {"name": "지하", "level": "below", "area_m2": 90, "lease_area_m2": 85, "use": "주차장"},
        {"name": "1층", "level": "above", "area_m2": 100, "lease_area_m2": 70, "use": "업무시설"},
        {"name": "2층", "level": "above", "area_m2": 110, "use": "업무시설"},
        {"name": "3층", "level": "above", "area_m2": 130, "lease_area_m2": 120, "use": "숙박",
         "revenue": {"kind": "hotel", "rooms": 5, "adr": 100_000, "occupancy": 0.5}},
        {"name": "4층", "level": "above", "area_m2": 100, "lease_area_m2": 0, "use": "공용"},
    ]
    result = calculate(load_property(data))
    lease, = [row for row in result["revenue_rows"] if row["kind"] == "lease"]
    assert lease["area_pyeong"] == pytest.approx((70 + 110) / 3.3058)
    assert lease["monthly_rent"] == pytest.approx((70 + 110) / 3.3058 * 90_000)


@pytest.mark.parametrize(("preset", "kind", "field", "size"), [
    (HOTEL, "hotel", "rooms", 40), (OFFICE, "lease", "area_m2", 70),
])
def test_explicit_base_quantity_survives_floor_override(preset, kind, field, size):
    data = json.loads(preset.read_text())
    data["operation"]["revenue"][field] = size
    override = ({"kind": "lease", "monthly_rent_per_pyeong": 100_000, "vacancy": 0.1}
                if kind == "hotel" else {"kind": "sale", "price_per_pyeong": 3_000_000, "sale_rate": 1})
    if kind == "hotel":
        # An explicit base quantity still drives revenue when no floor is assigned to the base.
        floor = next(floor for floor in data["building"]["floors"] if floor["name"] == "3층")
        data["building"]["floors"] = [floor]
    else:
        floor = data["building"]["floors"][0]
    floor["revenue"] = override
    result = calculate(load_property(data))
    base, = [row for row in result["revenue_rows"] if row["kind"] == kind]
    if kind == "hotel":
        assert base["rooms"] == 40
        assert base["monthly_revenue"] == 40 * 280_000 * 30 * 0.85
    else:
        assert base["area_pyeong"] == pytest.approx(70 / 3.3058)


def test_floor_rooms_exclude_nonhotel_overrides_and_use_overridden_room_count():
    data = json.loads(HOTEL.read_text())
    del data["operation"]["revenue"]["rooms"]
    third = next(floor for floor in data["building"]["floors"] if floor["name"] == "3층")
    third["revenue"] = {"kind": "lease", "monthly_rent_per_pyeong": 100_000, "vacancy": 0.1}
    result = calculate(load_property(data))
    assert result["areas"]["floor_rooms"] == result["hotel"]["rooms"] == 78

    fourth = next(floor for floor in data["building"]["floors"] if floor["name"] == "4층")
    fourth["revenue"] = {"kind": "hotel", "rooms": 3}
    result = calculate(load_property(data))
    assert result["areas"]["floor_rooms"] == result["hotel"]["rooms"] == 74


@pytest.mark.parametrize(("preset", "fields", "kind"), [
    (OFFICE, {"price_per_pyeong": 3_000_000, "sale_rate": 0.8}, "sale"),
    (OFFICE, {"adr": 100_000, "occupancy": 0.5}, "hotel"),
    (HOTEL, {"monthly_rent_per_pyeong": 100_000, "vacancy": 0.1}, "lease"),
])
def test_revenue_kind_is_inferred_for_base_and_floor_override(preset, fields, kind):
    data = json.loads(preset.read_text())
    floor = data["building"]["floors"][0]
    floor["revenue"] = fields.copy()
    prop = load_property(data)
    assert prop.building.floors[0].revenue.kind == kind

    data["operation"]["revenue"] = fields.copy()
    del floor["revenue"]
    assert load_property(data).operation.revenue.kind == kind


def test_explicit_null_optional_blocks_use_defaults():
    data = json.loads(OFFICE.read_text())
    blocks = ("construction", "financing", "declared", "references", "exit", "registry")
    missing = {key: value for key, value in data.items() if key not in blocks}
    result = calculate(load_property({**missing, **dict.fromkeys(blocks)}))
    assert result == calculate(load_property(missing))
    assert result["financing"]["tranches"] == []


@pytest.mark.parametrize("expenses", [10_000_000, 11_000_000])
def test_nonpositive_noi_cannot_produce_cap_rate_exit_price(expenses):
    data = json.loads(OFFICE.read_text())
    data["operation"]["monthly_expense"] = expenses
    data["declared"] = {"exit_profit": 1}
    prop = load_property(data)
    result = calculate(prop)
    sale = result["exit"]
    assert all(sale[key] is None for key in ("price", "yield_pct", "gross_profit", "net_profit", "equity_recovery"))
    assert sale["price_status"] == "NOI 0 이하 — 환원율 매각가 산출 불가"
    assert sale["price_status"] in render_html(prop, result)


def test_direct_footprint_and_adr_follow_input_sources():
    data = json.loads(HOTEL.read_text())
    fetched = {"kind": "공공", "status": "ok", "source": "가상 조회"}
    data["building"].update(footprint_m2=185, source={"footprint_m2": fetched})
    data["operation"]["revenue"]["source"] = {"adr": fetched}
    report = render_html(load_property(data))
    assert '건축면적</th><td><span class="got" title="가상 조회">185.0㎡' in report
    assert 'ADR</th><td><span class="got" title="가상 조회">280,000원' in report
    assert 'RevPAR</th><td><span class="not-got">238,000원' in report

    data["building"]["source"]["footprint_m2"] = {**fetched, "status": "error"}
    report = render_html(load_property(data))
    assert '건축면적</th><td><span class="not-got" title="가상 조회">' in report
