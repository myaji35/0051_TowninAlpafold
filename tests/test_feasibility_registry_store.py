import json
import os

import pytest

from feasibility import registry, registry_store, web
from feasibility.ledgers import render_ledgers

ADDRESS = "서울특별시 강남구 역삼동 678-8"
PAYLOAD = {"address": "합성 도로명주소", "asset_type": "hotel", "scheme": "hold"}


def _pdf(kind="건물", address=ADDRESS, date="2024년 1월 2일 13시 04분 05초"):
    # The %PDF marker stands in for a PDF container; pdftotext output is synthetic.
    return (
        f"%PDF-1.7\n[{kind}] {address}\n"
        "【표제부】 건물의 표시\n연면적 100㎡\n"
        "【갑구】\n1    소유권이전    소유자 합성인 000000-0000000\n"
        "【을구】\f\n"
        f"열람일시 : {date}\n"
    ).encode()


@pytest.fixture
def store(tmp_path, monkeypatch):
    calls = []

    def extract(body, *, first_page=False):
        calls.append(first_page)
        text = body.decode().partition("\n")[2]
        return text.split("\f", 1)[0] if first_page else text

    monkeypatch.setattr(registry_store, "extract_pdf_text", extract)
    monkeypatch.setattr(registry, "extract_pdf_text", extract)
    return registry_store.RegistryStore(tmp_path, max_bytes=2048), tmp_path / "registry-store", calls


def test_registry_store_matches_normalized_heading_and_refreshes_index(store):
    index, directory, calls = store
    assert index.lookup(ADDRESS) is None
    directory.mkdir()
    path = directory / "fixture.pdf"
    path.write_bytes(_pdf(address="서울  강남구 역삼동  678 - 8"))
    assert index.lookup("서울강남구역삼동678-80") is None
    assert calls == [True]
    assert index.lookup(ADDRESS)["viewed_at"] == "2024-01-02 13:04:05"
    assert calls == [True, False]
    old_stamp = path.stat().st_mtime_ns
    path.write_bytes(_pdf(address="서울 강남구 역삼동 679-1"))
    os.utime(path, ns=(old_stamp, old_stamp + 1_000_000_000))
    assert index.lookup(ADDRESS) is None
    assert index.lookup("서울강남구역삼동679-1")
    path.unlink()
    assert index.lookup("서울강남구역삼동679-1") is None


def test_registry_store_indexes_collective_building_heading(store):
    index, directory, _ = store
    directory.mkdir()
    (directory / "unit.pdf").write_bytes(_pdf("집합건물"))
    assert index.lookup(ADDRESS)["kind"] == "building"


def test_registry_store_ignores_address_on_later_pages_and_path_escapes(store):
    index, directory, calls = store
    outside = directory.parent / "outside"
    outside.mkdir()
    fixture = outside / "outside.pdf"
    fixture.write_bytes(_pdf())
    directory.symlink_to(outside, target_is_directory=True)
    assert index.lookup(ADDRESS) is None
    directory.unlink()
    directory.mkdir()
    (directory / "linked.pdf").symlink_to(fixture)
    assert index.lookup(ADDRESS) is None
    assert index.lookup("../outside/outside.pdf") is None
    assert calls == []
    (directory / "wrong-page.pdf").write_bytes(b"%PDF-1.7\nfirst page\f\n" + _pdf())
    assert index.lookup(ADDRESS) is None
    assert calls == [True]


def test_registry_store_autofill_uses_recent_view_time_and_masks_evidence(store, monkeypatch, capsys):
    index, directory, calls = store
    directory.mkdir()
    (directory / "private-building.pdf").write_bytes(_pdf())
    land = directory / "private-land.pdf"
    land.write_bytes(_pdf("토지", date="2025.02.03. 09:08:07").replace(
        "건물의 표시\n연면적 100㎡".encode(), "토지의 표시\n대 123㎡".encode()))
    # The older document has the newer filesystem timestamp.
    newer_mtime = land.stat().st_mtime_ns + 1_000_000_000
    os.utime(directory / "private-building.pdf", ns=(newer_mtime, newer_mtime))
    monkeypatch.setattr(web, "autofill", lambda *_: {"site": {"address": PAYLOAD["address"], "parcel_address": ADDRESS}})

    result = web._autofill_property(PAYLOAD, index)
    evidence = result["registry"]
    assert evidence["kind"] == "land"
    assert evidence["source"] == "서버 보관 등기부 · 열람일 2025-02-03 09:08:07"
    assert evidence["summary"]["current_owner"] == ["합○○"]
    html = render_ledgers(result)
    assert "등기부 확보(서버 보관, 열람일 2025-02-03 09:08:07)" in html
    assert "오래된 등기부" in html
    log = capsys.readouterr()
    for output in (json.dumps(result, ensure_ascii=False), html, log.out, log.err):
        for secret in (str(directory), land.name, "private-building.pdf", "합성인", "000000-0000000"):
            assert secret not in output

    attached = registry.parse_registry_pdf(_pdf())
    calls.clear()
    assert web._autofill_property({**PAYLOAD, "registry": attached}, index)["registry"] == attached
    assert calls == []

    # A free-form source cannot survive the second pass through the sanitizer.
    assert registry.registry_evidence({**evidence, "source": evidence["source"] + " " + land.name}) == evidence
    monkeypatch.setattr(web, "autofill", lambda *_: {"site": {"address": ADDRESS}})
    assert "registry" not in web._autofill_property(PAYLOAD, index)


