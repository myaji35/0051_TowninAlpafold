import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from feasibility.cli import main
from feasibility import registry

FIXTURES = Path(__file__).parent / "fixtures" / "feasibility"
PRESET = Path(__file__).parents[1] / "feasibility" / "presets" / "sample_office_lease.json"


def test_registry_parses_and_masks():
    text = (FIXTURES / "registry.txt").read_text()
    data = registry.parse_registry_text(text)
    assert data["gap"][0] == {"rank": "1", "purpose": "소유권이전", "receipt_date": "2025-01-04",
                              "cause": "매매", "holders": ["가○○"]}
    assert data["gap"][1]["holders"] == ["주식회사 가상법인"]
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
    assert "가○○" in html and "채권최고액 1.2억 원" in html
    assert 'src="data:image/gif;base64,' in html
    assert "가상별" not in html and "991399" not in html and str(pdf) not in html
    data = json.loads((tmp_path / "feasibility.json").read_text())
    assert data["registry"]["status"] == "ok"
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
