import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from feasibility import check, load_property
from feasibility.cli import main
from feasibility import registry
from feasibility.render import render_html

FIXTURES = Path(__file__).parent / "fixtures" / "feasibility"
PRESET = Path(__file__).parents[1] / "feasibility" / "presets" / "sample_office_lease.json"
HOTEL = PRESET.with_name("yeoksam_hotel_mg_2026-11-24.json")
SAMPLE = FIXTURES / "registry_sample_678-8.txt"


@pytest.mark.parametrize("rights", [
    "【 갑 구 】 ( 소유권에 관한 사항 )\n2    소유권대지권    건물의 표시",
    "【 갑 구 】\n【 을 구 】\n1    지상권설정    공동담보 건물의 표시 서울특별시 강남구 역삼동 678-8",
    "【 을 구 】\n【 공동담보목록 】\n[건물] 서울특별시 강남구 역삼동 678-8",
], ids=["L1", "L4", "joint-collateral"])
def test_registry_land_kind_ignores_building_references(rights):
    text = "【 표 제 부 】 ( 토지의 표시 )\n" + rights
    assert registry.parse_registry_text(text)["kind"] == "land"


@pytest.mark.parametrize("title", [
    "( 1동의 건물의 표시 )\n( 대지권의 목적인 토지의 표시 )",
    "( 건물\n의 표시 )",
], ids=["B1", "line-break"])
def test_registry_building_kind_from_title(title):
    assert registry.parse_registry_text(f"【 표 제 부 】 {title}\n【 갑 구 】")["kind"] == "building"


@pytest.mark.parametrize(("heading", "title", "kind"), [
    ("토지", "건물의 표시", "land"),
    ("건물", "토지의 표시", "building"),
    ("집합건물", "대지권의 목적인 토지의 표시", "building"),
])
def test_registry_kind_prefers_pdf_heading(heading, title, kind):
    text = f"등기사항전부증명서\n  [{heading}] 서울특별시 강남구 역삼동 678-8\n【 표 제 부 】 ( {title} )"
    assert registry.parse_registry_text(text)["kind"] == kind


def test_registry_parses_and_masks():
    text = (FIXTURES / "registry.txt").read_text()
    data = registry.parse_registry_text(text)
    assert data["gap"][0] == {"rank": "1", "purpose": "소유권이전", "receipt_date": "2025-01-04",
                              "cause_date": "2025-01-02",
                              "cause": "매매", "holders": ["가○○"]}
    assert data["gap"][1]["holders"] == ["○○○"]
    assert data["eul"][0]["holders"] == ["허○○"]
    assert data["eul"][0]["max_claim"] == 120_000_000
    assert data["eul"][1]["claim_amount"] == 30_000_000
    assert data["eul"][1]["holders"] == ["(주)가상은행"]
    redacted = registry._redact(text)
    assert all(marker in redacted for marker in ("######-#######", "(######)", "###-####-####"))
    for raw in ("가상별", "허구별", "991399", "991398", "000-0000-0000"):
        assert raw not in json.dumps(data, ensure_ascii=False)


def test_cli_registry_shows_only_redacted_summary(monkeypatch, tmp_path):
    text = (FIXTURES / "registry.txt").read_text()
    runner = Mock(return_value=Mock(stdout=text))
    monkeypatch.setattr(registry.subprocess, "run", runner)
    pdf = tmp_path / "fixture.pdf"
    photo = tmp_path / "fixture.gif"
    photo.write_bytes(bytes.fromhex("47494638396101000100800000000000ffffff21f90401000000002c00000000010001000002024401003b"))
    assert main(["--input", str(PRESET), "--registry", str(pdf), "--photo", str(photo),
                 "--out", str(tmp_path), "--no-pdf"]) == 0
    assert runner.call_args.args[0][:2] == ["pdftotext", "-layout"]
    assert runner.call_args.args[0][-2:] == [str(pdf), "-"]
    html = (tmp_path / "feasibility.html").read_text()
    assert "○○○" in html and "주식회사 가상법인" not in html
    assert "채권최고액 합계 1.2억 원" in html
    assert 'title="등기부(첨부 PDF)"' in html
    assert 'src="data:image/gif;base64,' in html
    assert "가상별" not in html and "991399" not in html and str(pdf) not in html
    data = json.loads((tmp_path / "feasibility.json").read_text())
    assert data["registry"]["status"] == "ok"
    assert data["registry"]["summary"]["current_owner"] == ["○○○"]
    assert "주식회사 가상법인" not in json.dumps(data, ensure_ascii=False)
    assert data["registry"]["gap"][0]["holders"] == ["가○○"]


