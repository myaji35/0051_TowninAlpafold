"""HappyBD workbench and its calculation adapter."""

from math import isfinite

from .calc import calculate, trade_comparison, whole_building_trades
from .fetch import cached_trade_prices, property_trade_code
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
        address = site.parcel_address or site.address
        code = property_trade_code(site.lawd_cd, site.pnu, address)
        cached = cached_trade_prices(code) if code else None
        reference = cached if cached is not None else prop.references.get("trade_prices")
        trade = trade_comparison(
            reference, prop.meta.asset_type, address, purchase_price=prop.acquisition.price,
            land_pyeong=areas["land_pyeong"], exit_unit_price=result["exit"]["land_price_per_pyeong"],
        )
        recent_trades = {}
        for row in sorted(whole_building_trades((reference or {}).get("trades")),
                          key=lambda row: row["date"], reverse=True):
            key = (row["date"], row["land_area_m2"], row["unit_price"])
            recent_trades.setdefault(key, {field: row.get(field)
                                           for field in ("date", "land_area_m2", "unit_price", "use")})
            if len(recent_trades) == 10:
                break
        warnings = check(prop, result)
        discrepancy = prop.references.get("land_area_discrepancy")
        if discrepancy:
            warnings.append({"code": "C11", "severity": "warn",
                             "message": "자료 불일치: 토지특성과 건축물대장 대지면적이 1㎡ 넘게 다릅니다. 토지특성 면적을 사용했습니다.",
                             "declared": {"건축물대장": f'{discrepancy["building"]:g}㎡'},
                             "computed": {"토지특성": f'{discrepancy["land"]:g}㎡'}})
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
                "recent_trades": list(recent_trades.values()),
                "has_cache": cached is not None,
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
<style>
:root{--ink:#172d3a;--muted:#586e7a;--accent:#176474;--line:#d7e4e8;--surface:#fff;--canvas:#edf4f6;--soft:#e6f2f3;--radius:.65rem}
*{box-sizing:border-box}
[hidden]{display:none!important}
body{margin:0;color:var(--ink);background:var(--canvas);font: .9rem/1.5 system-ui,sans-serif}
header a{color:inherit}
#happybd-home:not([href]){text-decoration:none}
#address.register-highlight{animation:register-highlight 2s ease-out}
@keyframes register-highlight{
  0%,50%,85%{border-color:var(--accent);box-shadow:0 0 0 .2rem var(--soft)}
  25%,70%,100%{border-color:var(--line);box-shadow:none}
}
@media(prefers-reduced-motion:reduce){
  #address.register-highlight{animation:none;border-color:var(--accent)}
}
.preview-banner{padding:.65rem 1.3rem;background:#ffe16a;color:#291d00;border-bottom:1px solid #a27600;font-weight:750}
header{display:flex;align-items:center;flex-wrap:wrap;gap:.55rem 1rem;padding:.85rem 1.3rem;background:#123746;color:white}
h1,h2,h3,p{margin:0}
h1{font-size:1.45rem;letter-spacing:-.045em}
h2{font-size:1.15rem}
h3{font-size:.95rem}
.studio-nav,.header-actions{display:flex;align-items:center;flex-wrap:wrap;gap:.55rem}
.studio-nav a{padding:.35rem .65rem;border-radius:var(--radius);text-decoration:none}
.studio-nav a[aria-current=page]{background:var(--soft);color:var(--ink);font-weight:700}
.studio-nav a:focus-visible{outline:2px solid currentColor;outline-offset:2px}
.header-actions{margin-inline-start:auto}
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
#lodging-review tr > :first-child{min-width:7em;white-space:nowrap}
#lodging-inputs{margin:0}
#lodging-inputs dt{font-weight:650}
#lodging-inputs dd{margin:0 0 .3rem}
#analysis-view{display:grid;grid-template-columns:250px minmax(0,1fr) 310px;gap:1px;background:var(--line);min-height:0}
.panel{background:var(--surface);min-width:0;padding:1.15rem;display:flex;flex-direction:column;gap:1rem}
.analysis{background:var(--canvas)}
@media(min-width:1024px){.analysis{padding-top:0}.analysis > [role=tablist]{padding-top:1.15rem}}
@media(min-width:1024px){body{display:grid;grid-template-rows:auto minmax(0,1fr);height:100dvh}.panel{overflow:auto;overscroll-behavior:contain}}
@media(min-width:1280px){#analysis-view{grid-template-columns:300px minmax(0,1fr) 360px}}
@media(max-width:1023px){#analysis-view{grid-template-columns:minmax(0,1fr)}}
.flow,.fields{display:grid;grid-template-columns:minmax(0,1fr);min-width:0;gap:.65rem}
.panel > *,[role=tabpanel] > *{min-width:0}
@media(max-width:1023px){
  .panel{overflow-wrap:anywhere}
  .analysis > [role=tablist]{flex-wrap:wrap}
  #lodging-review tr > :first-child{min-width:0;white-space:normal}
}
@media(max-width:540px){.summary-strip{grid-template-columns:repeat(3,minmax(0,1fr))}}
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
.estimated input{color:var(--muted)}
.estimate-badge{display:inline-block;margin-inline-start:.35em;padding:0 .45em;border:1px solid var(--line);border-radius:var(--radius);font-size:.8em}
.muted,.assumed{color:var(--muted);font-weight:400}
.public{font-weight:750;color:var(--ink)}
.status{min-height:1.35em;overflow-wrap:anywhere}
.status[data-error=true]{color:#a02a27}
.block,.summary-strip{background:var(--surface);border:1px solid var(--line);border-radius:var(--radius)}
.block{padding:.8rem}
.summary-strip{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));margin:0;font-size:.78rem}
.summary-strip > div{display:grid;align-content:space-between;gap:.18rem;padding:.35rem;overflow-wrap:anywhere}
.summary-strip > div + div{border-inline-start:1px solid var(--line)}
.summary-strip dt{font-weight:600}
.summary-strip dd{margin:0;font-variant-numeric:tabular-nums}
.ledger-card h3,.ledger-card h4{margin:0}
.ledger-badge{display:inline-block;border:1px solid var(--line);border-radius:var(--radius);padding:.1rem .45rem;font-size:.78rem;color:var(--muted)}
.ledger-badge[data-state=ok]{background:var(--soft);color:var(--accent)}
.ledger-badge[data-state=partial]{border-color:currentColor;color:#784700}
.ledger-card table td{text-align:left}
.ledger-card a{color:var(--accent)}
#registry-file{max-width:100%}
#business-form{display:block;width:100%;max-width:100%;min-width:0;height:12rem;border:0;background:var(--surface)}
.table-scroll{min-width:0;max-width:100%;overflow-x:auto}
.table-scroll th,.table-scroll td{white-space:nowrap}
table{width:100%;border-collapse:collapse;margin-top:.35rem;font-variant-numeric:tabular-nums}
th,td{padding:.42rem .12rem;border-bottom:1px solid var(--line)}
th{text-align:left;font-weight:550}
td{text-align:right}
ul{padding:0;margin:0;list-style:none}
#saved li{display:grid;grid-template-columns:minmax(0,1fr) auto auto;gap:.4rem;margin:.4rem 0}
#saved li button:first-child{text-align:left;overflow-wrap:anywhere}
#saved button[aria-current=true]{background:var(--soft);border-color:var(--accent)}
#saved small{display:block}
.warning{border-left:3px solid #975900;padding:.5rem .65rem;background:#fff7e3;overflow-wrap:anywhere}
.warning.error{border-color:#a02a27;background:#fff0ef}
.warning strong{color:#784700}
.warning.error strong{color:#a02a27}

#map-panel{padding:1.15rem;overflow:auto;align-content:start;--map-trade:#315eae;--map-lodging:#087962;--map-property:#a33b68;--map-uncollected:#838d92}
#nationwide-map{width:100%;height:max(24rem,72dvh);overflow:hidden;border:1px solid var(--line);border-radius:var(--radius);background:var(--soft)}
#map-filters summary{cursor:pointer;font-weight:700}
.map-filter-fields{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,9rem),1fr));gap:.55rem;margin-top:.55rem}
.map-legend{display:flex;flex-wrap:wrap;gap:.35rem .9rem;font-size:.8rem}
.map-legend label{display:flex;align-items:center;gap:.25rem;font-weight:600}
.map-legend input{width:auto;margin:0;accent-color:var(--accent)}
.map-dot{width:.65rem;height:.65rem;border-radius:100%;background:var(--map-trade);flex:none}
.map-dot.property{background:var(--map-property)}
.map-dot.lodging{background:var(--map-lodging)}
.map-dot.uncollected{background:var(--map-uncollected)}
.map-note{display:flex;align-items:center;gap:.35rem}
.map-ranks{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,12rem),1fr));gap:.55rem}
.map-ranks button{display:grid;gap:.2rem;width:100%;padding:.65rem;text-align:left;overflow-wrap:anywhere}
.map-ranks .map-missing{color:var(--muted);background:var(--canvas)}
#map-panel .map-pin{background:var(--map-property);color:white;border:2px solid white;border-radius:100%;min-width:1.75rem;min-height:1.75rem;padding:0 .25rem;box-shadow:0 2px 5px rgb(0 0 0 / .25)}
.map-popup{display:grid;gap:.35rem;color:var(--ink)}
#nationwide-map .maplibregl-popup-close-button{padding:0 .35rem}
#nationwide-map .maplibregl-popup-content{padding:1.3rem .7rem .65rem}
@media(min-width:1280px){
  .map-layout{grid-template-columns:minmax(0,1fr) minmax(18rem,24rem);align-items:start}
  .map-ranks{grid-template-columns:minmax(0,1fr);max-height:65dvh;overflow:auto}
}
</style>
</head>
<body>
<div>
<header><h1><a id="happybd-home">HappyBD</a></h1>
  <nav class="studio-nav" aria-label="주 메뉴">
    <a id="map-menu" href="#map" aria-controls="map-panel" aria-current="page">전국 지도</a>
    <a id="analysis-menu" href="#analysis" aria-controls="analysis-view">물건 분석</a>
  </nav>
  <div class="header-actions">
    <!--OPERATOR-->
    <button id="evaluation-request" class="primary" aria-haspopup="dialog">물건평가 의뢰 · 1건 30만원</button>
  </div>
</header>
<!--PREVIEW-->
</div>
<dialog id="evaluation-dialog" aria-labelledby="evaluation-title" aria-describedby="evaluation-note">
  <div class="flow">
    <h2 id="evaluation-title">물건평가 의뢰</h2>
    <p id="evaluation-note">정식 평가는 담당자가 자료를 확인해 작성합니다. 의뢰 접수 기능은 준비 중입니다.</p>
    <form method="dialog"><button autofocus>닫기</button></form>
  </div>
</dialog>
<main id="map-panel" class="flow" aria-labelledby="map-menu" tabindex="0">
  <details id="map-filters" class="block">
    <summary>지역 선택·검색</summary>
    <form id="map-search-form" class="map-filter-fields">
      <label>시·도<select id="map-province"><option value="">전국</option></select></label>
      <label>시군구<select id="map-district"><option value="">전체 시군구</option></select></label>
      <label>주소·물건 검색<input id="map-search" type="search" list="map-property-options" placeholder="주소 또는 물건 이름" enterkeyhint="search"></label>
      <datalist id="map-property-options"></datalist>
    </form>
  </details>
  <fieldset class="map-legend">
    <legend>지도 범례</legend>
    <label><input id="map-show-properties" type="checkbox" checked><span class="map-dot property"></span>HappyBD 물건</label>
    <label><input id="map-show-trades" type="checkbox" checked><span class="map-dot"></span>건물 통째 실거래 · 크기 거래 수 · 진하기 토지 평당가</label>
    <label><input id="map-show-lodging" type="checkbox" checked><span class="map-dot lodging"></span>숙박업소 밀도 · 크기 업소 수</label>
  </fieldset>
  <p id="map-loading-status" class="status" role="status" hidden></p>
  <progress id="map-progress" aria-label="전국 자료 준비 중" hidden></progress>
  <div class="map-layout flow">
    <div class="flow">
      <div id="nationwide-map" role="region" aria-label="대한민국 전국 지도"></div>
      <p class="muted map-note"><span class="map-dot uncollected"></span>수집된 지역만 표시 · 회색은 미수집</p>
      <p id="map-status" class="status" role="status" hidden></p>
      <p id="map-basemap-status" class="status" role="status" hidden></p>
      <p id="map-lodging-status" class="status" role="status" hidden></p>
    </div>
    <section class="block flow" aria-labelledby="map-rank-heading">
      <div class="heading">
        <h2 id="map-rank-heading">상위 목록</h2>
        <label>정렬<select id="map-sort">
          <option value="lodging_count">숙박업소 수</option>
          <option value="trade_count">통째 거래 수</option>
          <option value="median_price_per_pyeong">중위 토지 평당가</option>
        </select></label>
      </div>
      <p id="map-reference-date" class="muted"></p>
      <ul id="map-ranks" class="map-ranks"></ul>
    </section>
  </div>
</main>
<main id="analysis-view" aria-labelledby="analysis-menu" hidden>
<section id="registration" class="panel" aria-labelledby="registration-heading">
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
    <label for="registry-file">등기부등본 PDF 첨부(선택)</label>
    <input id="registry-file" type="file" accept=".pdf,application/pdf" aria-describedby="registry-help registry-status">
    <p id="registry-help" class="muted">인터넷등기소에서 내려받은 글자 PDF · 최대 20MB</p>
    <p id="registry-status" class="status muted" role="status" hidden></p>
    <button id="registry-remove" type="button" hidden>등기부 요약 삭제</button>
    <p id="register-status" class="status muted" role="status"></p>
  </div>
  <button id="import-xls">자료표 엑셀(.xls) 올리기</button>
  <input id="xls-file" type="file" accept=".xls" hidden>
  <div><div class="heading"><h3>등록한 물건 <small id="save-status" class="muted" role="status"></small></h3><button id="add-scenario">안 추가</button></div><ul id="saved"></ul><p id="saved-empty" class="muted">등록한 물건이 없습니다.</p></div>
</section>
<section class="panel analysis" aria-labelledby="analysis-heading">
  <div class="heading"><h2 id="analysis-heading">물건분석</h2><!--PDF_CONTROL--></div>
  <div role="tablist" aria-label="물건분석">
    <button role="tab" id="business-tab" aria-controls="business-panel" aria-selected="true">사업성</button>
    <button role="tab" id="records-tab" aria-controls="records-panel" aria-selected="false" tabindex="-1">공적 장부</button>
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
      <div><button id="example">전국 지도에서 예시 물건 보기</button></div>
    </section>
    <div id="business-results" class="flow" hidden>
      <p id="evidence" class="muted" hidden></p>
      <dl class="summary-strip" id="summary-strip" aria-label="사업성 요약" hidden></dl>
      <iframe id="business-form" title="프로젝트 타당성분석 자료표" sandbox="allow-scripts" srcdoc="" hidden></iframe>
      <section id="comparison" class="block flow" hidden>
        <h3>안 비교</h3>
        <p id="comparison-status" class="muted" role="status"></p>
        <div class="table-scroll" tabindex="0" role="region" aria-label="안 비교 표">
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
  <section id="records-panel" class="flow" role="tabpanel" aria-labelledby="records-tab" tabindex="0" hidden>
    <p id="records-status" class="status muted" role="status" hidden></p>
    <div id="records-content" class="flow"><!--LEDGERS--></div>
  </section>
  <section id="trades-panel" class="block flow" role="tabpanel" aria-labelledby="trades-tab" tabindex="0" hidden>
    <p id="trades-state">운영자가 실거래 자료를 준비하면 표시됩니다</p>
    <table id="trades-table" aria-label="토지 평당 실거래가 비교" hidden><tbody id="trades"></tbody></table>
    <div id="recent-trades"></div>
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
  <div class="heading"><h2 id="variables-heading">변수값 설정</h2><button id="reset" hidden>처음 값으로</button></div>
  <p id="variables-empty" class="muted">물건을 고르거나 주소를 불러오면 변수가 나타납니다</p>
  <div class="flow" id="variables" hidden></div>
</section>
</main>
<template id="preset-groups"><!--PRESETS--></template>
<script type="application/json" id="map-preset-data"><!--MAP_PRESETS--></script>
<script src="<!--BASE-->/studio-map.js"></script>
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
async function requestForm(body) {
  const appendix = property.references?.ledger_estimates ? assumptionTable() : "";
  const response = await fetch(base + "/api/form", {
    method:"POST", headers:{"Content-Type":"application/json"}, body
  });
  if (!response.ok) throw new Error((await response.json()).error || "자료표를 만들 수 없습니다.");
  const page = await response.text();
  return appendix ? page.replace("</main>", () => appendix + "</main>") : page;
}
function assumptionTable() {
  const table = node("table", null, "sheet");
  table.append(node("caption", "변수값과 자료 근거"));
  const rows = node("tbody");
  table.append(rows);
  for (const {path, label, format} of assumptionFields) {
    const source = property.references.assumption_sources?.[path];
    const value = assumptionValue(property, path);
    if (!source || value == null) continue;
    const row = node("tr");
    const heading = node("th", label);
    heading.scope = "row";
    const cell = node("td", format(value));
    cell.style.color = "#586e7a";
    const badge = node("small", source);
    badge.style.cssText = "margin-inline-start:.5em;padding:0 .4em;border:1px solid currentColor;border-radius:.35em";
    cell.append(badge);
    row.append(heading, cell);
    rows.append(row);
  }
  return table.outerHTML;
}
let formFrame = $("business-form");
let pendingForm = "";
function showForm() {
  if (!pendingForm || $("business-panel").hidden) return;
  const nextFrame = formFrame.cloneNode(false);
  nextFrame.hidden = false;
  nextFrame.srcdoc = pendingForm;
  pendingForm = "";
  formFrame.replaceWith(nextFrame);
  formFrame = nextFrame;
}
function clearForm() {
  pendingForm = "";
  formFrame.hidden = true;
  formFrame.style.removeProperty("height");
  formFrame.srcdoc = "";
}
window.addEventListener("message", event => {
  const height = event.data?.height;
  if (event.source === formFrame.contentWindow && event.origin === "null"
      && event.data?.type === "feasibility-form-size" && Number.isSafeInteger(height) && height > 0) {
    formFrame.style.height = height + "px";
  }
});
function reportError(id, error) {
  status(id, error instanceof TypeError || error instanceof SyntaxError
    ? "서버에 연결하지 못했습니다. 잠시 후 다시 시도해 주세요." : error.message, true);
}

function initialRevenue(asset) {
  return asset === "hotel" ? {kind:"hotel", adr:0, occupancy:0}
    : {kind:"lease", monthly_rent_per_pyeong:0, vacancy:0};
}
const assumptionFields = [];
function assumptionValue(data, path) {
  return path.split(".").reduce((block, key) => block?.[key], data);
}
function setAssumption(data, path, value, source) {
  const keys = path.split(".");
  const key = keys.pop();
  const target = keys.reduce((block, part) => block[part], data);
  if (value == null) delete target[key];
  else target[key] = value;
  data.references ??= {};
  data.references.assumption_sources ??= {};
  if (value == null) delete data.references.assumption_sources[path];
  else data.references.assumption_sources[path] = source;
}
function hotelConversion(data) {
  return data.meta.asset_type === "hotel" ? data.references?.ledger_estimates?.hotel_conversion : null;
}
function applyConstructionDefaults(data, put, manualArea = false, convertHold = true) {
  const ledger = data.references.ledger_estimates;
  const conversion = hotelConversion(data);
  if (conversion && convertHold && data.meta.scheme === "hold") {
    setAssumption(data, "meta.scheme", "remodel", ledger.source);
  }
  const remodel = data.meta.scheme === "remodel" && conversion;
  put("construction.cost_per_pyeong", remodel ? conversion.cost_per_pyeong :
    data.meta.scheme === "develop" ? ledger.construction_cost : 0);
  if (remodel && !manualArea) {
    delete data.construction.area_pyeong;
    put("construction.area_m2", conversion.area_m2);
  } else if (!manualArea && data.references.assumption_sources["construction.area_m2"] === ledger.source) {
    put("construction.area_m2", null);
  }
}
function applyExitDefaults(data, put, manualMethod) {
  const ledger = data.references.ledger_estimates;
  const hold = data.meta.scheme === "hold";
  const price = data.references.assumption_sources["acquisition.price"] === ledger.source
    ? data.acquisition.price : ledger.values["acquisition.price"];
  if (!manualMethod) put("exit.method", hold ? (price == null ? null : "price") : "cap_rate");
  if (data.exit.method === "price") put("exit.price", manualMethod ? data.exit.price : price);
  if (data.exit.method === "cap_rate") put("exit.cap_rate", ledger.values["exit.cap_rate"]);
}
function applyLedgerDefaults(data, previous, preserve, sameAddress) {
  const ledger = data.references?.ledger_estimates;
  if (!ledger) return data;
  const source = ledger.source;
  const previousSources = previous.references?.assumption_sources || {};
  const keep = path => sameAddress && (previousSources[path] === "수기" ||
    (preserve && !previous.references?.ledger_estimates && assumptionValue(previous, path) != null));
  data.references.assumption_sources = {};
  const put = (path, value) => {
    if (keep(path)) setAssumption(data, path, assumptionValue(previous, path), "수기");
    else setAssumption(data, path, value, source);
  };
  const assetPath = "meta.asset_type";
  if (previousSources[assetPath] === "수기") {
    setAssumption(data, assetPath, previous.meta.asset_type, "수기");
  } else if (ledger.asset_type) {
    data.meta.asset_type = ledger.asset_type;
  }
  if (previousSources["meta.scheme"] === "수기" || (preserve && !previous.references?.ledger_estimates)) {
    setAssumption(data, "meta.scheme", previous.meta.scheme, "수기");
  } else if (ledger.values["meta.scheme"]) {
    setAssumption(data, "meta.scheme", ledger.values["meta.scheme"], source);
  }
  data.acquisition = {...(sameAddress ? previous.acquisition : data.acquisition)};
  put("acquisition.price", ledger.values["acquisition.price"]);
  if (ledger.purchase_basis.multiplier != null) {
    put("references.price_multiplier", ledger.purchase_basis.multiplier);
    if (!keep("acquisition.price")) {
      put("acquisition.price", Math.round(ledger.purchase_basis.official_total * data.references.price_multiplier));
    }
  }
  data.construction = preserve ? {...previous.construction} : {};
  const areaPath = "construction.area_m2";
  const manualArea = keep(areaPath) || keep("construction.area_pyeong") || data.construction.area_pyeong != null;
  if (!manualArea && previousSources[areaPath] === source) delete data.construction.area_m2;
  applyConstructionDefaults(data, put, manualArea);
  const keepFinancing = preserve && previous.financing && (previous.references?.ledger_estimates ||
    previous.financing.tranches.length);
  data.financing = keepFinancing ? copy(previous.financing) : {tranches:[{name:"담보대출"}]};
  data.references.loan_ratios = preserve ? {...previous.references?.loan_ratios} : {};
  if (!keepFinancing) {
    put("references.loan_ratios.0", ledger.values["financing.tranches.0.ratio"]);
    put("financing.tranches.0.interest_rate", ledger.values["financing.tranches.0.interest_rate"]);
  }
  data.operation = preserve ? copy(previous.operation) : {revenue:initialRevenue(data.meta.asset_type)};
  const switchingKind = (data.meta.asset_type === "hotel") !== (previous.meta.asset_type === "hotel");
  if (switchingKind) data.operation.revenue = initialRevenue(data.meta.asset_type);
  if (data.operation.revenue.kind !== "sale") {
    for (const [field, value] of Object.entries(ledger.operations[data.meta.asset_type])) {
      const path = field === "expense_rate" ? "operation.expense_rate" : "operation.revenue." + field;
      if (field === "expense_rate" && data.operation.monthly_expense != null) continue;
      if (switchingKind && path.startsWith("operation.revenue.")) setAssumption(data, path, value, source);
      else put(path, value);
    }
  }
  data.exit = preserve && previous.exit ? {...previous.exit} : {};
  if (keep("exit.method")) put("exit.method");
  applyExitDefaults(data, put, keep("exit.method"));
  put("exit.cost_rate", ledger.values["exit.cost_rate"]);
  for (const [path, provenance] of Object.entries(previousSources)) {
    const loanInput = keepFinancing && (path.startsWith("financing.") || path.startsWith("references.loan_ratios."));
    const retainedManual = preserve && provenance === "수기";
    if ((loanInput || retainedManual) && assumptionValue(data, path) === assumptionValue(previous, path)
        && assumptionValue(data, path) != null) {
      data.references.assumption_sources[path] ??= provenance;
    }
  }
  return data;
}
function blankProperty() {
  return {
    meta:{project_name:"", asset_type:"office", scheme:"hold"},
    site:{address:"", parcels:[]}, building:{floors:[]}, acquisition:{price:0},
    construction:{}, financing:{tranches:[]}, operation:{revenue:initialRevenue("office")}
  };
}

const presetGroups = new Map();
for (const group of $("preset-groups").content.querySelectorAll("optgroup")) {
  const names = Array.from(group.children, option => option.value);
  for (const name of names) presetGroups.set(name, names);
}

let nationwideMap;
let property, baseline, preset = "", selected = null, result = null;
let autosave = false;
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
function newId() {
  return Date.now() + "-" + Math.random().toString(36).slice(2);
}
function projectRecord(data, id = newId(), choice = "", original = null) {
  return {id, name:projectName(data), address:data.site.address, property:data,
    preset:choice, baseline:original};
}
function openSaved(record) {
  selected = record.id;
  activateTab($("business-tab"));
  install(record.property, record.preset, record.baseline);
  showSaved();
}
function showSaved() {
  nationwideMap?.refreshProperties();
  $("saved").replaceChildren();
  $("saved-empty").hidden = records.length > 0;
  records.forEach(record => {
    const row = node("li");
    const name = projectName(record.property, record.address);
    const open = button(record.property.meta.scenario || name, () => {
      openSaved(record);
    });
    open.setAttribute("aria-current", String(selected === record.id));
    if (record.property.meta.scenario) open.append(node("small", name, "muted"));
    if (name !== record.address) open.append(node("small", record.address, "muted"));
    const rename = button("이름 변경", () => {
      const scenario = window.prompt("안 이름", record.property.meta.scenario || name)?.trim();
      if (!scenario) return;
      const updated = copy(record);
      updated.property.meta.scenario = scenario;
      if (updated.baseline) updated.baseline.property.meta.scenario = scenario;
      if (!persist(records.map(item => item.id === record.id ? updated : item))) return;
      if (selected === record.id) {
        property.meta.scenario = scenario;
        if (baseline) baseline.property.meta.scenario = scenario;
      }
      showSaved();
      renderComparison();
    });
    rename.setAttribute("aria-label", (record.property.meta.scenario || name) + " 이름 바꾸기");
    const remove = button("삭제", () => {
      if (!persist(records.filter(item => item.id !== record.id))) return;
      if (selected === record.id) {
        const key = record.property.meta.project_key;
        const remaining = key && records.find(item => item.property.meta.project_key === key);
        selected = remaining?.id ?? null;
        if (remaining) install(remaining.property, remaining.preset, remaining.baseline);
        else {
          activeTab = tabs[0];
          install(blankProperty());
        }
      } else {
        renderComparison();
      }
      showSaved();
      status("register-status", "저장 목록에서 삭제했습니다.");
    });
    remove.setAttribute("aria-label", (record.property.meta.scenario || name) + " 삭제");
    row.append(open, rename, remove);
    $("saved").append(row);
  });
}
function invalidatePdf() {
  pdfVersion++;
  $("pdf-link").hidden = true;
  if ($("pdf")) $("pdf").disabled = false;
  status("pdf-status", "");
}
function install(data, choice = "", original = null, {
  save = !choice && selected === null
} = {}) {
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
  autosave = save;
  status("save-status", "");
  invalidatePdf();
  status("registry-status", "");
  status("register-status", "");
  renderAnalysis(null);
  renderVariables();
  renderComparison();
  schedule();
}
let comparisonRows = [], comparisonTask;
function renderComparison() {
  comparisonTask = loadComparison();
  return comparisonTask;
}
async function loadComparison() {
  comparisonRows = [];
  const version = ++comparisonVersion;
  const names = presetGroups.get(preset) || [];
  const projectKey = records.find(record => record.id === selected)?.property.meta.project_key;
  const scenarios = projectKey ? records.filter(record => record.property.meta.project_key === projectKey) : [];
  const jobs = [];
  if (selected === null && names.length >= 2) jobs.push(post("/api/compare", {presets:names}));
  if (scenarios.length >= 2) {
    for (const record of scenarios) {
      jobs.push(post("/api/analyze", record.property).then(data => [{
        scenario: record.property.meta.scenario || projectName(record.property),
        total: data.costs.total, equity: data.equity, annual_net: data.annual.net,
        yields: data.yields, exit_profit: data.exit.gross_profit
      }]));
    }
  }
  $("comparison").hidden = !jobs.length;
  $("comparison-rows").replaceChildren();
  if (!jobs.length) {
    status("comparison-status", "");
    return;
  }
  status("comparison-status", "계산 중…");
  try {
    const results = await Promise.allSettled(jobs);
    if (version !== comparisonVersion) return;
    const rows = results.flatMap(item => item.status === "fulfilled" ? item.value : []);
    comparisonRows = rows;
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
    const failures = results.filter(item => item.status === "rejected").length;
    status("comparison-status", failures ? "일부 안의 계산 결과를 불러오지 못했습니다."
      : scenarios.length >= 2 ? "저장한 입력값 기준" : "예시 안의 원본 입력값 기준", failures > 0);
  } catch (error) {
    if (version === comparisonVersion) reportError("comparison-status", error);
  }
}
function addressKey(address) {
  return address.trim().replace(/\s+/g, " ");
}
function matchingRecord(data, candidates = records) {
  const address = addressKey(data.site.address);
  const scenario = data.meta.scenario || "";
  return candidates.find(item => addressKey(item.address) === address &&
    (item.property.meta.scenario || "") === scenario);
}
function saveAnalyzedProperty() {
  if (!property.site.address.trim() || $("address").value.trim() !== property.site.address.trim()) return;
  const existing = records.find(item => item.id === selected) || matchingRecord(property) ||
    (!property.meta.scenario && records.find(item => addressKey(item.address) === addressKey(property.site.address)));
  const record = projectRecord(copy(property), existing?.id, preset, copy(baseline));
  const existingMeta = existing?.property.meta;
  if (existingMeta?.project_key && !record.property.meta.project_key) {
    const {project_key, scenario} = existingMeta;
    Object.assign(record.property.meta, {project_key, scenario});
    Object.assign(record.baseline.property.meta, {project_key, scenario});
  }
  const next = existing ? records.map(item => item.id === record.id ? record : item) : [record, ...records];
  if (!persist(next)) return;
  Object.assign(property.meta, record.property.meta);
  baseline = copy(record.baseline);
  selected = record.id;
  autosave = false;
  showSaved();
  renderComparison();
  status("save-status", "저장됨");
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
  if (property.references?.ledger_estimates && property.acquisition.price == null) {
    renderAnalysis(null);
    status("analysis-status", "분석하려면 매입가를 입력해 주세요.");
    return;
  }
  for (const [index, ratio] of Object.entries(property.references?.loan_ratios || {})) {
    const loan = property.financing.tranches[index];
    if (loan) loan.amount = Math.round(property.acquisition.price * ratio);
  }
  status("analysis-status", "계산 중…");
  timer = setTimeout(async () => {
    if (version !== revision) return;
    try {
      const analysisTask = post("/api/analyze", property).then(data => {
        if (version === revision && autosave) saveAnalyzedProperty();
        return data;
      });
      const [analysis, form] = await Promise.allSettled([
        analysisTask, requestForm(JSON.stringify(property))
      ]);
      if (version !== revision) return;
      if (analysis.status === "rejected") throw analysis.reason;
      result = analysis.value;
      renderAnalysis(result);
      updateDerivedControls();
      if (form.status === "fulfilled") {
        pendingForm = form.value;
        showForm();
        status("analysis-status", result.error || "", Boolean(result.error));
      } else {
        clearForm();
        reportError("analysis-status", form.reason);
      }
    } catch (error) {
      if (version !== revision) return;
      result = null;
      renderAnalysis(null);
      reportError("analysis-status", error);
    }
  }, autosave ? 1000 : 300);
}
function edit(update) {
  loadVersion++;
  const before = JSON.stringify(property);
  update();
  if (JSON.stringify(property) !== before) {
    if (preset && selected === null && !autosave) {
      // The edited example becomes an independent registration.
      for (const data of [property, baseline.property]) {
        delete data.meta.project_key;
        delete data.meta.scenario;
      }
    }
    autosave = true;
    status("save-status", "");
  }
  schedule();
}

function numeric(parent, label, value, update, options = {}) {
  const {path, scale = 1, step = "any", sliderStep = step, digits, min = 0, max, extent = 100, derived, disabled = false} = options;
  const group = node("div", null, "fields");
  const caption = node("label", label);
  const badge = node("small", "", "estimate-badge muted");
  const showSource = () => {
    const source = path && property.references?.assumption_sources?.[path];
    badge.hidden = !source;
    badge.textContent = source || "";
    group.classList.toggle("estimated", source === "추정");
  };
  showSource();
  if (path) {
    caption.append(badge);
    assumptionFields.push({path, label, format:stored => displayValue(stored / scale)});
  }
  const changeValue = stored => {
    update(stored);
    if (path) setAssumption(property, path, stored, "수기");
    showSource();
  };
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
    : new Intl.NumberFormat("en", {useGrouping:false, minimumFractionDigits:digits, maximumFractionDigits:digits}).format;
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
    edit(() => changeValue(field.valueAsNumber * scale));
  });
  field.addEventListener("change", () => {
    if (!field.value || !field.validity.valid) field.reportValidity();
    else {
      field.value = displayValue(field.valueAsNumber);
      if (options.refresh) renderVariables();
    }
  });
  field.required = true;
  slider.addEventListener("input", () => {
    field.value = displayValue(slider.valueAsNumber);
    edit(() => changeValue(slider.valueAsNumber * scale));
  });
  if (options.refresh) slider.addEventListener("change", renderVariables);
  if (derived) derivedControls.push(() => {
    const stored = derived();
    if (stored != null && document.activeElement !== field && document.activeElement !== slider) setValue(stored);
  });
  return setValue;
}
const moneyInput = {scale:1e4, extent:100, sliderStep:1, digits:0};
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
  derivedControls.length = assumptionFields.length = 0;
  const variables = $("variables");
  variables.replaceChildren();
  const hasProperty = Boolean(selected || preset || property.site.address ||
    property.site.parcels.length || property.building.floors.length);
  variables.hidden = $("reset").hidden = !hasProperty;
  $("variables-empty").hidden = hasProperty;
  if (!hasProperty) return;

  const land = fieldset("대지");
  const parcels = property.site.parcels;
  const manualArea = !parcels.length || (parcels.length === 1 && parcels[0].source === "수기");
  const landArea = parcels.length ? parcels.reduce((total, parcel) => total + parcel.area_m2, 0) : null;
  numeric(land, "토지 면적(㎡)", landArea, value => {
    property.site.parcels = [{lot:lotFromAddress(property.site.address), area_m2:value, source:"수기"}];
  }, {...areaInput, min:.01, disabled:!manualArea});
  const areaSource = parcels[0]?.source?.area_m2?.source;
  if (areaSource === "건축물대장 대지면적") land.append(node("p", areaSource, "muted"));

  const {acquisition, construction, financing, operation} = property;
  const purchase = fieldset("매입");
  const ledger = property.references?.ledger_estimates;
  const basis = ledger?.purchase_basis;
  const setPurchasePrice = numeric(purchase, "매입가 (만원)", acquisition.price, value => acquisition.price = value, {...moneyInput, extent:100000, path:"acquisition.price"});
  if (basis?.trade_price != null) purchase.append(node("p", "산정 근거 · 주변 건물 통째 실거래 토지평당가 중위값", "muted"));
  if (basis?.official_total != null) {
    numeric(purchase, "공시지가 시세 배수", property.references.price_multiplier, value => {
      if (property.references.assumption_sources["acquisition.price"] === "추정") {
        const price = Math.round(basis.official_total * value);
        setAssumption(property, "acquisition.price", price, "추정");
        setPurchasePrice(price);
      }
    }, {extent:4, sliderStep:.1, path:"references.price_multiplier"});
  }
  numeric(purchase, "취득세율 (%)", acquisition.tax_rate ?? .046, value => acquisition.tax_rate = value, rateInput);

  const works = fieldset("공사");
  const schemeLabel = {hold:"보유·운영", develop:"신축", remodel:"리모델링"};
  const schemeSource = property.references?.assumption_sources?.["meta.scheme"];
  if (ledger) {
    select(works, "사업방식", Object.entries(schemeLabel), property.meta.scheme, setScheme);
    if (schemeSource) works.lastElementChild.append(node("small", schemeSource, "estimate-badge muted"));
    assumptionFields.push({path:"meta.scheme", label:"사업방식", format:value => schemeLabel[value]});
  }
  numeric(works, "평당 공사비 (만원)", construction.cost_per_pyeong ?? 0, value => {
    construction.cost_per_pyeong = value;
    if (property.meta.scheme === "remodel" && construction.area_pyeong == null && construction.area_m2 == null) {
      construction.area_m2 = floorArea();
      setConstructionArea(construction.area_m2);
    }
  }, {...moneyInput, extent:1500, path:"construction.cost_per_pyeong"});
  const setConstructionArea = numeric(works, "공사 면적 (㎡)", construction.area_m2 ?? (construction.area_pyeong != null
    ? construction.area_pyeong * squareMetresPerPyeong : property.meta.scheme === "develop" ? floorArea() : 0), value => {
    delete construction.area_pyeong;
    construction.area_m2 = value;
  }, {...areaInput, path:"construction.area_m2"});

  const funds = fieldset("자금조달");
  financing.tranches.forEach((loan, index) => {
    const row = node("div", null, "loan fields");
    const heading = node("div", null, "heading");
    const remove = button("삭제", () => {
      edit(() => {
        financing.tranches.splice(index, 1);
        const sources = property.references?.assumption_sources || {};
        for (const path of Object.keys(sources)) {
          const match = path.match(/^(financing\.tranches\.|references\.loan_ratios\.)(\d+)(.*)$/);
          if (!match || Number(match[2]) < index) continue;
          const provenance = sources[path];
          delete sources[path];
          if (Number(match[2]) > index) sources[match[1] + (Number(match[2]) - 1) + match[3]] = provenance;
        }
        const ratios = property.references?.loan_ratios;
        if (ratios) {
          delete ratios[index];
          for (const key of Object.keys(ratios)) {
            if (Number(key) <= index) continue;
            ratios[Number(key) - 1] = ratios[key];
            delete ratios[key];
          }
        }
      });
      renderVariables();
    });
    remove.setAttribute("aria-label", loan.name + " 삭제");
    heading.append(node("h3", loan.name), remove);
    row.append(heading);
    const loanPath = "financing.tranches." + index;
    const ratioPath = "references.loan_ratios." + index;
    const ratio = property.references?.loan_ratios?.[index];
    numeric(row, "대출 금액 (만원)", loan.amount ?? result?.loans?.[index], value => {
      delete loan.ratio;
      if (ratio != null) setAssumption(property, ratioPath, null, "수기");
      loan.amount = value;
    }, {...moneyInput, refresh:ratio != null, extent:100000, path:loanPath + ".amount",
        derived:() => loan.ratio != null ? result?.loans?.[index] : loan.amount});
    if (ratio != null) {
      numeric(row, "매입가 대비 대출 (%)", ratio, () => {}, {...rateInput, path:ratioPath});
    }
    numeric(row, "금리 (%)", loan.interest_rate, value => loan.interest_rate = value,
      {...rateInput, path:loanPath + ".interest_rate"});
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
    numeric(operations, "객실수 (실)", rooms, value => revenue.rooms = value, {step:1, sliderStep:1, path:"operation.revenue.rooms"});
    const conversion = hotelConversion(property);
    if (conversion) {
      if (property.references.assumption_sources["operation.revenue.rooms"] === "추정") {
        operations.append(node("p", conversion.basis, "muted"));
      }
      operations.append(button("용도변경·인허가 탭에서 검토하기", () => {
        const tab = $("permitting-tab");
        activateTab(tab);
        tab.focus();
      }));
    }
    numeric(operations, "객단가 (만원)", revenue.adr ?? 0, value => revenue.adr = value, {...moneyInput, path:"operation.revenue.adr"});
    numeric(operations, "가동률 (%)", revenue.occupancy ?? 0, value => revenue.occupancy = value, {...rateInput, path:"operation.revenue.occupancy"});
    numeric(operations, "운영비율 (%)", operation.expense_rate ?? (operation.monthly_expense == null ? 0 : null), value => {
      setAssumption(property, "operation.monthly_expense", null, "수기");
      operation.expense_rate = value;
    }, {...rateInput, path:"operation.expense_rate", derived:() => operation.expense_rate == null && result?.annual?.revenue
      ? result.annual.expense / result.annual.revenue : null});
  } else if (revenue.kind === "sale" || (revenue.kind == null && revenue.price_per_pyeong != null)) {
    operations.append(node("p", "이 프리셋은 분양 수입 가정을 사용합니다.", "muted"));
  } else {
    const area = revenue.area_m2 ?? revenueRows().filter(floor => floor.level === "above")
      .reduce((sum, floor) => sum + (floor.lease_area_m2 ?? floor.area_m2), 0);
    numeric(operations, "임대 면적 (㎡)", area, value => revenue.area_m2 = value, {...areaInput, path:"operation.revenue.area_m2"});
    numeric(operations, "평당 월임대료 (만원)", revenue.monthly_rent_per_pyeong ?? 0,
      value => revenue.monthly_rent_per_pyeong = value, {...moneyInput, path:"operation.revenue.monthly_rent_per_pyeong"});
    const rentBasis = ledger?.rent_basis;
    if (rentBasis) {
      const note = node("p", "산정 근거 · 자산유형 기본 " + num(rentBasis.asset_rents[property.meta.asset_type] / 1e4) +
        "만원과 추정 매입가 × 목표 표면수익률 " + percent(rentBasis.target_yield * 100) +
        " ÷ 12 ÷ 추정 임대면적(평)으로 산정한 " + num(rentBasis.target_rent / 1e4) +
        "만원 중 큰 값", "muted");
      const updateBasis = () => {
        note.hidden = property.references.assumption_sources["operation.revenue.monthly_rent_per_pyeong"] !== "추정";
      };
      operations.append(note);
      derivedControls.push(updateBasis);
      updateBasis();
    }
    numeric(operations, "공실률 (%)", revenue.vacancy ?? 0, value => revenue.vacancy = value, {...rateInput, path:"operation.revenue.vacancy"});
    numeric(operations, "월 관리비 수입 (만원)", revenue.monthly_management_income ?? 0,
      value => revenue.monthly_management_income = value, moneyInput);
    if (ledger) numeric(operations, "운영비율 (%)", operation.expense_rate, value => {
      setAssumption(property, "operation.monthly_expense", null, "수기");
      operation.expense_rate = value;
    }, {...rateInput, path:"operation.expense_rate"});
    numeric(operations, "월 운영비 (만원)", operation.monthly_expense ?? (operation.expense_rate != null ? null : 0), value => {
      setAssumption(property, "operation.expense_rate", null, "수기");
      operation.monthly_expense = value;
    }, {...moneyInput, refresh:operation.expense_rate != null, path:"operation.monthly_expense",
        derived:() => operation.expense_rate != null && result?.annual ? result.annual.expense / 12 : null});
  }

  const disposition = fieldset("매각");
  const plan = property.exit || {};
  select(disposition, "매각 방식", [["","미설정"],["price","매각가 직접 입력"],["price_per_pyeong","평당가"],["cap_rate","환원율"]],
    plan.method || "", method => {
      property.exit = method ? {...plan, method} : null;
      if (method) setAssumption(property, "exit.method", method, "수기");
      else {
        for (const path of Object.keys(property.references?.assumption_sources || {})) {
          if (path.startsWith("exit.")) delete property.references.assumption_sources[path];
        }
      }
      if (method && property.exit[method] == null) {
        const cap = property.meta.scheme === "hold" ? ledger?.hold_reference_cap_rate : ledger?.values["exit.cap_rate"];
        setAssumption(property, "exit." + method, method === "cap_rate" ? cap ?? .05 : 0,
          method === "cap_rate" && cap ? "추정" : "수기");
      }
      if (method === "price_per_pyeong") property.exit.basis ??= "land";
    });
  if (!plan.method) return;
  const methodLabel = {price:"매각가 직접 입력", price_per_pyeong:"평당가", cap_rate:"환원율"}[plan.method];
  const methodSource = property.references?.assumption_sources?.["exit.method"];
  if (methodSource) disposition.lastElementChild.append(node("small", methodSource, "estimate-badge muted"));
  assumptionFields.push({path:"exit.method", label:"매각 방식", format:() => methodLabel});
  if (plan.method === "price_per_pyeong") {
    numeric(disposition, "매각 평당가 (만원)", plan.price_per_pyeong, value => plan.price_per_pyeong = value, moneyInput);
    select(disposition, "평당가 기준", [["land","토지"],["building","건물"]], plan.basis, value => plan.basis = value);
  } else if (plan.method === "price") {
    numeric(disposition, "매각가 (만원)", plan.price, value => plan.price = value, {...moneyInput, extent:100000, path:"exit.price"});
    if (property.meta.scheme === "hold" && methodSource === "추정") {
      const basisNote = node("p", "산정 근거 · 시세 유지 가정", "muted");
      const updateBasis = () => {
        basisNote.hidden = property.references.assumption_sources["exit.price"] !== "추정";
      };
      disposition.append(basisNote);
      derivedControls.push(updateBasis);
      updateBasis();
    }
  } else {
    numeric(disposition, "환원율 (%)", plan.cap_rate, value => plan.cap_rate = value, {...rateInput, min:.01, path:"exit.cap_rate"});
  }
  numeric(disposition, "매각비용률 (%)", plan.cost_rate, value => plan.cost_rate = value, {...rateInput, path:"exit.cost_rate"});
  numeric(disposition, "세율 (%)", plan.tax_rate, value => plan.tax_rate = value, rateInput);
  if (property.meta.scheme === "hold" && plan.method !== "cap_rate" && ledger) {
    const note = node("p", "", "muted");
    const rate = ledger.hold_reference_cap_rate ?? .055;
    const updateReference = () => {
      const noi = result?.annual?.before_interest;
      note.textContent = "참고: 임대수익 환원가 " + (noi > 0 ? num(noi / rate / 1e8) + "억" : "미산출") +
        " (환원율 " + percent(rate * 100) + ")";
    };
    disposition.append(note);
    derivedControls.push(updateReference);
    updateReference();
  }
}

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

let activeTab = tabs[0];
function showStudioView(view) {
  const mapVisible = view === "map";
  $("map-panel").hidden = !mapVisible;
  $("analysis-view").hidden = mapVisible;
  $("map-menu").setAttribute("aria-current", mapVisible ? "page" : "false");
  $("analysis-menu").setAttribute("aria-current", mapVisible ? "false" : "page");
  if (mapVisible) nationwideMap?.show();
}

function navigateStudio(view, replace = false) {
  const hash = "#" + view;
  if (window.location.hash !== hash) {
    if (replace) window.history.replaceState(null, "", hash);
    else window.history.pushState(null, "", hash);
  }
  showStudioView(view);
}

function restoreStudioView() {
  showStudioView(window.location.hash === "#analysis" ? "analysis" : "map");
}

function initializeStudioView() {
  const register = new URLSearchParams(window.location.search).get("start") === "register";
  const hash = window.location.hash;
  const view = hash === "#analysis" || (hash !== "#map" && register) ? "analysis" : "map";
  navigateStudio(view, true);
  window.addEventListener("hashchange", restoreStudioView);
}

let recordsRequest = "";
async function renderRecords() {
  const body = JSON.stringify({
    site: {pnu: property.site.pnu},
    building: property.building,
    references: property.references,
    land_registry: property.land_registry, registry: property.registry
  });
  if (body === recordsRequest) return;
  recordsRequest = body;
  $("records-content").replaceChildren();
  status("records-status", "장부 자료를 표시하는 중입니다.");
  try {
    const page = await request("/api/ledgers", {
      method:"POST", headers:{"Content-Type":"application/json"}, body
    });
    if (body !== recordsRequest) return;
    $("records-content").innerHTML = page.html;
    status("records-status", "");
  } catch (error) {
    if (body !== recordsRequest) return;
    recordsRequest = "";
    reportError("records-status", error);
  }
}
function showActivePanel() {
  if (activeTab?.id === "records-tab") renderRecords();
  $("registry-remove").hidden = property.registry?.status !== "ok";
  const empty = !$("address").value.trim() && !property.site.parcels.length;
  $("analysis-empty").hidden = !empty;
  $("business-results").hidden = empty;
  if ($("pdf")) $("pdf").hidden = empty;
  tabs.forEach(tab => {
    const active = tab === activeTab;
    tab.setAttribute("aria-selected", String(active));
    tab.tabIndex = active ? 0 : -1;
    $(tab.getAttribute("aria-controls")).hidden = !active;
  });
}

function activateTab(tab) {
  const fromMap = $("analysis-view").hidden;
  if (fromMap) navigateStudio("analysis");
  activeTab = tab;
  showActivePanel();
  showForm();
  if (fromMap) tab.focus();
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
  $("recent-trades").replaceChildren();
  $("trades-state").textContent = available ? "공공 실거래 자료 · 건물 통째 거래 기준"
    : comparison?.has_cache ? "토지면적이 확인된 건물 통째 거래가 없습니다."
      : "운영자가 실거래 자료를 준비하면 표시됩니다";
  if (!available) return;
  const unitPrice = value => value == null ? "미산출" : num(value / 1e4) + "만원/평";
  const position = (value, ratio) => {
    if (ratio == null) return unitPrice(value) + " · 중위값 비교 미산출";
    const relation = ratio > 1 ? "중위값보다 낮음" : ratio < 1 ? "중위값보다 높음" : "중위값과 같음";
    return unitPrice(value) + " · " + relation;
  };
  const trades = comparison.recent_trades || [];
  const recent = trades.filter(row => row.land_area_m2 >= 33);
  if (recent.length) {
    $("recent-trades").append(reviewTable("최근 건물 통째 거래", ["거래일", "대지면적", "평당가", "용도"],
      recent.map(row => [row.date, num(row.land_area_m2) + "㎡", unitPrice(row.unit_price), row.use || "미확인"])));
  }
  const excluded = trades.length - recent.length;
  if (excluded) $("recent-trades").append(node("p", "대지 33㎡ 미만 " + excluded + "건 제외", "muted"));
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
  const scroll = node("div", null, "table-scroll");
  scroll.tabIndex = 0;
  scroll.setAttribute("role", "group");
  scroll.setAttribute("aria-label", caption + " 표");
  scroll.append(table);
  return scroll;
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
  const refs = property.references;
  const evidence = $("evidence");
  evidence.hidden = !refs?.lookup_status && !property.registry && !data;
  const lookupLabel = label => {
    const lookup = refs?.lookup_status?.[label];
    if (lookup?.status === "ok") return label + " ✓ 확보";
    if (lookup?.status === "partial") return label + " △ 일부 확보 (" + (lookup.reason || "일부 항목 누락") + ")";
    return label + " ✗ 미확보 (" + (lookup?.reason || "조회 자료 없음") + ")";
  };
  const estimates = Object.entries(refs?.assumption_sources || {}).filter(([path, source]) =>
    source === "추정" && assumptionValue(property, path) != null &&
    (path !== "exit.cap_rate" || property.exit?.method === "cap_rate")).length;
  evidence.textContent = ["자료 근거", lookupLabel("건축물대장"), lookupLabel("토지이용계획"),
    lookupLabel("토지특성"), property.registry ? "등기부 첨부" : "등기부 미첨부",
    "추정값 " + estimates + "개"].join(" / ");
  const sale = data?.exit;
  const net = sale?.net_profit != null;
  const summary = [
    ["총사업비", amount(data?.costs?.total)],
    ["연 순수익 (이자 후)", amount(data?.annual?.net)],
    ...Object.entries(yieldLabels).map(([key,label]) => ["수익률 · " + label, percent(data?.yields?.[key])]),
    [net ? "순 매각차익" : "매각차익 (비용·세금 전)", amount(net ? sale.net_profit : sale?.gross_profit)]
  ];
  const strip = $("summary-strip");
  strip.hidden = !data || Boolean(data.error);
  strip.replaceChildren(...summary.map(([label, value]) => {
    const item = node("div");
    item.append(node("dt", label), node("dd", value, "assumed"));
    return item;
  }));
  if (!data) clearForm();
  renderTrade(data?.trade_comparison);
  renderDistrict(data?.district);
  renderPermitting(data?.error ? null : data);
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
$("reset").onclick = () => {
  const save = selected !== null && JSON.stringify(property) !== JSON.stringify(baseline.property);
  install(baseline.property, baseline.preset, baseline, {save});
};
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
    if (addressKey(address) !== addressKey(property.site.address)) {
      selected = null;
      preset = "";
      delete property.meta.project_key;
      delete property.meta.scenario;
      delete property.land_registry;
      delete property.registry;
      status("registry-status", "");
    }
    if (property.meta.project_name === property.site.address) property.meta.project_name = "";
    if (property.site.source) {
      property.site = {address, parcels:property.site.parcels.filter(parcel => parcel.source === "수기")};
      property.building = {floors:[]};
    }
    const sources = property.references?.assumption_sources;
    delete property.references;
    for (const path of ["meta.asset_type", "meta.scheme"]) {
      if (sources?.[path] === "수기") setAssumption(property, path, assumptionValue(property, path), "수기");
    }
    result = null;
    property.site.address = address;
    property.meta.project_name = projectName(property);
    for (const parcel of property.site.parcels) {
      if (parcel.source === "수기") parcel.lot = lotFromAddress(address);
    }
    baseline = copy({property, preset});
  });
  showSaved();
  renderComparison();
  renderVariables();
  renderAnalysis(null);
};
$("assets").onchange = event => {
  edit(() => {
    const asset = event.target.value;
    const oldAsset = property.meta.asset_type;
    const switchingKind = (asset === "hotel") !== (oldAsset === "hotel");
    if (switchingKind) property.operation.revenue = initialRevenue(asset);
    const ledger = property.references?.ledger_estimates;
    if (ledger && property.operation.revenue.kind !== "sale") {
      const sources = property.references.assumption_sources;
      if (switchingKind) {
        for (const path of Object.keys(sources)) {
          if (path.startsWith("operation.revenue.")) delete sources[path];
        }
      }
      for (const [field, value] of Object.entries(ledger.operations[asset])) {
        const path = field === "expense_rate" ? "operation.expense_rate" : "operation.revenue." + field;
        if (sources[path] !== "수기" && (field !== "expense_rate" || property.operation.monthly_expense == null)) {
          setAssumption(property, path, value, ledger.source);
        }
      }
    }
    setAssumption(property, "meta.asset_type", asset, "수기");
    if (switchingKind && ledger?.hotel_conversion) {
      updateConstructionDefaults();
      $("scheme").value = property.meta.scheme;
    }
  });
  renderVariables();
};
$("assets").onclick = event => {
  if (!assetControls.includes(event.target) || event.target.value !== property.meta.asset_type ||
      property.references?.assumption_sources?.["meta.asset_type"] === "수기") return;
  edit(() => setAssumption(property, "meta.asset_type", event.target.value, "수기"));
};
$("scheme").onchange = () => {
  edit(() => setScheme($("scheme").value));
  renderVariables();
};
function updateConstructionDefaults(convertHold = true) {
  const ledger = property.references?.ledger_estimates;
  if (!ledger) return;
  const sources = property.references.assumption_sources;
  const put = (path, value) => {
    if (sources[path] !== "수기") setAssumption(property, path, value, ledger.source);
  };
  applyConstructionDefaults(property, put, sources["construction.area_m2"] === "수기" ||
    property.construction.area_pyeong != null, convertHold);
  if (ledger.values && (sources["exit.method"] === ledger.source || !property.exit?.method)) {
    property.exit ??= {};
    applyExitDefaults(property, put, false);
  }
}
function setScheme(scheme) {
  setAssumption(property, "meta.scheme", scheme, "수기");
  $("scheme").value = scheme;
  updateConstructionDefaults(false);
  const construction = property.construction;
  if (scheme === "remodel" && construction.cost_per_pyeong && construction.area_m2 == null && construction.area_pyeong == null) {
    construction.area_m2 = floorArea();
  }
}
$("add-scenario").onclick = () => {
  if (!$("address").value.trim()) {
    status("register-status", "주소를 입력해 주세요.", true);
    $("address").focus();
    return;
  }
  const source = copy(property);
  const sourceRecord = records.find(record => record.id === selected);
  const key = sourceRecord?.property.meta.project_key || "project-" + newId();
  source.meta.project_key = key;
  const group = records.filter(record => record.property.meta.project_key === key);
  const labels = new Set(group.map(record => record.property.meta.scenario));
  const nextLabel = () => {
    let index = 1;
    while (labels.has(index + "안")) index++;
    const label = index + "안";
    labels.add(label);
    return label;
  };
  source.meta.scenario = sourceRecord?.property.meta.scenario || nextLabel();
  labels.add(source.meta.scenario);
  const clone = copy(source);
  clone.meta.scenario = nextLabel();
  const added = projectRecord(clone);
  let next = records;
  if (!sourceRecord) {
    next = [projectRecord(source, undefined, preset), ...records];
  } else if (!sourceRecord.property.meta.project_key || !sourceRecord.property.meta.scenario) {
    const updated = copy(sourceRecord);
    updated.property.meta.project_key = key;
    updated.property.meta.scenario = source.meta.scenario;
    if (updated.baseline) Object.assign(updated.baseline.property.meta, {project_key:key, scenario:source.meta.scenario});
    next = records.map(record => record.id === updated.id ? updated : record);
  }
  if (!persist([...next, added])) return;
  selected = added.id;
  install(clone);
  showSaved();
  status("register-status", clone.meta.scenario + "을 저장했습니다.");
};
$("registry-file").onchange = async () => {
  const control = $("registry-file");
  const file = control.files[0];
  control.value = "";
  if (!file) return;
  if (file.size > 20 * 1024 * 1024) {
    status("registry-status", "등기부 PDF는 20MB 이하여야 합니다.", true);
    return;
  }
  const version = loadVersion;
  control.disabled = true;
  status("registry-status", "등기부 PDF에서 장부 항목을 읽는 중입니다.");
  try {
    const summary = await request("/api/registry", {
      method:"POST", headers:{"Content-Type":"application/pdf"}, body:file
    });
    if (version !== loadVersion) return;
    edit(() => property.registry = summary);
    status("registry-status", "등기부 요약을 물건에 반영했습니다.");
  } catch (error) {
    if (version === loadVersion) reportError("registry-status", error);
  } finally {
    if ($("registry-status").textContent === "등기부 PDF에서 장부 항목을 읽는 중입니다.") {
      status("registry-status", "물건 정보가 바뀌었습니다. 등기부 PDF를 다시 선택해 주세요.", true);
    }
    control.disabled = false;
  }
};
$("registry-remove").onclick = () => {
  edit(() => {
    delete property.land_registry;
    delete property.registry;
  });
  status("registry-status", "등기부 요약을 삭제했습니다.");
};
$("import-xls").onclick = () => $("xls-file").click();
$("xls-file").onchange = async () => {
  const file = $("xls-file").files[0];
  $("xls-file").value = "";
  if (!file) return;
  if (file.size > 20 * 1024 * 1024) {
    status("register-status", "자료표 엑셀은 20MB 이하여야 합니다.", true);
    return;
  }
  $("import-xls").disabled = true;
  status("register-status", "엑셀 자료표를 불러오는 중입니다.");
  const version = loadVersion;
  try {
    const items = await request("/api/import-xls", {method:"POST", body:file});
    if (!items.length) return;
    await Promise.all([
      new Promise(resolve => setTimeout(resolve, 1000)),
      ...items.map(data => post("/api/analyze", data))
    ]);
    const remaining = [...records];
    const imported = items.map((data, index) => {
      data.meta.scenario ||= (index + 1) + "안";
      const existing = matchingRecord(data, remaining);
      if (existing) remaining.splice(remaining.indexOf(existing), 1);
      return projectRecord(data, existing?.id);
    });
    const key = records.find(record => record.id === imported[0].id)?.property.meta.project_key
      || "project-" + newId();
    for (const record of imported) record.property.meta.project_key = key;
    if (!persist([...imported, ...remaining])) return;
    const openImported = version === loadVersion;
    if (openImported) {
      selected = imported[0].id;
      install(imported[0].property);
    } else {
      renderComparison();
    }
    showSaved();
    status("register-status", imported.length + "개 안을 저장했습니다.");
    if (openImported) status("save-status", "저장됨");
  } catch (error) {
    reportError("register-status", error);
  } finally {
    $("import-xls").disabled = false;
  }
};
async function loadPreset(choice) {
  const version = ++loadVersion;
  status("register-status", "예시 물건을 불러오는 중입니다.");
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
  $("map-show-properties").checked = true;
  navigateStudio("map");
  $("map-menu").focus();
  nationwideMap?.refreshProperties();
};
$("autofill").onclick = () => autofill();
async function autofill() {
  const address = $("address").value.trim();
  if (!address) {
    status("register-status", "주소를 입력해 주세요.", true);
    $("address").focus();
    return;
  }
  activateTab($("business-tab"));
  const version = ++loadVersion;
  $("autofill").disabled = true;
  status("register-status", "공공데이터를 조회하는 중입니다.");
  try {
    const payload = {address, asset_type:property.meta.asset_type, scheme:$("scheme").value};
    if (addressKey(address) === addressKey(property.site.address) && property.registry && !Object.hasOwn(property.registry, "viewed_at")) payload.registry = property.registry;
    const found = await post("/api/autofill", payload);
    if (version !== loadVersion) return;
    found.meta = {...property.meta, ...found.meta, project_name:projectName(property, address)};
    const previousAddress = baseline?.property.site.address ?? property.site.address;
    if (address !== previousAddress || found.site.address !== previousAddress) {
      delete found.meta.project_key;
      delete found.meta.scenario;
      selected = null;
      preset = "";
    }
    const hasParcels = found.site.parcels.length > 0;
    const sameAddress = addressKey(property.site.address) === addressKey(found.site.address);
    if (sameAddress && !hasParcels) found.site.parcels = property.site.parcels;
    if (sameAddress && !found.building.floors.length) found.building.floors = property.building.floors;
    const data = {...property, ...found, operation:property.operation, acquisition:property.acquisition};
    const preserve = sameAddress && Boolean(selected || preset || property.references?.ledger_estimates);
    applyLedgerDefaults(data, property, preserve, sameAddress);
    if (!found.registry) delete data.registry;
    if (!found.land_registry) delete data.land_registry;
    install(data, preset, null, {save:autosave || !preset || selected !== null});
    showSaved();
    status("register-status", hasParcels
      ? "공공데이터를 불러왔습니다." : "조회한 자료에 토지 면적이 없습니다. 직접 입력해 주세요.");
  } catch (error) {
    if (version === loadVersion) reportError("register-status", error);
  } finally {
    $("autofill").disabled = false;
  }
}
if ($("send-case")) $("send-case").onclick = async () => {
  const control = $("send-case");
  control.disabled = true;
  status("register-status", "운영자 콘솔에 저장하는 중입니다.");
  const version = revision;
  const comparison = comparisonTask;
  try {
    await comparison;
    if (version !== revision || comparison !== comparisonTask) {
      throw new Error("물건 입력이 바뀌었습니다. 현재 화면에서 다시 보내 주세요.");
    }
    const data = await post("/api/admin/cases", {property, comparison: comparisonRows});
    window.location.assign(data.url);
  } catch (error) {
    reportError("register-status", error);
    control.disabled = false;
  }
};
if ($("pdf")) $("pdf").onclick = async () => {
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
function openEntryLink() {
  const params = new URLSearchParams(window.location.search);
  const home = params.get("home") || "";
  if (home.length <= 200 && /^https:\/\/townin\.net(?:[/?#]|$)/.test(home)) {
    $("happybd-home").href = home;
  }
  if (params.get("start") !== "register" || $("analysis-view").hidden) return;

  const address = $("address");
  const asset = assetControls.find(control => control.value === params.get("asset"));
  if (asset) {
    asset.checked = true;
    $("assets").onchange({target:asset});
  }
  address.value = Array.from((params.get("address") || "").trim()).slice(0, 200).join("");
  address.focus({preventScroll:true});
  address.classList.add("register-highlight");
  window.setTimeout(() => address.classList.remove("register-highlight"), 2000);
  if (!window.matchMedia("(min-width: 1024px)").matches) {
    $("registration").scrollIntoView({block:"start"});
  }
  if (address.value) return autofill();
}
install(blankProperty());
nationwideMap = typeof createNationwideMap === "function" ? createNationwideMap() : null;
showSaved();
initializeStudioView();
openEntryLink();
</script>
</body>
</html>
"""
