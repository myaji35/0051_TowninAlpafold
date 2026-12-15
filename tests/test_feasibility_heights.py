import json
import re
from pathlib import Path

import pytest

from feasibility import fetch
from feasibility.ledgers import render_ledgers
from feasibility.render_form import _building_limits
from feasibility.studio import analyze

PRESETS = Path(__file__).parents[1] / "feasibility" / "presets"
FIELDS = [("height_base_m", "기준"), ("height_limit_m", "최고")]
NOTICE = {"kind": "공공", "status": "ok", "source": "가상고시 제1호", "notice_date": "2025-01-01",
          "url": "https://example.org/notice", "note": "결정도 A구역"}


@pytest.mark.parametrize("key,label", FIELDS)
@pytest.mark.parametrize("preset", ["yeoksam_hotel_mg_2026-11-24", "mz_sillim-white-tower_yeoksam"])
def test_height_without_evidence_in_result_and_ledger(key, label, preset):
    data = json.loads((PRESETS / (preset + ".json")).read_text())
    if preset.startswith("mz_"):
        data["site"]["pnu"] = "1162010200116550013"
    for screen in (True, False):
        assert label + " 미확인(고시문 미확보)" in _building_limits(data["site"], screen=screen)
    for report in (False, True):
        assert f"<td>{label} 높이</td><td>미확인</td><td>고시문 미확보</td>" in render_ledgers(data, report=report)
    assert analyze(data)["permitting"]["height_display"][key] == "미확인(고시문 미확보)"


@pytest.mark.parametrize("key,label", FIELDS)
def test_height_notice_visible_only_for_verified_field(key, label):
    site = {"address": "가상 필지", key: 42.5, "source": {key: NOTICE}}
    plain = re.sub("<[^>]+>", "", _building_limits(site, screen=True))
    assert label + "42.5m" in plain and NOTICE["source"] in plain
    assert plain.count("미확인") == 1
    ledger = render_ledgers({"site": site})
    assert f"<td>{label} 높이</td><td>42.5m</td>" in ledger and NOTICE["url"] in ledger
    assert ledger.count("고시문 미확보") == 1


@pytest.mark.parametrize("key,label", FIELDS)
@pytest.mark.parametrize("invalid", [{"status": "error"}, {"url": ""}, {"note": ""}, {"kind": "수기"}])
def test_height_incomplete_notice_never_confirms_value(key, label, invalid):
    site = {key: 42, "source": {key: {**NOTICE, **invalid}}}
    assert "42m" not in _building_limits(site)
    assert f"<td>{label} 높이</td><td>미확인</td><td>필지별 높이 결정도 대조 필요" in render_ledgers({"site": site})


def test_height_restriction_is_not_zoning(monkeypatch):
    name = "가로구역별 최고높이 제한지역"
    monkeypatch.setattr(fetch, "_lookup", lambda *args: args[4]("fake"))
    monkeypatch.setattr(fetch, "_vworld_rows", lambda *args: [
        {"prposAreaDstrcCodeNm": value} for value in ("일반상업지역", name)])
    use = fetch.land_use("1162010200116550013")
    assert use["zoning"] == ["일반상업지역"]
    assert use["districts"] == [name]
    ledger = render_ledgers({"references": {"land_use": use}})
    assert f"<td>용도지구·기타</td><td>{name}</td>" in ledger


@pytest.mark.parametrize("key,label", FIELDS)
def test_height_ledger_without_lookup(key, label):
    ledger = render_ledgers({"site": {"pnu": "1162010200116550013"}})
    assert f"<td>{label} 높이</td><td>미확인</td><td>고시문 미확보</td>" in ledger


def test_height_restriction_reclassifies_old_cache(monkeypatch):
    name = "가로구역별 최고높이 제한지역"
    cached = {"zoning": [name, "일반상업지역"], "districts": ["방화지구"]}
    monkeypatch.setattr(fetch, "_lookup", lambda *args: cached)
    use = fetch.land_use("1162010200116550013")
    assert use["zoning"] == ["일반상업지역"]
    assert use["districts"] == ["방화지구", name]


@pytest.mark.parametrize("key,label", FIELDS)
def test_height_reports_preserve_field_evidence(key, label):
    from feasibility import load_property
    from feasibility.render import render_html
    from feasibility.report_happybd import render_report

    data = json.loads((PRESETS / "yeoksam_hotel_mg_2026-11-24.json").read_text())
    data["site"][key] = 42.5
    data["site"]["source"][key] = NOTICE
    display = analyze(data)["permitting"]["height_display"]
    assert display[key].startswith("42.5m(가상고시 제1호")
    assert display[key] in re.sub("<[^>]+>", "", render_html(load_property(data)))
    report = render_report(data, number="TEST")
    assert NOTICE["note"] not in report
    assert "42.5m(가상고시 제1호 · 2025-01-01 · 필지별 근거 확인 · https://example.org/notice)" in report
    assert "미확인(고시문 미확보)" in report


@pytest.mark.parametrize("notice,expected", [
    (None, "미확인(고시문 미확보)"),
    ({**NOTICE, "url": ""}, "미확인(필지별 높이 결정도 대조 필요)"),
    (NOTICE, 90),
])
def test_review_height_files(tmp_path, monkeypatch, notice, expected):
    from feasibility import cli
    from feasibility.review import TITLES

    data = json.loads((PRESETS / "yeoksam_hotel_mg_2026-11-24.json").read_text())
    data.setdefault("references", {})
    if notice:
        data["site"]["source"]["height_limit_m"] = notice
    monkeypatch.setattr(cli, "autofill", lambda *args, **kwargs: data)
    cli.generate(address=data["site"]["address"], out=tmp_path, pdf=False)

    review = json.loads((tmp_path / "review.json").read_text())
    cells = review["sections"][TITLES[2]]["blocks"][0]["cells"]
    assert next(c["value"] for c in cells if c["label"] == "높이 (m)") == expected
    land = (tmp_path / "review.html").read_text().split(TITLES[2], 1)[1].split(TITLES[3], 1)[0]
    height = land.split("높이 (m)</th>", 1)[1].split("</td>", 1)[0]
    assert re.sub("<[^>]+>", "", height) == str(expected)
    site = json.loads((tmp_path / "feasibility.json").read_text())["property"]["site"]
    assert site["height_limit_m"] == (90 if notice == NOTICE else None)


@pytest.mark.parametrize("key,label", FIELDS)
def test_public_property_filters_heights_without_mutating_input(key, label):
    from feasibility.report_happybd import public_property

    data = {"site": {key: 42.5, "source": {}}}
    assert public_property(data)["site"][key] is None
    assert data["site"][key] == 42.5
    data["site"]["source"][key] = NOTICE
    assert public_property(data)["site"][key] == 42.5