def test_registry_tool_failure_omits_subprocess_details(monkeypatch, tmp_path):
    monkeypatch.setattr(registry.subprocess, "run", Mock(side_effect=OSError("가상별")))
    assert registry.parse_registry(tmp_path / "unreadable.pdf") == {
        "gap": [], "eul": [], "status": "error", "reason": "등기부 텍스트 추출 실패"}


@pytest.mark.parametrize(("fragment", "masked"), [
    ("1980.01.02", "######"),
    ("1980년 1월 2일생", "######생"),
    ("생년월일 800101", "생년월일 ######"),
    ("(19800102)", "(######)"),
    ("(02) 1234-5678", "###-####-####"),
    ("0507-1234-5678", "###-####-####"),
    ("800101-1●●●●●●", "######-#######"),
])
def test_registry_masks_additional_birth_and_phone_formats(fragment, masked):
    assert registry._redact(fragment) == masked


def test_registry_keeps_receipt_dates_and_claim_amounts():
    receipt, amount = "2022년6월13일", "120,000,000"
    text = f"""【을구】 (소유권 이외의 권리에 관한 사항)
1    근저당권설정    {receipt}    2022.06.12    채권최고액 금{amount}원
                   제95호         설정계약      근저당권자 가상별 1980.01.02
2    가압류         2022.06.14    2022.06.13    청구금액 금30,000,000원
"""
    assert receipt in registry._redact(text)
    assert amount in registry._redact(text)
    first, second = registry.parse_registry_text(text)["eul"]
    assert (first["receipt_date"], first["max_claim"], first["holders"]) == (
        "2022-06-13", 120_000_000, ["가○○"])
    assert (second["receipt_date"], second["claim_amount"]) == ("2022-06-14", 30_000_000)


def test_registry_does_not_treat_holder_birth_date_as_missing_receipt_date():
    text = "【갑구】\n1    소유권이전    소유자 가상별 1980.01.02"
    record, = registry.parse_registry_text(text)["gap"]
    assert record["receipt_date"] is None
    assert record["holders"] == ["가○○"]


def test_registry_cancellation_takes_precedence_and_records_target_rank():
    text = "【을구】\n2    1번근저당권설정등기말소    2025.01.04    2025.01.02"
    entry, = registry.parse_registry_text(text)["eul"]
    assert (entry["rank"], entry["purpose"], entry["target_rank"]) == ("2", "근저당권말소", "1")


def _layout(*values):
    return "".join(f"{value:<{width}}" for value, width in zip(values, (8, 24, 24, 24, 35))).rstrip()


def test_registry_reads_only_cause_column_when_receipt_is_empty():
    header = _layout("순위번호", "등기목적", "접수", "등기원인", "권리자 및 기타사항")
    text = "\n".join((
        "【갑구】", header,
        _layout("1", "소유권이전", "", "2025.01.02", "소유자 가상별"),
        _layout("", "", "", "증여", "주소 매매로"),
        _layout("2", "소유권이전", "2025.01.04", "2025.01.02", "소유자 허구별"),
        _layout("", "", "", "", "권리자 주소 매매로"),
    ))
    first, second = registry.parse_registry_text(text)["gap"]
    assert (first["receipt_date"], first["cause"]) == ("불명", "증여")
    assert (second["receipt_date"], second["cause"]) == ("2025-01-04", None)


@pytest.mark.parametrize(("input_name", "expected"), [
    ("김은행", "김○○"), ("가상공사", "가○○○"), ("가상조합", "가○○○"), ("가상공단", "가○○○"),
    ("국민은행", "국민은행"), ("한국토지주택공사", "한국토지주택공사"), ("신용협동조합", "신용협동조합"),
    ("㈜가상공사", "㈜가상공사"), ("가상법인 (주)", "가상법인 (주)"),
])
def test_registry_masks_short_names_with_corporate_suffix(input_name, expected):
    assert registry._holder(input_name) == expected