def test_stored_owner_is_labelled(store):
    index, directory, _ = store
    directory.mkdir()
    (directory / "building.pdf").write_bytes(_pdf())
    page = render_ledgers({"registry": index.lookup(ADDRESS)})
    assert "현재 소유자</td><td>합○○" in page


def test_land_pdf_available_even_with_newer_building(store, monkeypatch):
    index, directory, _ = store
    directory.mkdir()
    monkeypatch.setattr(web, "autofill", lambda *_: {"site": {"parcel_address": ADDRESS}})
    (directory / "building.pdf").write_bytes(_pdf(date="2025.02.03. 09:08:07"))
    assert "토지등기 PDF 미보유" in render_ledgers(web._autofill_property(PAYLOAD, index))
    (directory / "land.pdf").write_bytes(_pdf("토지").replace(
        "건물의 표시\n연면적 100㎡".encode(), "토지의 표시\n대 123㎡".encode()))
    result = web._autofill_property(PAYLOAD, index)
    assert result["land_registry"]["title"]["area_m2"] == 123
    assert "123㎡" in render_ledgers(result)
    from feasibility.model import load_property
    preset = json.loads((web.PRESETS_DIR / "yeoksam_hotel_mg_2026-11-24.json").read_text())
    assert load_property({**preset, "land_registry": result["land_registry"]}).land_registry["kind"] == "land"


def test_missing_evidence_explains_both_fields():
    html = render_ledgers({})
    assert "현재 소유자 미확인(등기부 자료 없음)" in html
    assert "토지 등기 미확인(토지등기 PDF 미보유)" in html


@pytest.mark.parametrize("kind", ["building", None])
def test_only_land_evidence_counts(kind):
    doc = {"status": "ok", "kind": kind, "title": {"lot": "678-8"}}
    html = render_ledgers({"registry": doc, "land_registry": doc})
    assert "미확인(갑구 소유자 정보 없음)" in html
    assert "토지 등기 미확인(토지등기 PDF 미보유)" in html
    assert "토지등기 PDF 확보" not in html


def test_land_only_document_is_shown_and_public_report_omits_masks(store):
    doc = registry.parse_registry_pdf(_pdf("토지").replace("건물의 표시".encode(), "토지의 표시".encode()))
    data = {"land_registry": doc}
    html = render_ledgers(data)
    assert "토지등기 PDF 확보" in html
    assert "합○○" in html
    assert "합○○" not in render_ledgers(data, report=True)


@pytest.mark.parametrize(("title", "kind"), [
    ("1동의 건물의 표시\n대지권의 목적인 토지의 표시", "building"),
    ("대지권의목적인토지의표시\n【표제부】 건물의표시", "building"),
    ("토지의 표시", "land"),
    ("건물의 표시", "building"),
])
def test_registry_title_kind_and_land_status(title, kind):
    text = f"【표제부】 {title}\n【갑구】\n1    소유권이전    소유자 가상인"
    doc = registry.registry_evidence({**registry.parse_registry_text(text), "status": "ok"})
    assert doc["kind"] == kind
    html = render_ledgers({"registry": doc})
    assert ("토지등기 PDF 확보" in html) == (kind == "land")
    assert ("미확인(토지등기 PDF 미보유)" in html) == (kind != "land")


@pytest.mark.parametrize(("name", "mask"), [
    ("홍가상", "홍○○"), ("힣", "○○○"), ("주식회사 가상법인", "○○○"),
])
def test_owner_mask_across_outputs(name, mask):
    from feasibility.render import _registry_report
    from feasibility.render_form import render_form
    from feasibility.review import _registry

    text = f"【표제부】 건물의 표시\n【갑구】\n1    소유권이전    소유자 {name}\n【을구】"
    doc = {**registry.parse_registry_text(text), "status": "ok"}
    data = {"registry": registry.registry_evidence(doc)}
    outputs = [
        render_ledgers(data), render_form(data, screen=True), render_form(data, summary=doc),
        _registry_report(doc, None), _registry(doc)[1]["cells"][1]["value"],
    ]
    for output in outputs:
        assert mask in output
        assert name not in output
        assert "미확인(갑구 소유자 정보 없음)" not in output
    assert mask not in render_ledgers(data, report=True)


@pytest.mark.parametrize("name", ["홍가상", "힣", "주식회사 가상법인", "홍○○가상"])
def test_owner_display_rejects_unmasked_values(name):
    assert registry.owner_display([name], True) == "○○○"


def test_building_heading_before_first_recognized_title():
    text = "1동의 건물의 표시\n【표제부】 대지권의 목적인 토지의 표시"
    assert registry.parse_registry_text(text)["kind"] == "building"
