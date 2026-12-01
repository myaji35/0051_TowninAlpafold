"""Offline coverage for the ledger-to-studio estimate flow."""

import json
import shutil
import subprocess

import pytest

from feasibility import estimates, fetch, studio, web


ADDRESS = "서울특별시 마포구 서교동 395-166"


@pytest.fixture
def lookup(monkeypatch):
    land = {"status": "error", "reason": "인증 실패"}
    monkeypatch.setattr(fetch, "resolve_address", lambda *_a, **_kw: {
        "status": "ok", "pnu": "1144012000103950166", "lawd_cd": "11440", "lot": "395-166",
    })
    monkeypatch.setattr(fetch, "land_characteristics", lambda *_a, **_kw: land)
    monkeypatch.setattr(fetch, "land_use", lambda *_a, **_kw: {"status": "ok", "zoning": ["일반상업지역"]})
    monkeypatch.setattr(fetch, "building_register", lambda *_a, **_kw: {
        "status": "ok", "source": "건축HUB",
        "title": {"land_area_m2": 200, "approval_date": "20001201"},
        "floors": [
            {"name": "1층", "level": "above", "area_m2": 110, "use": "근린생활시설"},
            {"name": "2층", "level": "above", "area_m2": 125, "use": "숙박시설"},
        ],
    })
    monkeypatch.setattr(fetch, "trade_prices", lambda *_a, **_kw: {"status": "error"})
    monkeypatch.setattr(estimates, "cached_trade_prices", lambda *_a: None)
    monkeypatch.setattr(studio, "cached_trade_prices", lambda *_a: None)
    return land


def _lookup(asset="office"):
    return web._autofill_property({"address": ADDRESS, "asset_type": asset, "scheme": "hold"})


def _studio_defaults(found):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is needed to execute the studio controls.")
    page = studio.STUDIO_PAGE
    helpers = page[page.index("function initialRevenue("):page.index("const presetGroups")]
    analyze_script = page[page.index("function renderAnalysis("):page.index('$("evaluation-request")')]
    schedule = page[page.index("function schedule("):page.index("function edit(")]
    form = page[page.index("function assumptionTable("):page.index("let formFrame")]
    script = r"""
const found = JSON.parse(require("fs").readFileSync(0, "utf8"));
const previous = blankProperty();
const property = applyLedgerDefaults({...previous, ...found}, previous, false, true);
let timer, revision = 0, result;
const autosave = false;
const posts = [];
const setTimeout = callback => callback;
const clearTimeout = () => {};
const showActivePanel = () => {};
const post = async (url, data) => {
  posts.push({url, data: structuredClone(data)});
  return {};
};
const requestForm = async () => "";
const reportError = (_id, error) => { throw error; };
const showForm = () => {}, updateDerivedControls = () => {};
let pendingForm;
const elements = {};
const $ = id => elements[id] ??= {replaceChildren() {}};
const status = (id, message) => { $(id).textContent = message; };
const node = (tag, content = "", className) => ({
  style: {}, children: [], append(...items) {this.children.push(...items);},
  get outerHTML() {
    return "<" + tag + ">" + (content ?? "") + this.children.map(item => item.outerHTML).join("") + "</" + tag + ">";
  }
});
const yieldLabels = {}, warningItem = () => {};
const amount = () => "", percent = amount;
const renderTrade = amount, renderDistrict = amount, renderPermitting = amount, renderLodging = amount, clearForm = amount;
(async () => {
  schedule();
  await timer();
  renderAnalysis(null);
  const evidence = $("evidence").textContent;
  assumptionFields.push({path:"acquisition.price", label:"매입가", format:String});
  const estimatedTable = assumptionTable();
  setAssumption(property, "acquisition.price", property.acquisition.price, "수기");
  renderAnalysis(null);
  process.stdout.write(JSON.stringify({
    property, evidence, editedEvidence:$("evidence").textContent,
    estimatedTable, manualTable:assumptionTable(), posts,
  }));
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    run = subprocess.run(
        [node, "-e", helpers + analyze_script + schedule + form + script], input=json.dumps(found),
        capture_output=True, text=True, check=False,
    )
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def test_failed_land_lookup_uses_title_area_and_reaches_analysis(lookup, monkeypatch):
    trades = {"status": "ok", "trades": [
        {"land_area_m2": 100, "amount": 100_000_000, "date": "2026-05-01"},
        {"land_area_m2": 100, "amount": 300_000_000, "date": "2026-06-01"},
    ]}
    monkeypatch.setattr(estimates, "cached_trade_prices", lambda code: trades if code == "11440" else None)
    found = _lookup()
    parcel, = found["site"]["parcels"]
    ledger = found["references"]["ledger_estimates"]
    assert parcel["area_m2"] == 200
    assert parcel["source"]["area_m2"]["source"] == "건축물대장 대지면적"
    assert ledger["values"]["acquisition.price"] == 400_000_000
    assert ledger["source"] == "추정"

    state = _studio_defaults(found)
    assert "토지특성 ✗ 미확보 (인증 실패)" in state["evidence"]
    assert "등기부 미첨부" in state["evidence"]
    assert "추정값 12개" in state["evidence"]
    assert "추정값 11개" in state["editedEvidence"]
    assert "<small>추정</small>" in state["estimatedTable"]
    assert "<small>수기</small>" in state["manualTable"]
    analysis_input, = state["posts"]
    assert analysis_input["url"] == "/api/analyze"
    data = state["property"]
    assert data["references"]["assumption_sources"]["acquisition.price"] == "수기"
    assert data["meta"]["scheme"] == "hold"
    result = studio.analyze(analysis_input["data"])
    assert "error" not in result
    assert result["costs"]["purchase"] == 400_000_000
    assert result["loans"] == [240_000_000]
    assert data["construction"]["cost_per_pyeong"] == 0
    assert data["operation"]["revenue"]["area_m2"] == pytest.approx(164.5)
    assert data["operation"]["revenue"]["monthly_rent_per_pyeong"] == 80_000
    assert data["financing"]["tranches"][0]["interest_rate"] == .045
    assert data["exit"] == {"method": "cap_rate", "cap_rate": .055, "cost_rate": .02}
    assert result["annual"]["revenue"] > 0


def test_official_price_fallback_and_hotel_rooms(lookup):
    lookup.update(status="ok", area_m2=220, official_price_per_m2=2_000_000)
    found = _lookup("hotel")
    ledger = found["references"]["ledger_estimates"]
    assert ledger["values"]["acquisition.price"] == 704_000_000
    assert ledger["purchase_basis"]["multiplier"] == 1.6
    assert ledger["operations"]["hotel"] == {"rooms": 4, "adr": 120_000, "occupancy": .7, "expense_rate": .38}
    data = _studio_defaults(found)["property"]
    result = studio.analyze(data)
    assert result["lodging_review"]["rooms"] == 4
    assert result["facts"]["land_area"]["value"] == 220
    assert any(w["code"] == "C11" and "자료 불일치" in w["message"] for w in result["warnings"])


def test_missing_price_basis_leaves_purchase_estimate_unset(lookup):
    ledger = _lookup()["references"]["ledger_estimates"]
    assert "acquisition.price" not in ledger["values"]


def test_area_difference_of_one_square_metre_uses_land_without_warning(lookup):
    lookup.update(status="ok", area_m2=201)
    found = _lookup()
    assert found["site"]["parcels"][0]["area_m2"] == 201
    assert "land_area_discrepancy" not in found["references"]
