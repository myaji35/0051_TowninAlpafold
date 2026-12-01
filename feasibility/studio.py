"""HappyBD workbench and its calculation adapter."""

from math import isfinite

from .calc import calculate, trade_comparison
from .checks import check
from .district import district_data
from .model import load_property
from .render import _field_source, _is_got
from .rules.lodging import conversion_review, special_zone_flags


def _public(record, field):
    return _is_got(_field_source(record.source, field))


def _finite(value):
    if isinstance(value, float) and not isfinite(value):
        raise ValueError("계산 범위를 넘었습니다. 금액과 비율을 확인해 주세요.")
    if isinstance(value, dict):
        for item in value.values():
            _finite(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _finite(item)


def _lodging_review(prop):
    building, site = prop.building, prop.site
    revenue = prop.operation.revenue
    current_uses = []
    room_floors = []
    override_rooms = 0
    for floor in building.floors:
        current = floor.source.get("current_use")
        if isinstance(current, list):
            current = " · ".join(value for value in current if isinstance(value, str))
        current_uses.append(current.strip() if isinstance(current, str) and current.strip() else building.main_use)
        override = floor.revenue
        count = override.rooms if override and override.kind == "hotel" and override.rooms is not None else floor.rooms
        if count and (not override or override.kind == "hotel"):
            room_floors.append({"floor": floor.name, "rooms": count, "gross_area_per_room_m2": floor.area_m2 / count})
            if override:
                override_rooms += count
    floor_rooms = sum(row["rooms"] for row in room_floors)
    rooms = (revenue.rooms + override_rooms if revenue.kind == "hotel" and revenue.rooms is not None
             else floor_rooms or None)
    room_areas = [row["gross_area_per_room_m2"] for row in room_floors] if rooms == floor_rooms else []
    new_build = prop.meta.scheme == "develop"
    current_uses = list(dict.fromkeys(current_uses or [building.main_use]))
    land_use = prop.references.get("land_use")
    designations = land_use.get("designations") if isinstance(land_use, dict) else None
    return {
        "title": "숙박업 인허가 검토" if prop.meta.asset_type == "hotel" else "숙박 전환 시 인허가 검토",
        "rooms": rooms, "room_floors": room_floors, "current_uses": current_uses,
        "room_counts_differ": bool(room_floors) and rooms != floor_rooms,
        "new_build": new_build,
        "rows": conversion_review(site.zoning, site.parcel_address or site.address, current_uses, rooms,
                                  room_areas, new_build=new_build),
        "designations": special_zone_flags(designations) if isinstance(designations, list) else [],
        "site_checks": ["학교 교육환경보호구역", "주차 설치 기준", "소방 및 피난 기준"],
    }


def analyze(data: dict) -> dict:
    """Validate and project the existing engine's results for the studio."""
    try:
        if not isinstance(data, dict):
            raise ValueError("물건 입력은 JSON 객체여야 합니다.")
        prop = load_property(data)
        result = calculate(prop)
        site = prop.site
        building = prop.building
        areas = result["areas"]
        trade = trade_comparison(
            prop.references.get("trade_prices"), prop.meta.asset_type,
            site.parcel_address or site.address, purchase_price=prop.acquisition.price,
            land_pyeong=areas["land_pyeong"], exit_unit_price=result["exit"]["land_price_per_pyeong"],
        )
        warnings = check(prop, result)
        for label, computed in (
            ("사업비 계", result["costs"]["total"]),
            ("월수익", result["monthly"]["net"]),
            ("월 수익(금융이자제외)", result["monthly"]["before_interest"]),
        ):
            declared = prop.declared.metrics.get(label)
            if declared is not None and abs(declared - computed) > 1:
                warnings.append({"code": "MZ", "severity": "warn",
                                 "message": f"자료표의 {label} 표기값과 계산값이 다릅니다.",
                                 "declared": declared, "computed": computed})
        output = {
            "trade_comparison": {
                **trade,
                "purchase_unit_price": prop.acquisition.price / areas["land_pyeong"],
                "exit_unit_price": result["exit"]["land_price_per_pyeong"],
            },
            "district": district_data.summarize(site.latitude, site.longitude, pnu=site.pnu, lawd_cd=site.lawd_cd,
                                                address=site.parcel_address or site.address),
            "lodging_review": _lodging_review(prop),
            "permitting": {
                "zoning": site.zoning,
                "coverage_limit_pct": site.coverage_limit_pct,
                "far_base_pct": site.far_base_pct,
                "far_limit_pct": site.far_limit_pct,
                "height_limit_m": site.height_limit_m,
                "coverage_pct": areas["coverage_pct"],
                "far_pct": areas["far_pct"],
                "coverage_estimated": areas["coverage_estimated"],
            },
            "costs": result["costs"],
            "annual": result["annual"],
            "yields": result["yields"],
            "exit": result["exit"],
            "equity": result["financing"]["equity"],
            "loans": [loan["amount"] for loan in result["financing"]["tranches"]],
            "warnings": warnings,
            "location": {"latitude": site.latitude, "longitude": site.longitude},
            "facts": {
                "land_area": {"value": result["areas"]["land_m2"],
                              "public": all(_public(parcel, "area_m2") for parcel in site.parcels)},
                "building_area": {
                    "value": building.total_area_m2 if building.total_area_m2 is not None else result["areas"]["total_m2"],
                    "public": (_public(building, "total_area_m2") if building.total_area_m2 is not None else
                               bool(building.floors) and all(_public(floor, "area_m2") for floor in building.floors)),
                },
                "zoning": {"value": site.zoning, "public": _public(site, "zoning")},
            },
        }
        _finite(output)
        return output
    except ValueError as error:
        message = str(error)
        if "필수 항목이 빠졌습니다." in message:
            message = message.split("필수 항목이 빠졌습니다.", 1)[0] + "필수 항목이 빠졌습니다."
        return {"error": message}
    except (OverflowError, ZeroDivisionError, RecursionError):
        return {"error": "입력 또는 계산 범위를 넘었습니다. 금액과 비율을 확인해 주세요."}
    except (TypeError, KeyError, AttributeError):
        return {"error": "물건의 출처 또는 검산 자료 형식이 올바르지 않습니다."}


STUDIO_PAGE = r"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="studio-base" content="<!--BASE-->">
<title>HappyBD · 부동산 물건 타당성 분석</title>
<link rel="stylesheet" href="https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.css">
<script defer src="https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.js"></script>
<style>
:root{--ink:#172d3a;--muted:#586e7a;--accent:#176474;--line:#d7e4e8;--surface:#fff;--canvas:#edf4f6;--soft:#e6f2f3;--radius:.65rem}
*{box-sizing:border-box}
[hidden]{display:none!important}
body{margin:0;color:var(--ink);background:var(--canvas);font: .9rem/1.5 system-ui,sans-serif}
header{display:flex;align-items:center;flex-wrap:wrap;gap:.55rem 1rem;padding:.85rem 1.3rem;background:#123746;color:white}
h1,h2,h3,p{margin:0}
h1{font-size:1.45rem;letter-spacing:-.045em}
h2{font-size:1.15rem}
h3{font-size:.95rem}
#evaluation-request{margin-inline-start:auto}
dialog{max-width:min(28rem,calc(100% - 2rem));border:1px solid var(--line);border-radius:var(--radius);color:var(--ink);padding:1.25rem}
dialog::backdrop{background:rgb(0 0 0 / .45)}
dialog form{text-align:right}
.chips{display:flex;flex-wrap:wrap;gap:.45rem}
.chips label{position:relative;display:block;cursor:pointer}
.chips input{position:absolute;opacity:0;width:1em;height:1em}
.chips span{display:block;padding:.55rem .75rem;border:1px solid var(--line);border-radius:var(--radius)}
.chips input:checked + span,[role=tab][aria-selected=true]{background:var(--soft);border-color:var(--accent)}
.chips input:focus-visible + span{outline:2px solid var(--accent);outline-offset:2px}
.analysis > [role=tablist]{display:flex;flex-shrink:0;position:sticky;top:0;z-index:5;background:var(--canvas);gap:.35rem;overflow-x:auto;padding:.2rem .2rem .65rem;border-bottom:1px solid var(--line)}
[role=tab]{flex:none}
.district-meter{display:block;width:100%;accent-color:var(--accent)}
.district-meter::-webkit-meter-optimum-value{background:var(--accent)}
.analysis .review-table{overflow-wrap:anywhere}
.review-table caption{text-align:left;font-weight:650;padding-block:.25rem}
.review-table th,.review-table td{vertical-align:top}
#lodging-review td{text-align:left}
#lodging-inputs{margin:0}
#lodging-inputs dt{font-weight:650}
#lodging-inputs dd{margin:0 0 .3rem}
main{display:grid;grid-template-columns:250px minmax(0,1fr) 310px;gap:1px;background:var(--line);min-height:0}
.panel{background:var(--surface);min-width:0;padding:1.15rem;display:flex;flex-direction:column;gap:1rem}
.analysis{background:var(--canvas)}
@media(min-width:1024px){.analysis{padding-top:0}.analysis > [role=tablist]{padding-top:1.15rem}}
@media(min-width:1024px){body{display:grid;grid-template-rows:auto minmax(0,1fr);height:100dvh}.panel{overflow:auto;overscroll-behavior:contain}}
@media(min-width:1280px){main{grid-template-columns:300px minmax(0,1fr) 360px}}
@media(max-width:1023px){main{grid-template-columns:minmax(0,1fr)}}
.flow,.fields{display:grid;gap:.65rem}
.heading,.actions{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:.55rem}
label{display:grid;gap:.22rem;font-weight:600}
input,select,button{font:inherit;color:inherit}
input:not([type=range]),select,button{border:1px solid var(--line);border-radius:.4rem;padding:.45rem .55rem;background:var(--surface);min-width:0}
input,select{width:100%}
input[type=range]{margin:.15rem 0;accent-color:var(--accent)}
button{cursor:pointer;font-weight:650;color:var(--accent)}
button.primary{background:var(--accent);color:white;border-color:var(--accent)}
button:hover:not(:disabled){filter:brightness(.94)}
button:disabled{opacity:.55;cursor:wait}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
a{color:var(--accent)}
fieldset{min-width:0;margin:0;border:1px solid var(--line);border-radius:var(--radius);padding:.75rem}
legend{padding:0 .25rem;font-weight:750}
.number{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:.65rem}
.loan+.loan{border-top:1px solid var(--line);padding-top:.6rem}
.muted,.assumed{color:var(--muted);font-weight:400}
.public{font-weight:750;color:var(--ink)}
.status{min-height:1.35em;overflow-wrap:anywhere}
.status[data-error=true]{color:#a02a27}
.cards,.tables{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,12rem),1fr));gap:.65rem}
.card,.block{background:var(--surface);border:1px solid var(--line);border-radius:var(--radius);padding:.8rem}
.card{display:grid;gap:.25rem}
.card:first-child{border-top:3px solid var(--accent)}
.card .value{font-size:1.26rem;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
#map,#map-note{height:14rem;border-radius:.45rem;background:var(--soft)}
#map-note{display:grid;place-items:center;text-align:center}
.comparison-scroll{overflow-x:auto}
.comparison-scroll td{white-space:nowrap}
table{width:100%;border-collapse:collapse;margin-top:.35rem;font-variant-numeric:tabular-nums}
th,td{padding:.42rem .12rem;border-bottom:1px solid var(--line)}
th{text-align:left;font-weight:550}
td{text-align:right}
ul{padding:0;margin:0;list-style:none}
#saved li{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:.4rem;margin:.4rem 0}
#saved li button:first-child{text-align:left;overflow-wrap:anywhere}
#saved button[aria-current=true]{background:var(--soft);border-color:var(--accent)}
#saved small{display:block}
.warning{border-left:3px solid #975900;padding:.5rem .65rem;background:#fff7e3;overflow-wrap:anywhere}
.warning.error{border-color:#a02a27;background:#fff0ef}
.warning strong{color:#784700}
.warning.error strong{color:#a02a27}
</style>
</head>
<body>
<header><h1>HappyBD</h1><p>부동산 물건 타당성 분석</p>
  <button id="evaluation-request" class="primary" aria-haspopup="dialog">물건평가 의뢰 · 1건 30만원</button>
</header>
<dialog id="evaluation-dialog" aria-labelledby="evaluation-title" aria-describedby="evaluation-note">
  <div class="flow">
    <h2 id="evaluation-title">물건평가 의뢰</h2>
    <p id="evaluation-note">정식 평가는 담당자가 자료를 확인해 작성합니다. 의뢰 접수 기능은 준비 중입니다.</p>
    <form method="dialog"><button autofocus>닫기</button></form>
  </div>
</dialog>
<main>
<section class="panel" aria-labelledby="registration-heading">
  <div class="heading"><h2 id="registration-heading">물건등록</h2><button id="new">새 물건</button></div>
  <div class="flow">
    <label>주소<input id="address" autocomplete="street-address" placeholder="도로명 또는 지번 주소"></label>
    <fieldset><legend>자산유형</legend>
      <div id="assets" class="chips">
        <label><input type="radio" name="asset" value="hotel"><span>호텔·숙박</span></label>
        <label><input type="radio" name="asset" value="office" checked><span>오피스</span></label>
        <label><input type="radio" name="asset" value="retail"><span>상가·근생</span></label>
        <label><input type="radio" name="asset" value="residential"><span>주거</span></label>
        <label><input type="radio" name="asset" value="other"><span>기타</span></label>
      </div>
    </fieldset>
    <label>사업방식<select id="scheme"><option value="develop">신축 개발</option><option value="remodel">리모델링</option><option value="hold">보유·운영</option></select></label>
    <button id="autofill" class="primary">공공데이터 불러오기</button>
    <button id="save">물건 저장</button>
    <p id="register-status" class="status muted" role="status"></p>
  </div>
  <label class="muted">예시 물건 불러오기<select id="preset"><option value="">예시 선택</option><!--PRESETS--></select></label>
  <div><h3>등록한 물건</h3><ul id="saved"></ul><p id="saved-empty" class="muted">등록한 물건이 없습니다.</p></div>
</section>
<section class="panel analysis" aria-labelledby="analysis-heading">
  <div class="heading"><h2 id="analysis-heading">물건분석</h2><button id="pdf">자료표 PDF 만들기</button></div>
  <div role="tablist" aria-label="물건분석">
    <button role="tab" id="business-tab" aria-controls="business-panel" aria-selected="true">사업성</button>
    <button role="tab" id="trades-tab" aria-controls="trades-panel" aria-selected="false" tabindex="-1">주변 실거래 시세</button>
    <button role="tab" id="district-tab" aria-controls="district-panel" aria-selected="false" tabindex="-1">상권분석</button>
    <button role="tab" id="permitting-tab" aria-controls="permitting-panel" aria-selected="false" tabindex="-1">용도변경·인허가</button>
  </div>
  <p id="analysis-status" class="status muted" role="status"></p>
  <a id="pdf-link" target="_blank" rel="noopener" hidden>자료표 PDF 열기</a>
  <p id="pdf-status" class="status muted" role="status" hidden></p>
  <section id="business-panel" class="flow" role="tabpanel" aria-labelledby="business-tab" tabindex="0">
    <section id="analysis-empty" class="block flow">
      <h3>주소를 넣으면 바로 분석합니다</h3>
      <div><button id="example">예시 물건 불러오기</button></div>
    </section>
    <div id="business-results" class="flow" hidden>
      <p id="business-state" class="muted"></p>
      <div class="cards" id="cards"></div>
      <section class="block flow"><h3>물건 위치</h3>
        <div id="map" aria-label="물건 위치 지도" hidden></div><p id="map-note" class="muted">위치 미확보</p>
        <table aria-label="토지 및 건물 정보"><tbody id="facts"></tbody></table>
        <p class="muted"><strong class="public">공공데이터</strong> · 가정·수기값 및 이를 포함한 계산값</p>
      </section>
      <div class="tables">
        <section class="block"><h3>사업비 구성</h3><table aria-label="사업비 구성"><tbody id="costs"></tbody></table></section>
        <section class="block"><h3>연 수익 구조</h3><table aria-label="연 수익 구조"><tbody id="annual"></tbody></table></section>
      </div>
      <section id="comparison" class="block flow" hidden>
        <h3>안 비교</h3>
        <p id="comparison-status" class="muted" role="status"></p>
        <div class="comparison-scroll" tabindex="0" role="region" aria-label="안 비교 표">
          <table aria-label="안 비교"><thead><tr>
            <th scope="col">안 이름</th><th scope="col">총사업비</th><th scope="col">자기자본</th>
            <th scope="col">연 순수익</th><th scope="col">사업비 수익률 (이자 전)</th>
            <th scope="col">사업비 수익률 (이자 후)</th><th scope="col">자기자본 수익률 (이자 후)</th>
            <th scope="col">매각차익 (비용·세금 전)</th>
          </tr></thead><tbody id="comparison-rows"></tbody></table>
        </div>
      </section>
      <section class="block flow"><h3>검산 경고</h3><ul class="flow" id="warnings"></ul></section>
    </div>
  </section>
  <section id="trades-panel" class="block flow" role="tabpanel" aria-labelledby="trades-tab" tabindex="0" hidden>
    <p id="trades-state">주소로 공공데이터를 불러오면 주변 실거래를 비교합니다</p>
    <table id="trades-table" aria-label="토지 평당 실거래가 비교" hidden><tbody id="trades"></tbody></table>
  </section>
  <section id="district-panel" class="block flow" role="tabpanel" aria-labelledby="district-tab" tabindex="0" hidden>
    <p id="district-state">물건 좌표를 먼저 확보해 주세요.</p>
    <section id="district-results" class="flow" aria-label="반경별 업종과 경쟁 시설"></section>
  </section>
  <section id="permitting-panel" class="block flow" role="tabpanel" aria-labelledby="permitting-tab" tabindex="0" hidden>
    <p id="permitting-state" class="muted"></p>
    <table aria-label="인허가 한도와 계산값"><tbody id="permitting"></tbody></table>
    <ul id="permitting-warnings" class="flow"></ul>
    <section id="lodging-review" class="flow" aria-labelledby="lodging-heading" hidden>
      <h3 id="lodging-heading"></h3>
      <p>입력값과 용도지역 기준의 예비 판정입니다. 관할 부서에서 조례와 시설 요건을 확인해 주세요.</p>
      <dl id="lodging-inputs"></dl>
      <table class="review-table">
        <caption>숙박업 종류별 판정 및 절차</caption>
        <thead><tr><th scope="col">숙박업 종류</th><th scope="col">예비 판정 및 근거 법령</th><th scope="col">필요 절차</th></tr></thead>
        <tbody id="lodging-rows"></tbody>
      </table>
      <h3>현장 확인 필요</h3>
      <ul id="lodging-checks"></ul>
    </section>
  </section>
</section>
<section class="panel" aria-labelledby="variables-heading">
  <div class="heading"><h2 id="variables-heading">변수값 설정</h2><button id="reset">처음 값으로</button></div>
  <div class="flow" id="variables"></div>
</section>
</main>
<script>
const $ = id => document.getElementById(id);
const assetControls = [...document.querySelectorAll('input[name="asset"]')];
const tabs = [...document.querySelectorAll('[role="tab"]')];
const base = document.querySelector('meta[name=studio-base]').content;
const storageKey = "happybd:properties:" + base;
const squareMetresPerPyeong = 3.3058;
const formatter = new Intl.NumberFormat("ko-KR", {maximumFractionDigits: 2});
const num = value => formatter.format(value);
const amount = value => value == null ? "미산출" : Math.abs(value) >= 1e8
  ? num(value / 1e8) + "억원" : num(value / 1e4) + "만원";
const percent = value => value == null ? "미산출" : num(value) + "%";
const copy = value => JSON.parse(JSON.stringify(value));

function node(tag, content, className) {
  const element = document.createElement(tag);
  if (content != null) element.textContent = content;
  if (className) element.className = className;
  return element;
}
function button(label, action) {
  const element = node("button", label);
  element.addEventListener("click", action);
  return element;
}
function status(id, message, error = false) {
  $(id).textContent = message;
  $(id).dataset.error = error;
  $(id).hidden = !message;
}
async function request(path, options) {
  const response = await fetch(base + path, options);
  const result = await response.json();
  if (!response.ok || result.error) throw new Error(result.error || "요청을 처리하지 못했습니다.");
  return result;
}
function post(path, data) {
  return request(path, {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(data)});
}
function reportError(id, error) {
  status(id, error instanceof TypeError || error instanceof SyntaxError
    ? "서버에 연결하지 못했습니다. 잠시 후 다시 시도해 주세요." : error.message, true);
}

function initialRevenue(asset) {
  return asset === "hotel" ? {kind:"hotel", adr:0, occupancy:0}
    : {kind:"lease", monthly_rent_per_pyeong:0, vacancy:0};
}
function blankProperty() {
  return {
    meta:{project_name:"", asset_type:"office", scheme:"hold"},
    site:{address:"", parcels:[]}, building:{floors:[]}, acquisition:{price:0},
    construction:{}, financing:{tranches:[]}, operation:{revenue:initialRevenue("office")}
  };
}

let property, baseline, preset = "", selected = null, result = null;
let timer, revision = 0, loadVersion = 0, comparisonVersion = 0, pdfVersion = 0;
let records = [];
try { records = JSON.parse(localStorage.getItem(storageKey) || "[]"); }
catch { status("register-status", "저장된 물건 목록을 읽지 못했습니다.", true); }
if (!Array.isArray(records)) records = [];

function persist(next) {
  try {
    localStorage.setItem(storageKey, JSON.stringify(next));
    records = next;
    return true;
  } catch {
    status("register-status", "브라우저에 물건을 저장하지 못했습니다.", true);
    return false;
  }
}
function projectName(data, address = data.site.address) {
  return data.meta.project_name?.trim() || address;
}
function showSaved() {
  $("saved").replaceChildren();
  $("saved-empty").hidden = records.length > 0;
  records.forEach(record => {
    const row = node("li");
    const name = projectName(record.property, record.address);
    const open = button(name, () => {
      selected = record.id;
      install(record.property, record.preset, record.baseline);
      showSaved();
    });
    open.setAttribute("aria-current", String(selected === record.id));
    if (name !== record.address) open.append(node("small", record.address, "muted"));
    const remove = button("삭제", () => {
      if (!persist(records.filter(item => item.id !== record.id))) return;
      if (selected === record.id) selected = null;
      showSaved();
      status("register-status", "저장 목록에서 삭제했습니다.");
    });
    remove.setAttribute("aria-label", name + " 삭제");
    row.append(open, remove);
    $("saved").append(row);
  });
}
function invalidatePdf() {
  pdfVersion++;
  $("pdf-link").hidden = true;
  $("pdf").disabled = false;
  status("pdf-status", "");
}
function install(data, choice = "", original = null) {
  loadVersion++;
  property = copy(data);
  property.construction ??= {};
  property.financing ??= {};
  property.financing.tranches ??= [];
  baseline = copy(original || {property, preset:choice});
  preset = choice;
  result = null;
  property.meta.project_name = projectName(property);
  $("address").value = property.site.address;
  assetControls.forEach(control => control.checked = control.value === property.meta.asset_type);
  $("scheme").value = property.meta.scheme;
  $("preset").value = choice;
  invalidatePdf();
  status("register-status", "");
  renderAnalysis(null);
  renderVariables();
  renderComparison();
  schedule();
}
async function renderComparison() {
  const version = ++comparisonVersion;
  const group = $("preset").selectedOptions[0]?.parentElement;
  const names = group?.tagName === "OPTGROUP" ? Array.from(group.children, option => option.value) : [];
  $("comparison").hidden = names.length < 2;
  $("comparison-rows").replaceChildren();
  if (names.length < 2) return;
  status("comparison-status", "계산 중…");
  try {
    const rows = await post("/api/compare", {presets:names});
    if (version !== comparisonVersion) return;
    $("comparison-rows").replaceChildren(...rows.map(item => {
      const row = node("tr");
      const heading = node("th", item.scenario);
      heading.scope = "row";
      const values = [
        amount(item.total), amount(item.equity), amount(item.annual_net),
        percent(item.yields.before_interest_on_cost_pct),
        percent(item.yields.after_interest_on_cost_pct),
        percent(item.yields.after_interest_on_equity_pct), amount(item.exit_profit)
      ];
      row.append(heading, ...values.map(value => node("td", value)));
      return row;
    }));
    status("comparison-status", "예시 안의 원본 입력값 기준");
  } catch (error) {
    if (version === comparisonVersion) reportError("comparison-status", error);
  }
}
function schedule() {
  clearTimeout(timer);
  const version = ++revision;
  showActivePanel();
  if (!property.site.parcels.length) {
    renderAnalysis(null);
    status("analysis-status", property.site.address
      ? "분석하려면 공공데이터를 불러오거나 토지 면적을 입력해 주세요." : "");
    return;
  }
  status("analysis-status", "계산 중…");
  timer = setTimeout(async () => {
    try {
      const analysis = await post("/api/analyze", property);
      if (version !== revision) return;
      result = analysis;
      renderAnalysis(result);
      status("analysis-status", "");
      updateDerivedControls();
    } catch (error) {
      if (version !== revision) return;
      result = null;
      renderAnalysis(null);
      reportError("analysis-status", error);
    }
  }, 300);
}
function edit(update) {
  loadVersion++;
  update();
  schedule();
}

function numeric(parent, label, value, update, options = {}) {
  const {scale = 1, step = "any", sliderStep = step, digits, min = 0, max, extent = 100, derived, disabled = false} = options;
  const group = node("div", null, "fields");
  const caption = node("label", label);
  const field = node("input");
  field.type = "number";
  field.disabled = disabled;
  field.min = min;
  field.step = step;
  if (max != null) field.max = max;
  const slider = node("input");
  slider.type = "range";
  slider.disabled = disabled;
  slider.setAttribute("aria-label", label + " 조절");
  slider.min = Math.ceil(min / sliderStep) * sliderStep;
  slider.step = sliderStep;
  const setRange = displayed => {
    slider.max = max ?? Math.max(extent, Math.ceil(displayed * 1.5));
    slider.value = displayed;
  };
  const displayValue = digits == null ? value => Number(value.toPrecision(14))
    : new Intl.NumberFormat("en", {useGrouping:false, maximumFractionDigits:digits}).format;
  const setValue = stored => {
    field.value = stored == null ? "" : displayValue(stored / scale);
    setRange(stored == null ? min : stored / scale);
  };
  setValue(value);
  caption.append(field);
  const pair = node("div", null, "number");
  pair.append(caption, slider);
  group.append(pair);
  parent.append(group);
  field.addEventListener("input", () => {
    if (!field.value || !field.validity.valid) return;
    setRange(field.valueAsNumber);
    edit(() => update(field.valueAsNumber * scale));
  });
  field.addEventListener("change", () => {
    if (!field.value || !field.validity.valid) field.reportValidity();
    else field.value = displayValue(field.valueAsNumber);
  });
  field.required = true;
  slider.addEventListener("input", () => {
    field.value = slider.value;
    edit(() => update(slider.valueAsNumber * scale));
  });
  if (derived) derivedControls.push(() => {
    const stored = derived();
    if (stored != null && document.activeElement !== field && document.activeElement !== slider) setValue(stored);
  });
  return setValue;
}
const moneyInput = {scale:1e4, extent:100, sliderStep:1};
const rateInput = {scale:.01, max:100, sliderStep:.01, digits:2};
const areaInput = {extent:1000, sliderStep:.1, digits:2};
const derivedControls = [];
function updateDerivedControls() {
  derivedControls.forEach(update => update());
}
function select(parent, label, choices, value, change) {
  const caption = node("label", label);
  const control = node("select");
  for (const [key, text] of choices) {
    const option = node("option", text);
    option.value = key;
    control.append(option);
  }
  control.value = value;
  control.addEventListener("change", () => {
    edit(() => change(control.value));
    renderVariables();
  });
  caption.append(control);
  parent.append(caption);
}
function fieldset(label) {
  const group = node("fieldset", null, "fields");
  group.append(node("legend", label));
  $("variables").append(group);
  return group;
}
function lotFromAddress(address) {
  return address.match(/(?:동|읍|면|리|가)\s+((?:산\s*)?\d+(?:\s*-\s*\d+)?)(?:\s*번지)?(?=\s|,|$)/u)?.[1]?.replace(/\s/g, "") || "미입력";
}
function floorArea() {
  return property.building.floors.reduce((total, floor) => total + floor.area_m2, 0);
}
function revenueRows() {
  return property.building.floors.filter(floor => !floor.revenue);
}
function renderVariables() {
  derivedControls.length = 0;
  $("variables").replaceChildren();
  const land = fieldset("대지");
  const parcels = property.site.parcels;
  const manualArea = !parcels.length || (parcels.length === 1 && parcels[0].source === "수기");
  const landArea = parcels.length ? parcels.reduce((total, parcel) => total + parcel.area_m2, 0) : null;
  numeric(land, "토지 면적(㎡)", landArea, value => {
    property.site.parcels = [{lot:lotFromAddress(property.site.address), area_m2:value, source:"수기"}];
  }, {...areaInput, min:.01, disabled:!manualArea});

  const {acquisition, construction, financing, operation} = property;
  const purchase = fieldset("매입");
  numeric(purchase, "매입가 (만원)", acquisition.price, value => acquisition.price = value, {...moneyInput, extent:100000});
  numeric(purchase, "취득세율 (%)", acquisition.tax_rate ?? .046, value => acquisition.tax_rate = value, rateInput);

  const works = fieldset("공사");
  numeric(works, "평당 공사비 (만원)", construction.cost_per_pyeong ?? 0, value => {
    construction.cost_per_pyeong = value;
    if (property.meta.scheme === "remodel" && construction.area_pyeong == null && construction.area_m2 == null) {
      construction.area_m2 = floorArea();
      setConstructionArea(construction.area_m2);
    }
  }, {...moneyInput, extent:1500});
  const setConstructionArea = numeric(works, "공사 면적 (㎡)", construction.area_m2 ?? (construction.area_pyeong != null
    ? construction.area_pyeong * squareMetresPerPyeong : property.meta.scheme === "develop" ? floorArea() : 0), value => {
    delete construction.area_pyeong;
    construction.area_m2 = value;
  }, areaInput);

  const funds = fieldset("자금조달");
  financing.tranches.forEach((loan, index) => {
    const row = node("div", null, "loan fields");
    const heading = node("div", null, "heading");
    const remove = button("삭제", () => {
      edit(() => financing.tranches.splice(index, 1));
      renderVariables();
    });
    remove.setAttribute("aria-label", loan.name + " 삭제");
    heading.append(node("h3", loan.name), remove);
    row.append(heading);
    numeric(row, "대출 금액 (만원)", loan.amount ?? result?.loans[index], value => {
      delete loan.ratio;
      loan.amount = value;
    }, {...moneyInput, extent:100000, derived:() => loan.ratio == null ? null : result?.loans[index]});
    numeric(row, "금리 (%)", loan.interest_rate, value => loan.interest_rate = value, rateInput);
    funds.append(row);
  });
  funds.append(button("대출 추가", () => {
    edit(() => financing.tranches.push({name:"대출 " + (financing.tranches.length + 1), amount:0, interest_rate:0}));
    renderVariables();
  }));

  const operations = fieldset("운영");
  const revenue = operation.revenue;
  if (property.meta.asset_type === "hotel") {
    const rooms = revenue.rooms ?? revenueRows().reduce((sum, floor) => sum + (floor.rooms || 0), 0);
    numeric(operations, "객실수 (실)", rooms, value => revenue.rooms = value, {step:1});
    numeric(operations, "객단가 (만원)", revenue.adr ?? 0, value => revenue.adr = value, moneyInput);
    numeric(operations, "가동률 (%)", revenue.occupancy ?? 0, value => revenue.occupancy = value, rateInput);
    numeric(operations, "운영비율 (%)", operation.expense_rate ?? (operation.monthly_expense == null ? 0 : null), value => {
      delete operation.monthly_expense;
      operation.expense_rate = value;
    }, {...rateInput, derived:() => operation.expense_rate == null && result?.annual.revenue
      ? result.annual.expense / result.annual.revenue : null});
  } else if (revenue.kind === "sale" || (revenue.kind == null && revenue.price_per_pyeong != null)) {
    operations.append(node("p", "이 프리셋은 분양 수입 가정을 사용합니다.", "muted"));
  } else {
    const area = revenue.area_m2 ?? revenueRows().filter(floor => floor.level === "above")
      .reduce((sum, floor) => sum + (floor.lease_area_m2 ?? floor.area_m2), 0);
    numeric(operations, "임대 면적 (㎡)", area, value => revenue.area_m2 = value, areaInput);
    numeric(operations, "평당 월임대료 (만원)", revenue.monthly_rent_per_pyeong ?? 0,
      value => revenue.monthly_rent_per_pyeong = value, moneyInput);
    numeric(operations, "공실률 (%)", revenue.vacancy ?? 0, value => revenue.vacancy = value, rateInput);
    numeric(operations, "월 관리비 수입 (만원)", revenue.monthly_management_income ?? 0,
      value => revenue.monthly_management_income = value, moneyInput);
    numeric(operations, "월 운영비 (만원)", operation.monthly_expense ?? (operation.expense_rate != null ? null : 0), value => {
      delete operation.expense_rate;
      operation.monthly_expense = value;
    }, {...moneyInput, derived:() => operation.expense_rate != null && result ? result.annual.expense / 12 : null});
  }

  const disposition = fieldset("매각");
  const plan = property.exit || {};
  select(disposition, "매각 방식", [["","미설정"],["price","매각가 직접 입력"],["price_per_pyeong","평당가"],["cap_rate","환원율"]],
    plan.method || "", method => {
      property.exit = method ? {...plan, method} : null;
      if (method) property.exit[method] ??= method === "cap_rate" ? .05 : 0;
      if (method === "price_per_pyeong") property.exit.basis ??= "land";
    });
  if (!plan.method) return;
  if (plan.method === "price_per_pyeong") {
    numeric(disposition, "매각 평당가 (만원)", plan.price_per_pyeong, value => plan.price_per_pyeong = value, moneyInput);
    select(disposition, "평당가 기준", [["land","토지"],["building","건물"]], plan.basis, value => plan.basis = value);
  } else if (plan.method === "price") {
    numeric(disposition, "매각가 (만원)", plan.price, value => plan.price = value, {...moneyInput, extent:100000});
  } else {
    numeric(disposition, "환원율 (%)", plan.cap_rate, value => plan.cap_rate = value, {...rateInput, min:.01});
  }
  numeric(disposition, "매각비용률 (%)", plan.cost_rate, value => plan.cost_rate = value, rateInput);
  numeric(disposition, "세율 (%)", plan.tax_rate, value => plan.tax_rate = value, rateInput);
}

const costLabels = {
  purchase:"매입가", acquisition_tax:"취득세", other:"기타 매입비", construction:"공사비",
  design:"설계비", supervision:"감리비", contingency:"예비비", total:"총사업비"
};
const annualLabels = {revenue:"매출", expense:"운영비", before_interest:"이자 전 수익", interest:"이자", net:"순수익"};
const yieldLabels = {
  before_interest_on_cost_pct:"이자 전 / 사업비",
  after_interest_on_cost_pct:"이자 후 / 사업비",
  after_interest_on_equity_pct:"이자 후 / 자기자본"
};
const checkLabels = {
  ...yieldLabels, gross_profit:"총 매각차익", net_profit:"순 매각차익", cost:"매각비용",
  tax:"세금", debt_repayment:"대출 상환액", equity_recovery:"자기자본 회수액", ADR:"객단가", REVPAR:"객실당 매출"
};
function warningValue(value, code, label) {
  if (value == null) return "—";
  if (Array.isArray(value)) return value.map(item => warningValue(item, code)).join(" / ");
  if (typeof value === "object") return Object.entries(value)
    .map(([key, item]) => (checkLabels[key] || key) + " " + warningValue(item, code, key)).join(" · ");
  if (typeof value !== "number") return String(value);
  if (["C3","C5","C6","C7","C14","MZ"].includes(code)) return amount(value);
  if (["C4","C8","C10"].includes(code)) return percent(value);
  if (code === "C2" || label === "면적") return num(value) + "㎡";
  return num(value);
}
function fillTable(id, rows) {
  $(id).replaceChildren(...rows.map(([label, value, isPublic]) => {
    const row = node("tr");
    const heading = node("th", label);
    heading.scope = "row";
    row.append(heading, node("td", value, isPublic ? "public" : "assumed"));
    return row;
  }));
}

let map, marker, mapCoordinates, mapLoaded = false, mapFailed = false;
function showMap(location) {
  const {latitude, longitude} = location || {};
  const hasLocation = latitude != null && longitude != null;
  const show = visible => {
    $("map").hidden = !visible;
    $("map-note").hidden = visible;
  };
  $("map-note").textContent = hasLocation
    ? `지도 로딩 실패 · 위도 ${latitude}, 경도 ${longitude}` : "위치 미확보";
  if (!hasLocation || !window.maplibregl) {
    show(false);
    mapCoordinates = null;
    return;
  }
  const center = [longitude, latitude];
  const coordinates = center.join(",");
  show(!mapFailed);
  try {
    if (!map) {
      show(true);
      const instance = new window.maplibregl.Map({
        container:"map", style:"https://tiles.openfreemap.org/styles/liberty", center, zoom:15,
        locale:{"Map.Title":"물건 위치 지도", "AttributionControl.ToggleAttribution":"지도 출처 표시"}
      });
      try {
        marker = new window.maplibregl.Marker({color:"#176474"}).setLngLat(center).addTo(instance);
      } catch (error) {
        instance.remove();
        throw error;
      }
      map = instance;
      mapFailed = false;
      map.on("load", () => {
        mapLoaded = true;
        mapFailed = false;
        if (mapCoordinates != null) {
          show(true);
          map.resize();
        }
      });
      map.on("error", () => {
        if (!mapLoaded && !map.isStyleLoaded()) {
          mapFailed = true;
          if (mapCoordinates != null) show(false);
        }
      });
    } else if (coordinates !== mapCoordinates) {
      map.jumpTo({center, zoom:15});
      marker.setLngLat(center);
    }
    if (!mapFailed) map.resize();
    mapCoordinates = coordinates;
  } catch {
    mapCoordinates = null;
    show(false);
  }
}

let activeTab = tabs[0];
function showActivePanel() {
  const empty = !$("address").value.trim() && !property.site.parcels.length;
  $("analysis-empty").hidden = !empty;
  $("business-results").hidden = empty;
  $("pdf").hidden = empty;
  tabs.forEach(tab => {
    const active = tab === activeTab;
    tab.setAttribute("aria-selected", String(active));
    tab.tabIndex = active ? 0 : -1;
    $(tab.getAttribute("aria-controls")).hidden = !active;
  });
}

function activateTab(tab) {
  activeTab = tab;
  showActivePanel();
  if (tab.id === "business-tab" && !$("business-results").hidden) {
    showMap(result?.location ?? property.site);
  }
}
tabs.forEach((tab, index) => {
  tab.addEventListener("click", () => activateTab(tab));
  tab.addEventListener("keydown", event => {
    const next = {
      ArrowLeft:(index + tabs.length - 1) % tabs.length,
      ArrowRight:(index + 1) % tabs.length,
      Home:0,
      End:tabs.length - 1
    }[event.key];
    if (typeof next !== "number") return;
    event.preventDefault();
    activateTab(tabs[next]);
    tabs[next].focus();
  });
});

function renderTrade(comparison) {
  const available = comparison?.count > 0;
  $("trades-table").hidden = !available;
  $("trades-state").textContent = available ? "공공 실거래 자료 · 건물 통째 거래 기준"
    : "주소로 공공데이터를 불러오면 주변 실거래를 비교합니다";
  if (!available) return;
  const unitPrice = value => value == null ? "미산출" : num(value / 1e4) + "만원/평";
  const position = (value, ratio) => {
    if (ratio == null) return unitPrice(value) + " · 중위값 비교 미산출";
    const relation = ratio > 1 ? "중위값보다 낮음" : ratio < 1 ? "중위값보다 높음" : "중위값과 같음";
    return unitPrice(value) + " · " + relation;
  };
  const [start, end] = comparison.period;
  fillTable("trades", [
    ["거래 표본", num(comparison.count) + "건 · " + (start === end ? start : start + " ~ " + end), true],
    ["평당가 범위 (하위 25% ~ 상위 25%)", unitPrice(comparison.q1) + " ~ " + unitPrice(comparison.q3), true],
    ["평당가 중위값", unitPrice(comparison.median), true],
    ["이 물건 매입 평당가", position(comparison.purchase_unit_price, comparison.purchase_ratio)],
    ["이 물건 매각 평당가", position(comparison.exit_unit_price, comparison.exit_ratio)]
  ]);
}

function reviewTable(caption, labels, rows) {
  const table = node("table", null, "review-table");
  const heading = node("tr");
  labels.forEach(label => {
    const cell = node("th", label);
    cell.scope = "col";
    heading.append(cell);
  });
  const head = node("thead");
  head.append(heading);
  const body = node("tbody");
  rows.forEach(([label, ...values]) => {
    const row = node("tr");
    const cell = node("th", label);
    cell.scope = "row";
    row.append(cell);
    values.forEach(value => {
      const cell = node("td");
      cell.append(value);
      row.append(cell);
    });
    body.append(row);
  });
  table.append(node("caption", caption), head, body);
  return table;
}

function renderDistrict(district) {
  const state = $("district-state");
  const results = $("district-results");
  results.replaceChildren();
  if (district?.status !== "available") {
    const codes = district?.collection_codes || [];
    state.textContent = district?.message || "물건 좌표를 먼저 확보해 주세요.";
    if (district?.status === "uncollected") {
      state.textContent += codes.length ? " · 수집 대상 법정동 코드 " + codes.join(", ")
        : " · 지번 주소에서 법정동 코드 10자리를 확인해 해당 동의 상가 자료를 수집해 주세요.";
    }
    return;
  }
  state.textContent = "로컬 수집 상가 중 물건 좌표에서의 직선거리 기준";
  district.radii.forEach(radius => {
    const section = node("section", null, "flow");
    section.append(node("h3", "반경 " + radius.radius_m + "m"),
      reviewTable("상가 요약", ["항목", "수집 자료 기준"], [
        ["전체 업소", num(radius.total) + "곳"],
        ["음식 비중", percent(radius.food_share_pct)],
        ["소매 비중", percent(radius.retail_share_pct)],
        ["경쟁 숙박업소", num(radius.lodging_count) + "곳"]
      ]));
    [["대분류 상위 업종", radius.large], ["중분류 상위 업종", radius.medium]].forEach(([title, items]) => {
      if (!items.length) return;
      section.append(reviewTable(title, ["업종", "업소 수", "비중"], items.map(item => {
        const share = node("div", percent(item.share_pct));
        const meter = node("meter", null, "district-meter");
        meter.max = 100;
        meter.value = item.share_pct;
        meter.setAttribute("aria-hidden", "true");
        share.append(meter);
        return [item.name, num(item.count) + "곳", share];
      })));
    });
    if (radius.nearest_lodging.length) {
      section.append(reviewTable("가까운 숙박업소 (최대 5곳)", ["상호", "거리"],
        radius.nearest_lodging.map(item => [item.name, num(item.distance_m) + "m"])));
    }
    results.append(section);
  });
}

function renderLodging(review) {
  $("lodging-review").hidden = !review;
  if (!review) return;
  $("lodging-heading").textContent = review.title;
  const inputs = [
    ["현재 용도", review.new_build ? "신축 계획" : review.current_uses.map(use => use || "미확인").join(" · ")],
    ["계획 객실 수", review.rooms == null ? "미확인" : num(review.rooms) + "실"],
    ["층별 객실당 면적 추정 (층 전체 면적 ÷ 객실 수)", review.room_floors.map(floor =>
      floor.floor + " " + num(floor.gross_area_per_room_m2) + "㎡").join(" · ") || "미산출"]
  ];
  if (review.room_counts_differ) {
    inputs.push(["객실 수 확인", "계획 객실 수와 층별 합계가 달라 면적 추정값은 판정에 반영하지 않았습니다."]);
  }
  $("lodging-inputs").replaceChildren(...inputs.flatMap(([label, value]) => [node("dt", label), node("dd", value)]));
  $("lodging-rows").replaceChildren(...review.rows.map(item => {
    const row = node("tr");
    const name = node("th", item.name);
    name.scope = "row";
    const decision = node("td");
    decision.append(node("strong", item.status), node("p", item.notes.join(" · ")),
      node("p", item.basis.join(" · "), "muted"));
    const procedures = node("td");
    procedures.append(node("p", item.procedures.join(" → ")), node("p", item.facilities),
      node("p", item.operator_requirements, "muted"));
    row.append(name, decision, procedures);
    return row;
  }));
  $("lodging-checks").replaceChildren(...[
    ...review.site_checks,
    ...review.designations.map(flag => flag.name + " · " + flag.message + " · " + flag.basis)
  ].map(check => node("li", check)));
}

function renderPermitting(data) {
  const permit = data?.permitting;
  $("permitting-state").textContent = permit ? "확보한 용도지역·한도 및 물건 계산값"
    : "용도지역·한도 및 물건 계산값 미확보";
  const limit = value => value == null ? "미확인" : percent(value);
  fillTable("permitting", [
    ["용도지역", permit?.zoning || "미확인", data?.facts.zoning.public],
    ["건폐율 한도", limit(permit?.coverage_limit_pct)],
    ["이 물건 건폐율 (계산" + (permit?.coverage_estimated ? "·추정" : "") + ")", percent(permit?.coverage_pct)],
    ["법정 용적률", limit(permit?.far_base_pct)],
    ["허용 용적률 한도", limit(permit?.far_limit_pct)],
    ["이 물건 용적률 (계산)", percent(permit?.far_pct)],
    ["높이 한도", permit?.height_limit_m == null ? "미확인" : num(permit.height_limit_m) + "m"]
  ]);
}

function warningItem(warning) {
  const isError = warning.severity === "error";
  const item = node("li", null, isError ? "warning error" : "warning");
  item.append(node("strong", (isError ? "오류" : "주의") + " · " + warning.code),
    node("p", warning.message.replaceAll("REVPAR", "객실당 매출").replaceAll("ADR", "객단가")),
    node("p", "표기값 " + warningValue(warning.declared, warning.code), "muted"),
    node("p", "계산값 " + warningValue(warning.computed, warning.code), "muted"));
  return item;
}

function renderAnalysis(data) {
  const sale = data?.exit;
  const net = sale?.net_profit != null;
  const cards = [
    ["총사업비", amount(data?.costs.total)],
    ["연 순수익 (이자 후)", amount(data?.annual.net)],
    ...Object.entries(yieldLabels).map(([key,label]) => ["수익률 · " + label, percent(data?.yields[key])]),
    [net ? "순 매각차익" : "매각차익 (비용·세금 전)", amount(net ? sale.net_profit : sale?.gross_profit)]
  ];
  $("cards").replaceChildren(...cards.map(([label,value]) => {
    const card = node("div", null, "card");
    card.append(node("h3", label), node("p", value, "value assumed"));
    return card;
  }));
  fillTable("costs", Object.entries(costLabels).map(([key,label]) => [label,amount(data?.costs[key])]));
  fillTable("annual", Object.entries(annualLabels).map(([key,label]) => [label,amount(data?.annual[key])]));
  const facts = data?.facts;
  fillTable("facts", [["토지 면적", "land_area"], ["건물 연면적", "building_area"], ["용도지역", "zoning"]]
    .map(([label,key]) => {
      const fact = facts?.[key];
      const value = fact?.value;
      return [label, value == null ? "미확인" : typeof value === "number" ? num(value) + "㎡" : value, fact?.public];
    }));
  showMap(data?.location ?? property.site);
  $("business-state").textContent = data ? "입력값과 확보한 자료를 바탕으로 계산한 결과입니다." : "사업성 계산값 미산출";
  renderTrade(data?.trade_comparison);
  renderDistrict(data?.district);
  renderPermitting(data);
  renderLodging(data?.lodging_review);
  const checks = data?.warnings || [];
  $("permitting-warnings").replaceChildren(...checks.filter(warning => ["C8", "C10"].includes(warning.code)).map(warningItem));
  const warnings = checks.map(warningItem);
  $("warnings").replaceChildren(...(warnings.length ? warnings : [
    node("li", data ? "검산 경고가 없습니다." : "계산 후 검산 결과가 표시됩니다.", "muted")
  ]));
}

$("evaluation-request").onclick = () => $("evaluation-dialog").showModal();
$("new").onclick = () => {
  selected = null;
  activeTab = tabs[0];
  install(blankProperty());
  showSaved();
  $("address").focus();
};
$("reset").onclick = () => install(baseline.property, baseline.preset, baseline);
$("address").oninput = () => {
  loadVersion++;
  invalidatePdf();
  showActivePanel();
};
$("address").onkeydown = event => {
  if (event.key !== "Enter" || event.isComposing) return;
  event.preventDefault();
  $("address").blur();
  $("autofill").click();
};
$("address").onchange = () => {
  const address = $("address").value.trim();
  if (address === property.site.address) return;
  edit(() => {
    if (!preset && property.meta.project_name === property.site.address) property.meta.project_name = "";
    if (property.site.source) {
      property.site = {address, parcels:property.site.parcels.filter(parcel => parcel.source === "수기")};
      property.building = {floors:[]};
    }
    delete property.references;
    result = null;
    property.site.address = address;
    property.meta.project_name = projectName(property);
    for (const parcel of property.site.parcels) {
      if (parcel.source === "수기") parcel.lot = lotFromAddress(address);
    }
  });
  renderVariables();
  renderAnalysis(null);
};
$("assets").onchange = event => {
  edit(() => {
    const asset = event.target.value;
    if ((asset === "hotel") !== (property.meta.asset_type === "hotel")) {
      property.operation.revenue = initialRevenue(asset);
    }
    property.meta.asset_type = asset;
  });
  renderVariables();
};
$("scheme").onchange = () => {
  edit(() => {
    const scheme = $("scheme").value;
    property.meta.scheme = scheme;
    const construction = property.construction;
    if (scheme === "remodel" && construction.cost_per_pyeong && construction.area_m2 == null && construction.area_pyeong == null) {
      construction.area_m2 = floorArea();
    }
  });
  renderVariables();
};
$("save").onclick = () => {
  const address = $("address").value.trim();
  if (!address) {
    status("register-status", "주소를 입력해 주세요.", true);
    $("address").focus();
    return;
  }
  const id = selected ?? (Date.now() + "-" + Math.random().toString(36).slice(2));
  const name = projectName(property, address);
  const data = copy(property);
  data.meta.project_name = name;
  const record = {id, name, address, property:data, preset, baseline};
  const next = selected ? records.map(item => item.id === id ? record : item) : [record, ...records];
  if (!persist(next)) return;
  property.meta.project_name = name;
  selected = id;
  showSaved();
  status("register-status", "물건을 저장했습니다.");
};
$("preset").onchange = async () => {
  return loadPreset($("preset").value);
};
async function loadPreset(choice) {
  const version = ++loadVersion;
  if (!choice) {
    preset = "";
    renderComparison();
    invalidatePdf();
    return;
  }
  $("preset").value = preset;
  status("register-status", "프리셋을 불러오는 중입니다.");
  try {
    const data = await request("/api/preset?" + new URLSearchParams({name:choice}));
    if (version !== loadVersion) return;
    selected = null;
    install(data, choice);
    showSaved();
  } catch (error) {
    if (version === loadVersion) reportError("register-status", error);
  }
}
$("example").onclick = () => {
  const choice = $("preset").options[1]?.value;
  if (choice) loadPreset(choice);
};
$("example").disabled = !$("preset").options[1];
$("autofill").onclick = async () => {
  const address = $("address").value.trim();
  if (!address) {
    status("register-status", "주소를 입력해 주세요.", true);
    $("address").focus();
    return;
  }
  const version = ++loadVersion;
  $("autofill").disabled = true;
  status("register-status", "공공데이터를 조회하는 중입니다.");
  try {
    const found = await post("/api/autofill", {address, asset_type:property.meta.asset_type, scheme:$("scheme").value});
    if (version !== loadVersion) return;
    found.meta.project_name = projectName(property, address);
    const hasParcels = found.site.parcels.length > 0;
    if (!hasParcels) found.site.parcels = property.site.parcels;
    if (!found.building.floors.length) found.building.floors = property.building.floors;
    install({...property, ...found, operation:property.operation, acquisition:property.acquisition}, preset);
    status("register-status", hasParcels
      ? "공공데이터를 불러왔습니다." : "조회한 자료에 토지 면적이 없습니다. 직접 입력해 주세요.");
  } catch (error) {
    if (version === loadVersion) reportError("register-status", error);
  } finally {
    $("autofill").disabled = false;
  }
};
$("pdf").onclick = async () => {
  const address = $("address").value.trim();
  if (!address) {
    status("pdf-status", "자료표에 넣을 주소를 입력해 주세요.", true);
    return;
  }
  invalidatePdf();
  const version = pdfVersion;
  $("pdf").disabled = true;
  status("pdf-status", "현재 주소와 프리셋으로 자료표를 만드는 중입니다.");
  try {
    const data = await request("/generate?" + new URLSearchParams({address, preset}), {method:"POST"});
    if (version !== pdfVersion) return;
    $("pdf-link").href = data.pdf;
    $("pdf-link").hidden = false;
    status("pdf-status", "주소와 프리셋을 기준으로 만든 자료표입니다.");
  } catch (error) {
    if (version === pdfVersion) reportError("pdf-status", error);
  } finally {
    if (version === pdfVersion) $("pdf").disabled = false;
  }
};
window.addEventListener("load", () => showMap(property.site), {once:true});
install(blankProperty());
showSaved();
</script>
</body>
</html>
"""