def test_registry_continues_row_across_repeated_same_section_heading():
    header = _layout("순위번호", "등기목적", "접수", "등기원인", "권리자 및 기타사항")
    text = "\n".join((
        "【 갑 구 】", header,
        _layout("1", "소유권이전", "2025.01.04", "2025.01.02", "소유자 가상별"),
        _layout("", "", "", "", "표시 갑구 권리 사항"),
        "\f【 갑 구 】", header,
        _layout("", "", "", "증여", "공유자 허구별"),
        "【을구】", header, _layout("1", "근저당권설정", "", "", "채권자 가상은행"),
    ))
    result = registry.parse_registry_text(text)
    row, = result["gap"]
    assert (row["cause"], row["holders"]) == ("증여", ["가○○", "허○○"])
    assert len(result["eul"]) == 1


def test_registry_text_fixture_parses_land_sale_and_live_rights(monkeypatch):
    runner = Mock(side_effect=AssertionError("TXT 파일에서 pdftotext 실행"))
    monkeypatch.setattr(registry.subprocess, "run", runner)
    data = registry.parse_registry(SAMPLE)
    assert SAMPLE.read_text().startswith("※ 시연용 가짜 자료")
    assert data["status"] == "ok" and data["kind"] == "land"
    assert data["title"] == {"address": "서울 강남구 역삼동 678-8", "lot": "678-8", "land_category": "대", "area_m2": 332.9}
    assert [row["trade_price"] for row in data["gap"] if "trade_price" in row] == [8_500_000_000, 14_200_000_000]
    assert data["eul"][1]["target_rank"] == "1"
    assert data["gap"][3]["claim_amount"] == 500_000_000
    assert data["gap"][3]["holders"] == ["가○○"]
    assert data["summary"] == {
        "current_owner": ["홍○○"], "acquired_date": "2021-08-31", "acquired_cause": "매매",
        "last_trade_price": 14_200_000_000,
        "live_mortgages": [{"rank": "3", "max_claim": 9_600_000_000, "holders": ["주식회사가짜은행"]}],
        "live_mortgage_total": 9_600_000_000,
        "restrictions": [{"section": "gap", "rank": "4", "purpose": "가압류"}],
    }
    encoded = json.dumps(data, ensure_ascii=False)
    assert "홍길동" not in encoded and "991397" not in encoded
    runner.assert_not_called()


@pytest.mark.parametrize("explicit_total", ["", "\n                                     연면적 349.4㎡"])
def test_building_registry_extracts_lot_and_total_area(explicit_total):
    text = ("""【 표 제 부 】 ( 건물의 표시 )
표시번호    소재지번                          건물내역
1          서울 강남구 시험동 12-3           철근콘크리트구조
                                           지하층 61.4㎡
                                           1층 140㎡
                                           2층 148㎡""" + explicit_total)
    data = registry.parse_registry_text(text)
    assert data["kind"] == "building"
    assert data["title"] == {"address": "서울 강남구 시험동 12-3", "lot": "12-3", "total_area_m2": 349.4}


def test_registry_ignores_non_sale_amounts_and_cancelled_title_restrictions():
    header = _layout("순위번호", "등기목적", "접수", "등기원인", "권리자 및 기타사항")
    data = registry.parse_registry_text("\n".join((
        "【갑구】", header,
        _layout("1", "소유권이전", "2021.01.02", "2021.01.01", "소유자 가상별"),
        _layout("", "", "", "증여", "거래가액 금8,000,000원"),
        _layout("2", "소유권이전청구권가등기", "", "", ""),
        _layout("3", "2번가등기말소", "", "", ""),
        _layout("4", "신탁", "", "", ""),
        "【을구】", header, _layout("2", "가압류", "", "", ""),
    )))
    assert "trade_price" not in data["gap"][0] and data["summary"]["last_trade_price"] is None
    assert data["summary"]["restrictions"] == [
        {"section": "gap", "rank": "4", "purpose": "신탁"},
        {"section": "eul", "rank": "2", "purpose": "가압류"},
    ]


