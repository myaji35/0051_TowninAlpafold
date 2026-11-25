import json
from pathlib import Path

import pytest

from feasibility import calculate, check, load_property
from feasibility.render import render_html

PRESETS = Path(__file__).resolve().parents[1] / "feasibility" / "presets"
YEOKSAM_PRESET = PRESETS / "yeoksam_hotel_mg_2026-11-24.json"


def test_yeoksam_checks_match_requested_codes():
    prop = load_property(YEOKSAM_PRESET)
    warnings = check(prop)
    assert {warning["code"] for warning in warnings} == {"C1", "C3", "C4", "C5", "C6"}
    for warning in warnings:
        assert set(warning) == {"code", "severity", "message", "declared", "computed"}
        assert warning["severity"] in {"warn", "error"}
        if warning["code"] == "C3":
            assert warning["severity"] == "error"


def test_yeoksam_missing_15th_floor_triggers_c2():
    data = json.loads(YEOKSAM_PRESET.read_text())
    floors = data["building"]["floors"]
    data["building"]["floors"] = [floor for floor in floors if floor["name"] != "15층"]

    finding, = [warning for warning in check(load_property(data)) if warning["code"] == "C2"]
    assert finding["declared"]["연면적"] == 3073
    assert finding["declared"]["연면적"] - finding["computed"]["연면적"] == 185
    assert finding["declared"]["지상 면적"] - finding["computed"]["지상 면적"] == 185


def test_yeoksam_incorrect_floor_room_count_triggers_c9():
    data = json.loads(YEOKSAM_PRESET.read_text())
    floor = next(floor for floor in data["building"]["floors"] if floor["name"] == "15층")
    floor["rooms"] += 1

    finding, = [warning for warning in check(load_property(data)) if warning["code"] == "C9"]
    assert finding["declared"] == {"객실": 85}
    assert finding["computed"] == {"객실": 86}


def test_office_ignores_hotel_metric_labels():
    data = json.loads((PRESETS / "sample_office_lease.json").read_text())
    data["declared"] = {"metrics": {"ADR": 240_000}}
    assert "C3" not in {warning["code"] for warning in check(load_property(data))}
    data["declared"]["metrics"]["명목임대료"] = 90_000
    assert "C3" in {warning["code"] for warning in check(load_property(data))}


def test_funding_zoning_and_unit_count_failures():
    data = json.loads((PRESETS / "sample_office_lease.json").read_text())
    data["site"]["coverage_limit_pct"] = 40
    data["declared"] = {"units": 2, "total_area_m2": 335}
    data["building"]["floors"][0]["units"] = 1
    data["financing"]["equity"] = 200_000_000
    assert {warning["code"] for warning in check(load_property(data))} == {"C2", "C7", "C8", "C9"}


def test_render_translates_warning_keys_and_formats_units():
    prop = load_property(YEOKSAM_PRESET)
    report = render_html(prop)
    panel = report.split("검산 경고</h2>", 1)[1]
    for key in ("before_interest_on_cost_pct", "after_interest_on_cost_pct",
                "after_interest_on_equity_pct", "gross_profit", "net_profit",
                "cost", "tax", "debt_repayment", "equity_recovery"):
        assert key not in report
    assert "이자 전 수익률 15.4%, 이자 후 12.4%, 자기자본 62.5%" in panel
    assert "오류 C3" in panel
    assert "주의 C5" in panel
    assert "총액 차익 297.0억 원" in panel


def test_office_render_uses_lease_indicators_in_same_layout():
    report = render_html(load_property(PRESETS / "sample_office_lease.json"))
    for label in ("토지/건물 현황", "부동산 매입현황", "예상 운영손익", "예상 매각손익",
                  "명목임대료", "실효임대료", "공실률"):
        assert label in report
    assert "RevPAR" not in report