def test_registry_checks_c12_c13_and_c14_at_purchase_threshold():
    data = json.loads(HOTEL.read_text())
    data["acquisition"]["price"] = 9_600_000_000
    prop = load_property(data)
    prop.registry_summary = registry.parse_registry(SAMPLE)
    findings = {row["code"]: row for row in check(prop)}
    assert findings["C12"]["severity"] == "warn"
    assert findings["C12"]["computed"] == {"지번": "678-8"}
    assert findings["C13"]["severity"] == "error"
    assert findings["C13"]["computed"] == ["가압류(갑구 4순위)"]
    assert findings["C14"]["severity"] == "warn"
    assert findings["C14"]["computed"] == {"채권최고액 합계": 9_600_000_000}


@pytest.mark.parametrize(("area_scale", "mismatch"), [(0.99, False), (1.01, False), (1.0101, True), (0.9899, True)])
def test_registry_area_warning_uses_one_percent_of_property_area(area_scale, mismatch):
    prop = load_property(HOTEL)
    parcel = prop.site.parcels[0]
    parcel.lot = "678-8"
    prop.registry_summary = registry.parse_registry(SAMPLE)
    prop.registry_summary["title"]["area_m2"] = parcel.area_m2 * area_scale
    found = [row for row in check(prop) if row["code"] == "C12"]
    assert bool(found) is mismatch
    if found:
        assert set(found[0]["computed"]) == {"면적"}


def test_trust_restriction_is_warning_and_mortgage_below_price_is_not():
    prop = load_property(HOTEL)
    prop.registry_summary = registry.parse_registry(SAMPLE)
    prop.registry_summary["summary"]["restrictions"] = [{"section": "gap", "rank": "5", "purpose": "신탁"}]
    relevant = [row for row in check(prop) if row["code"] in ("C13", "C14")]
    assert [(row["code"], row["severity"]) for row in relevant] == [("C13", "warn")]


def test_registry_render_shows_verified_summary_ratios_and_missing_notice(tmp_path):
    assert main(["--input", str(HOTEL), "--registry", str(SAMPLE), "--out", str(tmp_path), "--no-pdf"]) == 0
    report = (tmp_path / "feasibility.html").read_text()
    assert "등기부 권리 요약" in report
    assert "홍○○ · 2021-08-31 · 매매" in report
    assert 'class="got" title="등기부(첨부 TXT)">142.0억 원' in report
    assert 'class="not-got">매입가 = 직전 거래가액의 1.41배' in report
    assert "1건 · 채권최고액 합계 96.0억 원" in report
    assert 'class="not-got">매입가 대비 48.0%' in report
    assert "가압류(갑구 4순위)" in report and "홍길동" not in report
    plain = render_html(load_property(HOTEL))
    assert '<span class="not-got">미확보(등기부 미첨부)</span>' in plain
    assert "첨부 시: 소유자·취득일·직전 거래가액·근저당 합계·권리 제한" in plain


def test_registry_renders_no_live_restrictions_as_verified():
    text = SAMPLE.read_text().replace(
        "【 을 구 】", "5          4번가압류등기말소             2025년 1월 3일              2025년 1월 2일\n【 을 구 】"
    )
    prop = load_property(HOTEL)
    prop.registry_summary = {**registry.parse_registry_text(text), "status": "ok"}
    assert not prop.registry_summary["summary"]["restrictions"]
    assert "C13" not in {row["code"] for row in check(prop)}
    assert '권리 제한</th><td><span class="got" title="등기부(첨부 PDF)">없음</span>' in render_html(prop)


def test_registry_detects_all_title_restriction_types_in_gap():
    purposes = [
        ("가압류", "가압류"), ("압류", "압류"), ("가처분", "가처분"),
        ("임의경매개시결정", "경매개시결정"), ("소유권이전청구권가등기", "가등기"),
    ]
    text = "【 갑 구 】\n" + "\n".join(_layout(str(rank), purpose) for rank, (purpose, _) in enumerate(purposes, 1))
    prop = load_property(HOTEL)
    prop.registry_summary = {**registry.parse_registry_text(text), "status": "ok"}
    assert prop.registry_summary["summary"]["restrictions"] == [
        {"section": "gap", "rank": str(rank), "purpose": expected}
        for rank, (_, expected) in enumerate(purposes, 1)
    ]
    finding, = [row for row in check(prop) if row["code"] == "C13"]
    assert finding["severity"] == "error"
    report = render_html(prop)
    for label in finding["computed"]:
        assert label in report