@pytest.mark.parametrize(("address", "lot", "expected"), [
    ("서울 중구 명동 2가 31-1", "31-1", None),
    ("서울 중구 명동 2가 31-1", "2", "31-1"),
    ("시험리 산 42-7", " 산 42 - 7 ", None),
    ("시험리 산 42-7", "42-7", "산42-7"),
    ("시험리 42-7", "산 42-7", "42-7"),
])
def test_c1_uses_final_lot_and_compares_mountain_prefix(address, lot, expected):
    data = json.loads(YEOKSAM_PRESET.read_text())
    data["site"]["address"] = address
    data["site"]["parcels"][0]["lot"] = lot
    findings = [warning["declared"] for warning in check(load_property(data)) if warning["code"] == "C1"]
    assert findings == ([] if expected is None else [expected])


@pytest.mark.parametrize(("field", "label", "offset", "warns"), [
    ("far_pct", "용적률", 0.5, False), ("far_pct", "용적률", 0.501, True),
    ("coverage_pct", "건폐율", -0.5, False), ("coverage_pct", "건폐율", -0.501, True),
])
def test_c10_warns_only_above_half_percentage_point(field, label, offset, warns):
    data = json.loads(YEOKSAM_PRESET.read_text())
    actual = calculate(load_property(data))["areas"][field]
    data["declared"][field] = actual + offset
    prop = load_property(data)
    findings = [warning for warning in check(prop) if warning["code"] == "C10"]
    if warns:
        finding, = findings
        assert finding["severity"] == "warn"
        assert finding["declared"] == {label: actual + offset}
        assert finding["computed"] == {label: actual}
        assert f"{label} {actual:,.1f}%" in render_html(prop)
    else:
        assert not findings


def test_c5_prefers_net_profit_when_declared_matches_gross_and_net():
    data = json.loads((PRESETS / "sample_office_lease.json").read_text())
    data["exit"].update(cost_rate=0.002, tax_rate=0)
    sale = calculate(load_property(data))["exit"]
    data["declared"] = {"exit_profit": sale["net_profit"]}
    assert abs(sale["gross_profit"] - sale["net_profit"]) <= 10_000_000
    assert "C5" not in {warning["code"] for warning in check(load_property(data))}

    data["exit"].update(cost_rate=0.02)
    data["declared"]["exit_profit"] = sale["gross_profit"]
    assert "C5" in {warning["code"] for warning in check(load_property(data))}


def test_c4_does_not_warn_when_unlevered_yields_are_all_equal():
    data = json.loads((PRESETS / "sample_office_lease.json").read_text())
    data.pop("financing")
    yields = calculate(load_property(data))["yields"]
    rate = yields["before_interest_on_cost_pct"]
    assert set(yields.values()) == {rate}
    data["declared"] = {"yield_pct": rate}
    assert "C4" not in {warning["code"] for warning in check(load_property(data))}


@pytest.mark.parametrize(("value", "warns"), [(90_440, True), (90_450, True), (90_451, False), (99_600, False)])
def test_c3_lease_rents_use_half_percent_relative_tolerance(value, warns):
    data = json.loads((PRESETS / "sample_office_lease.json").read_text())
    data["declared"] = {"metrics": {"명목임대료": value}}
    findings = {warning["code"] for warning in check(load_property(data))}
    assert ("C3" in findings) == warns


def test_warning_values_follow_sources_and_format_complex_c11_values():
    data = json.loads(YEOKSAM_PRESET.read_text())
    data["declared"]["total_area_m2"] = 3000
    data["declared"]["source"] = {"total_area_m2": {"kind": "public", "status": "ok", "source": "건축물대장"}}
    data["references"] = {"source_mismatches": [
        {"field": "site.테스트", "manual": [False, "공원"], "public": {"해당": True, "목록": ["가상구역"]},
         "source": "가상 조회"},
    ]}
    report = render_html(load_property(data))
    assert '표기 <span class="got" title="건축물대장">연면적 3,000.0㎡</span>' in report
    assert '계산 <span class="not-got">연면적 3,073.0㎡</span>' in report
    assert '표기 <span class="not-got">아니오 / 공원</span>' in report
    assert '조회 <span class="got" title="가상 조회">해당: 예 / 목록: 가상구역</span>' in report
    assert "가정" not in report
