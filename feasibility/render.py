"""Render a printable Korean property report."""

import base64
import html
import json
import mimetypes
import re
from collections import Counter
from types import SimpleNamespace

from .calc import M2_PER_PYEONG, _revenue_rows, calculate, trade_comparison
from .checks import _normalized_lot, address_lot, check, source_mismatch_message
from .registry import owner_display, restriction_label

ASSETS = {"hotel": "숙박", "office": "오피스", "retail": "상가", "residential": "주거", "other": "기타"}
SCHEMES = {"develop": "신축개발", "remodel": "리모델링", "hold": "매입보유"}
FACT_SOURCES = {"공공", "공공데이터", "public", "등기부", "법령"}
ADDRESS_SOURCE = {"kind": "주소확정", "source": "입력 주소"}
METADATA = "문서정보"
CSS = """
@page { size: A4 portrait; margin: 5mm 7mm; }
* { box-sizing: border-box; }
body { --teal:#277b89; --tint:#e4f1f3; color:#132c32; font:9.5px/1.13
  "Apple SD Gothic Neo","Noto Sans KR",sans-serif; margin:0 auto; max-width:196mm; }
h1 { text-align:center; margin:0 0 4px; font-size:19px; }
h2 { font-size:10px; margin:0; padding:2px 4px; background:var(--teal); color:white; }
section { border:2px solid var(--teal); min-width:0; }
section p { margin:3px 4px; }
table { width:100%; border-collapse:collapse; }
th,td { border:1px solid var(--teal); text-align:left; padding:0.5px 3px; vertical-align:middle; }
th { background:var(--tint); }
.got { font-weight:700; color:#102a30; }
.not-got { font-weight:400; color:#9aa6a9; }
.legend { font-size:8px; margin:0 0 3px; }
.header td { font-weight:400; color:#000; }
.grid { display:grid; grid-template-columns:minmax(0, 61fr) minmax(0, 39fr); }
.finance { grid-template-columns:repeat(2,minmax(0,1fr)); }
.header { grid-template-columns:minmax(0, 68fr) minmax(0, 32fr); }
.header th { width:29%; }
.media-stack { display:flex; flex-direction:column; min-width:0; }
.media-stack section { display:flex; flex:1; flex-direction:column; }
.media-stack .purchase { flex:0 0 auto; }
.trade-market { border:0; }
.trade-market h2 { background:var(--tint); color:#132c32; }
.registry-help { color:#9aa6a9; font-size:8px; }
.media { position:relative; min-height:106px; flex:1; display:grid; place-items:center;
  background:#eef6f7; overflow:hidden; }
.media img, #map { position:absolute; inset:0; width:100%; height:100%; }
.media img { object-fit:contain; }
.maplibregl-ctrl-attrib { font-size:7px; }
.alert { padding:4px 6px; border-left:4px solid; overflow-wrap:anywhere; break-inside:avoid; }
.alert.error { border-color:#a41821; color:#84141c; }
.alert.warn { border-color:#bd5b00; color:#763800; }
@media screen { body { padding:8px; } .checks { margin-top:12px; } }
@media print {
  * { print-color-adjust:exact; -webkit-print-color-adjust:exact; }
  h2 { break-after:avoid; }
  .yields { break-inside:avoid; }
  .checks { break-before:page; }
}
"""


def _plain(value):
    return html.escape(str(value), quote=True)


def _num(value, unit="", digits=0, missing="미확보"):
    return missing if value is None else f"{value:,.{digits}f}{unit}"


def _money(value, scale=100_000_000, unit="억 원", digits=1, missing="미확보"):
    return _num(None if value is None else value / scale, unit, digits, missing)


def _source_kind(source):
    if isinstance(source, dict):
        return str(source.get("kind") or ("공공" if source.get("source") or source.get("fetched_at") else "수기"))
    return source


def _is_got(source):
    kind = _source_kind(source)
    if kind in ("주소확정", "got"):
        return True
    if isinstance(source, dict):
        return kind in FACT_SOURCES and source.get("status") == "ok"
    return False


def _calculated(*sources, detail=None):
    kind = "got" if sources and all(_is_got(source) for source in sources) else "not-got"
    return {"kind": kind, "source": detail}


FINANCIAL_CALC = _calculated()


def _common_source(*sources):
    return sources[0] if sources and all(_is_got(source) for source in sources) else "수기"


def _cell(value, source="수기"):
    detail = ""
    if isinstance(source, dict):
        detail = " · ".join(str(source[key]) for key in ("source", "fetched_at", "note") if source.get(key))
        if (value is None or value == "미확보") and source.get("reason"):
            value = f'미확보({source["reason"]})'
    kind = _source_kind(source)
    if kind == "등기부" and not detail:
        detail = kind
    tooltip = f' title="{_plain(detail)}"' if detail else ""
    if kind == METADATA:
        value = _plain(value or "미확보(문서 정보 없음)")
        return f'<span{tooltip}>{value}</span>' if tooltip else value
    if isinstance(value, str):
        missing_text = ("미확보", "미반영", "미산출", "등기부 미첨부", "추출 항목 없음",
                        "좌표 미확보", "사진 미확보", "사진 파일 미확보")
        missing = (value in missing_text or value.startswith(("미확보(", "일부 미확보("))
                   or "산출 불가" in value or "순액 미산출" in value)
    else:
        missing = value is None
    if missing or value == "":
        reasons = {None: "입력값 없음", "": "입력값 없음", "미확보": "입력값 없음",
                   "미반영": "입력값 없음", "미산출": "산출값 없음", "등기부 미첨부": "등기부 미첨부",
                   "추출 항목 없음": "추출 항목 없음", "좌표 미확보": "좌표 미확보",
                   "사진 미확보": "사진 미첨부", "사진 파일 미확보": "사진 파일 미확보"}
        if value in reasons:
            value = f"미확보({reasons[value]})"
        elif not value.startswith(("미확보(", "일부 미확보(")):
            value = f"미확보({value})"
        return f'<span class="not-got"{tooltip}>{_plain(value)}</span>'
    category = "got" if _is_got(source) else "not-got"
    return f'<span class="{category}"{tooltip}>{_plain(value)}</span>'


def _field_source(source, field):
    if isinstance(source, dict):
        return source.get(field, source if source.get("kind") or source.get("fetched_at") else None)
    return source


def _parcel_source(parcel, field):
    return _field_source(parcel.source, field)


def _lot_source(address, parcel):
    source = _parcel_source(parcel, "lot")
    if _is_got(source):
        return source
    return ADDRESS_SOURCE if address_lot(address) == _normalized_lot(parcel.lot) else source


def _address_source(site):
    source = _field_source(site.source, "address")
    return source if _is_got(source) else ADDRESS_SOURCE


def _registry_source(registry):
    return {"kind": "등기부", "source": registry.get("source") or "등기부(첨부 PDF)", "status": registry.get("status")}


def _registry_report(registry, purchase):
    if not registry:
        body = (f"<p>{_cell('등기부 미첨부')}</p>"
                '<p class="registry-help">첨부 시: 소유자·취득일·직전 거래가액·근저당 합계·권리 제한</p>')
        return _section("등기부 권리 요약", body)
    if registry.get("status") != "ok":
        reason = registry.get("reason") or "등기부 항목 미확보"
        return _section("등기부 권리 요약", f'<p>{_cell(None, {"reason": reason})}</p>')

    source = _registry_source(registry)
    summary = registry["summary"]
    sections = registry.get("sections_read", ())
    title = registry.get("title", {})
    rows = []
    if title:
        area = title.get("area_m2", title.get("total_area_m2"))
        title_items = (title.get("address") or title.get("lot"), title.get("land_category"),
                       _num(area, "㎡", 1) if area is not None else None)
        rows.append(("등기부 표제부", " · ".join(filter(None, title_items)), source))
    owner = owner_display(summary["current_owner"], True)
    ownership = " · ".join(filter(None, (owner, summary["acquired_date"], summary["acquired_cause"])))
    rows.append(("현 소유자 · 취득일 · 취득원인", ownership or "미확보(소유권 정보 없음)", source))

    last_price = summary["last_trade_price"]
    rows.append(("직전 매매 거래가액(등기부)", _money(last_price, missing="미확보(기재된 거래가액 없음)"), source))
    if last_price and purchase is not None:
        rows.append(("매입가", f'매입가 = 직전 거래가액의 {_num(purchase / last_price, "배", 2)}', FINANCIAL_CALC))
    mortgages = summary["live_mortgages"]
    total = summary["live_mortgage_total"]
    complete_total = all(item["max_claim"] is not None for item in mortgages)
    mortgage_text = f'{len(mortgages)}건 · 채권최고액 합계 {_money(total)}'
    if not complete_total:
        mortgage_text += " (확인된 금액)"
    rows.append(("살아있는 근저당", mortgage_text if "eul" in sections else "미확보(을구 없음)", source))
    if purchase and "eul" in sections and complete_total:
        rows.append(("근저당 비율", f'매입가 대비 {_num(total / purchase * 100, "%", 1)}', FINANCIAL_CALC))
    restrictions = " · ".join(map(restriction_label, summary["restrictions"]))
    if not restrictions:
        restrictions = "없음" if {"gap", "eul"}.issubset(sections) else "미확보(갑구·을구 확인 필요)"
    rows.append(("권리 제한", restrictions, source))
    return _section("등기부 권리 요약", _rows(rows))


def _value_row(label, *values):
    cells = " / ".join(_cell(value, source) for value, source in values)
    return f"<tr><th>{_plain(label)}</th><td>{cells}</td></tr>"


def _rows(items, *extra_rows):
    return "<table>" + "".join(_value_row(label, (value, source)) for label, value, source in items) + "".join(extra_rows) + "</table>"


def _section(title, body, css_class=""):
    return f'<section class="{css_class}"><h2>{title}</h2>{body}</section>'


def _grid(*sections, style=""):
    return f'<div class="grid {style}">' + "".join(sections) + "</div>"


def _table(headers, rows, *, row_headers=False):
    head = "".join(f"<th scope='col'>{_plain(label)}</th>" for label in headers)
    body = "".join("<tr>" + "".join(
        f"<th scope='row'>{_plain(value)}</th>" if row_headers and index == 0 else f"<td>{_cell(value, source)}</td>"
        for index, (value, source) in enumerate(row))
                   + "</tr>" for row in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _area(areas, key):
    return _area_pair(areas[key + "_m2"])


def _area_pair(area):
    return f'{_num(area, "㎡", 1)} / {_num(area / M2_PER_PYEONG, "평", 2)}'


def _unit_price(value, unit="/평"):
    return _money(value, 10_000, f"만 원{unit}", 0)


def _purchase_prices(price, areas):
    return f'토지평당 {_unit_price(price / areas["land_pyeong"])} · 건물평당 ' + _unit_price(
        price / areas["total_pyeong"] if areas["total_pyeong"] else None)


def _paired(label, left, right):
    pairs = [(value, source) for value, source in (left, right) if value not in (None, "미확보")]
    if not pairs:
        return label, None, left[1] or right[1]
    source = _common_source(*(source for _, source in pairs))
    return label, " / ".join(value or "미확보" for value, _ in (left, right)), source


def _far_limit_row(site):
    return _value_row("용적률 기준 / 허용",
                      (_num(site.far_base_pct, "%"), site.source.get("far_base_pct")),
                      (_num(site.far_limit_pct, "%"), site.source.get("far_limit_pct")))


def _site(prop, result):
    site, areas = prop.site, result["areas"]
    price = result["costs"]["purchase"]
    parcels = _table(("필지", "지목", "면적 (㎡)", "면적 (평)"), (
        ((parcel.lot, _lot_source(site.address, parcel)), (parcel.land_category, _parcel_source(parcel, "land_category")),
         (_num(parcel.area_m2, digits=1), _parcel_source(parcel, "area_m2")),
         (_num(parcel.area_m2 / M2_PER_PYEONG, digits=2), _calculated(_parcel_source(parcel, "area_m2"))))
        for parcel in site.parcels
    ))
    facts = [
        ("토지 면적 합계", _area(areas, "land"), _calculated(*(_parcel_source(p, "area_m2") for p in site.parcels))),
        ("건축물개요 · 매매가", _money(price), "수기"),
        ("매매 평당가", _purchase_prices(price, areas), FINANCIAL_CALC),
        ("용도지역", site.zoning, site.source.get("zoning")),
        ("지구단위계획", site.district_plan, site.source.get("district_plan")),
        ("건폐율 한도", _num(site.coverage_limit_pct, "%"), site.source.get("coverage_limit_pct")),
        _paired("높이 기준 / 최고", (_num(site.height_base_m, "m"), site.source.get("height_base_m")),
                (_num(site.height_limit_m, "m"), site.source.get("height_limit_m"))),
    ]
    if site.districts:
        facts.append(("지구", site.districts, site.source.get("districts")))
    if site.pnu:
        facts.append(("필지고유번호 (PNU)", site.pnu, site.source.get("pnu")))
    registry = _registry_report(prop.registry_summary, price)
    return _section("토지/건물 현황", parcels + _rows(facts, _far_limit_row(site))
                    + registry + _building(prop, areas) + _official_prices(site))


def _official_prices(site):
    rows = []
    for parcel in site.parcels:
        rate = parcel.official_price_per_m2
        total = None if rate is None else rate * parcel.area_m2
        rate_source = _parcel_source(parcel, "official_price_per_m2")
        total_source = _calculated(rate_source, _parcel_source(parcel, "area_m2"))
        rows.append(((parcel.lot, _lot_source(site.address, parcel)),
                     (_unit_price(rate, "/㎡"), rate_source),
                     (_unit_price(None if rate is None else rate * M2_PER_PYEONG), _calculated(rate_source)),
                     (_money(total), total_source), (_money(None if total is None else total * 2), total_source)))
    return _section("공시지가", _table(("필지", "㎡당", "평당", "×1.0 금액", "×2.0 금액"), rows))


def _approval_date(value):
    if value and re.fullmatch(r"\d{8}", value):
        return f"{value[:4]}-{value[4:6]}-{value[6:]}"
    return value


def _existing_building_rows(references):
    existing = references.get("existing_building")
    if not existing:
        return []
    date = _approval_date(existing.get("approval_date"))
    summary = [f"{date} 사용승인" if date else None, existing.get("main_use")]
    above, below = existing.get("above_floors"), existing.get("below_floors")
    levels = [f"{label}{count}" for label, count in (("지상", above), ("지하", below)) if count is not None]
    if levels:
        summary.append("/".join(levels))
    elif existing.get("floor_count") is not None:
        summary.append(f'{existing["floor_count"]}층')
    if existing.get("total_area_m2") is not None:
        summary.append(_num(existing["total_area_m2"], "㎡"))
    return [("기존 건물(건축물대장)", " · ".join(filter(None, summary)), existing.get("source"))]


def _building(prop, areas):
    b = prop.building
    all_floor_areas = [_field_source(floor.source, "area_m2") for floor in b.floors]
    floor_levels = [_field_source(floor.source, "level") for floor in b.floors]
    above_areas = [source for floor, source in zip(b.floors, all_floor_areas) if floor.level == "above"]
    below_areas = [source for floor, source in zip(b.floors, all_floor_areas) if floor.level == "below"]
    area_rows = [
        ("연면적", _area(areas, "total"), _calculated(*all_floor_areas)),
        ("지상 면적", _area(areas, "above"), _calculated(*floor_levels, *above_areas)),
        ("지하 면적", _area(areas, "below"), _calculated(*floor_levels, *below_areas)),
    ]
    floor_rows = []
    for floor, area_source in zip(b.floors, all_floor_areas):
        count = floor.rooms if floor.rooms is not None else floor.units
        use = floor.use if count is None else f"{floor.use} · {count}실"
        use_source = _field_source(floor.source, "use")
        if count is not None:
            use_source = _common_source(use_source, _field_source(floor.source, "rooms" if floor.rooms is not None else "units"))
        floor_rows.append(((floor.name, _field_source(floor.source, "name")), (_num(floor.area_m2, digits=1), area_source),
                           (_num(floor.area_m2 / M2_PER_PYEONG, digits=2), _calculated(area_source)),
                           (use, use_source)))
    levels = {level: sum(floor.level == level for floor in b.floors) for level in ("above", "below")}
    land_areas = [_parcel_source(parcel, "area_m2") for parcel in prop.site.parcels]
    direct_footprint = _field_source(b.source, "footprint_m2")
    footprint_inputs = [*floor_levels, *above_areas] if areas["coverage_estimated"] else [direct_footprint]
    estimate = "최대 지상층 면적으로 추정" if areas["coverage_estimated"] else None
    facts = [
        *_existing_building_rows(prop.references),
        ("건폐율", _num(areas["coverage_pct"], "%", 2), _calculated(*land_areas, *footprint_inputs, detail=estimate)),
        ("용적률", _num(areas["far_pct"], "%", 2), _calculated(*land_areas, *floor_levels, *above_areas)),
        ("건축면적", _area(areas, "footprint"),
         _calculated(*footprint_inputs, detail=estimate) if areas["coverage_estimated"] else direct_footprint),
        ("객실 / 호실", f'{areas["floor_rooms"]}실 / {areas["floor_units"]}실',
         _calculated(*(_field_source(floor.source, field) for floor in b.floors for field in ("rooms", "units")))),
        ("주용도", b.main_use or ASSETS[prop.meta.asset_type], b.source.get("main_use") if b.main_use else "수기"),
        ("층수", f'지하 {levels["below"]}층 / 지상 {levels["above"]}층', _calculated(*floor_levels)),
        _paired("주차 / 승강기", (_num(b.parking, "대"), b.source.get("parking")),
                (_num(b.elevators, "대"), b.source.get("elevators"))),
        ("사용승인일", _approval_date(b.approval_date), b.source.get("approval_date")),
    ]
    for key, label, unit in (("total_area_m2", "대장 연면적", "㎡"), ("coverage_pct", "대장 건폐율", "%"),
                             ("far_pct", "대장 용적률", "%"), ("above_floors", "대장 지상층수", "층"),
                             ("below_floors", "대장 지하층수", "층")):
        if getattr(b, key) is not None:
            facts.append((label, _num(getattr(b, key), unit, 2 if unit != "층" else 0), b.source.get(key)))
    return _rows(area_rows) + _table(("층", "㎡", "평", "용도"), floor_rows) + _rows(facts)


def _trade_market(prop, result):
    reference = prop.references.get("trade_prices") or {}
    exit_result = (result or {}).get("exit") or {}
    summary = trade_comparison(
        reference, prop.meta.asset_type, prop.site.parcel_address or prop.site.address,
        purchase_price=prop.acquisition.price,
        land_pyeong=(result or {}).get("areas", {}).get("land_pyeong"),
        exit_unit_price=exit_result.get("land_price_per_pyeong"),
    )
    source = {"kind": "공공", **{key: reference.get(key) for key in ("source", "fetched_at", "status")}}
    if "reason" in summary:
        return _section("주변 실거래 시세(토지평당가)",
                        f'<p>{_cell(None, {**source, "reason": summary["reason"]})}</p>', "trade-market")

    start, end = summary["period"]
    period = start if start == end else f"{start}~{end}"
    center, lower, upper = (_num(summary[key] / 10_000) for key in ("median", "q1", "q3"))
    examples = " / ".join(
        f'{trade["date"]} · {_money(trade["amount"])} · {_unit_price(trade["unit_price"])}'
        for trade in summary["same_use"]
    )
    rows = [
        ("거래 표본", f'건물 통째 거래 {summary["count"]:,}건 · {period}', source),
        ("중앙값 / 하위25%~상위25%", f"{center} / {lower}~{upper}만 원/평", source),
        ("같은 용도 사례", examples or "미확보(같은 용도 거래 없음)", source),
        ("매입가 토지평당가 대비 중앙값", _num(summary["purchase_ratio"], "배", 2, "미확보(매입 평당가 없음)"),
         FINANCIAL_CALC),
        ("매각 토지평당가 대비 중앙값", _num(summary["exit_ratio"], "배", 2, "미확보(매각 평당가 없음)"),
         FINANCIAL_CALC),
    ]
    return _section("주변 실거래 시세(토지평당가)", _rows(rows), "trade-market")


def _media_parts(site, input_dir, *, print_map=False, zoom=16):
    scripts = ""
    map_body = "좌표 미확보"
    has_coordinates = (type(site.latitude) in (int, float) and -90 <= site.latitude <= 90
                       and type(site.longitude) in (int, float) and -180 <= site.longitude <= 180)
    if has_coordinates:
        map_body = '<div id="map" data-state="loading">지도 불러오는 중</div>'
        center = json.dumps([site.longitude, site.latitude])
        options = ", preserveDrawingBuffer: true" if print_map else ""
        ready = """
      requestAnimationFrame(() => requestAnimationFrame(() => {
        const canvas = map.getCanvas();
        const image = document.createElement('img');
        image.className = 'print-map-image';
        image.alt = '';
        image.onload = () => {
          element.dataset.snapshot = '1';
          document.documentElement.dataset.mapReady = '1';
        };
        image.onerror = () => { document.documentElement.dataset.mapReady = '1'; };
        canvas.before(image);
        try { image.src = canvas.toDataURL('image/png'); }
        catch { document.documentElement.dataset.mapReady = '1'; }
      }));
    """ if print_map else ""
        scripts = f"""
<link rel="stylesheet" href="https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.css">
<script>
function failPropertyMap() {{
  const element = document.getElementById('map');
  if (element.dataset.state === 'loading') {{
    element.textContent = '지도 로딩 실패';
    element.dataset.state = 'failed';
  }}
}}
function drawPropertyMap() {{
  const element = document.getElementById('map');
  if (element.dataset.state !== 'loading') return;
  try {{
    element.textContent = '';
    const map = new maplibregl.Map({{container: element, center: {center}, zoom: {zoom},
      style: 'https://tiles.openfreemap.org/styles/liberty', interactive: false{options}}});
    new maplibregl.Marker().setLngLat({center}).addTo(map);
    map.once('idle', () => {{ element.dataset.state = 'ready';{ready} }});
  }} catch {{ failPropertyMap(); }}
}}
</script>
<script async src="https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.js"
 onload="drawPropertyMap()" onerror="failPropertyMap()"></script>"""
    photo = "사진 미확보"
    if site.photo:
        path = input_dir / site.photo
        mime, _ = mimetypes.guess_type(path.name)
        if mime in {"image/png", "image/jpeg", "image/webp", "image/gif", "image/avif"}:
            try:
                encoded = base64.b64encode(path.read_bytes()).decode("ascii")
                photo = f'<img src="data:{mime};base64,{encoded}" alt="물건 사진">'
            except OSError:
                photo = "사진 파일 미확보"
    map_source = _cell("좌표", _common_source(site.source.get("latitude"), site.source.get("longitude"))) if has_coordinates else ""
    if not has_coordinates:
        source = site.source.get("latitude")
        map_body = _cell(None if source else map_body, source)
    has_photo = photo.startswith("<img")
    photo_source = _cell("입력 사진", site.source.get("photo")) if has_photo else ""
    if not has_photo:
        photo = _cell(photo)
    return map_body, map_source, photo, photo_source, scripts


def _media(prop, result=None):
    site = prop.site
    map_body, map_source, photo, photo_source, scripts = _media_parts(site, prop.input_dir)
    purchase_rows = _rows([
        ("매입 대상", site.address, _address_source(site)),
        ("매입가", _money(prop.acquisition.price), "수기"),
    ])
    purchase = _section("부동산 매입현황", purchase_rows + _trade_market(prop, result), "purchase")
    return ('<aside class="media-stack">' + purchase
            + _section("지도", f'<div class="media">{map_body}</div>{map_source}')
            + _section("사진", f'<div class="media">{photo}</div>{photo_source}') + "</aside>"), scripts


def _finance(prop, result):
    costs = result["costs"]
    land = result["areas"]["land_pyeong"]
    cost_rows = [
        ("부동산금액 · 매입가", _money(costs["purchase"]), "수기"),
        ("토지평 / 평당가", f'{_num(land, "평", 2)} / {_unit_price(costs["purchase"] / land)}', FINANCIAL_CALC),
        ("취득세", f'{prop.acquisition.tax_rate:.1%} · {_money(costs["acquisition_tax"])}', FINANCIAL_CALC),
        ("공사면적 / 평당 공사비", f'{_num(costs["construction_area_pyeong"], "평", 2)} / '
         f'{_unit_price(prop.construction.cost_per_pyeong)}', FINANCIAL_CALC),
    ]
    for key, label in (("construction", "건축공사비"),
                       ("other", "기타 매입비용"), ("design", "설계비"), ("supervision", "감리비"),
                       ("contingency", "예비비"), ("total", "총 사업비")):
        if costs[key] or key in ("construction", "total"):
            cost_rows.append((label, _money(costs[key]), "수기" if key == "other" else FINANCIAL_CALC))
    funding = result["financing"]
    funding_items = [(loan["name"], loan["amount"]) for loan in funding["tranches"]]
    funding_items.extend((label, funding[key]) for key, label in
                         (("equity", "자기자본"), ("total", "조달 합계")))
    funding_rows = (
        ((label, None),
         (_num(amount / funding["total"] * 100 if funding["total"] else None, "%", 1), FINANCIAL_CALC),
         (_money(amount), FINANCIAL_CALC))
        for label, amount in funding_items
    )
    return _grid(_section("사업비", _rows(cost_rows)),
                 _section("자금조달", _table(("항목", "조달 비율", "금액"), funding_rows, row_headers=True)), style="finance")


def _monthly_annual(label, monthly, annual):
    return ((label, None), (_money(monthly, 10_000, "", 0), FINANCIAL_CALC),
            (_money(annual, unit=""), FINANCIAL_CALC))


def _operation(prop, result):
    details = []
    kinds = {"hotel": "호텔", "lease": "임대", "sale": "분양"}
    for row in result["revenue_rows"]:
        kind = row["kind"]
        if kind == "hotel":
            detail = (f'객실 {row["rooms"]:,}실 · 객단가 {_num(row["adr"], "원")} · '
                      f'가동률 {row["occupancy"]:.1%} · 월 {row["days"]}일')
        elif kind == "lease":
            detail = (f'임대면적 {_num(row["area_pyeong"], "평", 2)} · 평당 월임대료 '
                      f'{_num(row["monthly_rent_per_pyeong"], "원")} · 공실률 {row["vacancy"]:.1%} · '
                      f'월 관리비 수입 {_num(row["monthly_management_income"], "원")}')
        else:
            detail = (f'분양면적 {_num(row["area_pyeong"], "평", 2)} · 평당 분양가 '
                      f'{_num(row["price_per_pyeong"], "원")} · 분양률 {row["sale_rate"]:.1%}')
        details.append((f'{kinds[kind]} · {row["name"]}', detail, FINANCIAL_CALC))
        if "monthly_revenue" in row:
            monthly = row["monthly_revenue"]
            details.append(("월 / 연 매출", f'{_money(monthly, 10_000, "만 원", 0)} / {_money(monthly * 12)}', FINANCIAL_CALC))
    if result["lease"]:
        details.append(("임대 NOI (연)", _money(result["lease"]["noi"]), FINANCIAL_CALC))
    if result["sale"]:
        details.extend((label, _money(result["sale"][key]), FINANCIAL_CALC)
                       for key, label in (("revenue", "분양수입"), ("expense", "분양비용"), ("profit", "분양이익")))
    monthly, annual = result["monthly"], result["annual"]
    expense_rate = prop.operation.expense_rate
    if prop.operation.monthly_expense is not None:
        expense_rate = monthly["expense"] / monthly["revenue"] if monthly["revenue"] else None
    expense_label = f'운영비 ({_num(None if expense_rate is None else expense_rate * 100, "%", 1)})'
    summary = [_monthly_annual(label, monthly[key], annual[key]) for key, label in
               (("full_revenue", "정상 가동 매출"), ("revenue", "예상 매출"), ("expense", expense_label))]
    for loan in result["financing"]["tranches"]:
        interest = loan["monthly_interest"]
        summary.append(_monthly_annual(f'금융이자 · {loan["name"]} ({loan["interest_rate"]:.2%})',
                                       interest, interest * 12))
    summary.extend([
        _monthly_annual("금융이자 합계", monthly["interest"], annual["interest"]),
        _monthly_annual("총지출", monthly["expense"] + monthly["interest"], annual["expense"] + annual["interest"]),
        _monthly_annual("이자 후 순수익", monthly["net"], annual["net"]),
        _monthly_annual("이자 전 수익", monthly["before_interest"], annual["before_interest"]),
    ])
    return _section("예상 운영손익", _rows(details) + _table(("항목", "월 (만 원)", "연 (억 원)"), summary, row_headers=True))


YIELDS = {
    "before_interest_on_cost_pct": ("이자 전 / 사업비", "이자 전 수익률"),
    "after_interest_on_cost_pct": ("이자 후 / 사업비", "이자 후"),
    "after_interest_on_equity_pct": ("이자 후 / 자기자본", "자기자본"),
}


def _indicators(prop, result):
    rows = []
    inputs = [revenue for _, revenue in _revenue_rows(prop)]
    if result["hotel"]:
        hotel = result["hotel"]
        hotels = [revenue for revenue in inputs if revenue.kind == "hotel"]
        direct = hotels[0] if len(hotels) == 1 else None
        rows.extend([
            ("ADR", _num(direct.adr if direct else hotel["adr"], "원"),
             _field_source(direct.source, "adr") if direct else FINANCIAL_CALC),
            ("RevPAR", _num(hotel["revpar"], "원"), FINANCIAL_CALC),
        ])
        sources = [row for row in result["revenue_rows"] if row["kind"] == "hotel"]
        weight = sum(row["available_room_nights"] for row in sources)
        occupancy = sum(row["occupancy"] * row["available_room_nights"] for row in sources)
        occ = (direct.occupancy if direct else occupancy / weight) * 100 if weight else None
        rows.append(("OCC", _num(occ, "%", 1), _field_source(direct.source, "occupancy") if direct else FINANCIAL_CALC))
    if result["lease"]:
        lease = result["lease"]
        leases = [revenue for revenue in inputs if revenue.kind == "lease"]
        direct = leases[0] if len(leases) == 1 else None
        rows.extend([
            ("명목임대료", _num(lease["nominal_rent"], "원/평"),
             _field_source(direct.source, "monthly_rent_per_pyeong") if direct else FINANCIAL_CALC),
            ("실효임대료", _num(lease["effective_rent"], "원/평"), FINANCIAL_CALC),
        ])
        sources = [row for row in result["revenue_rows"] if row["kind"] == "lease"]
        area = sum(row["area_pyeong"] for row in sources)
        vacant = sum(row["vacancy"] * row["area_pyeong"] for row in sources)
        vacancy = (direct.vacancy if direct else vacant / area) * 100 if area else None
        rows.append(("공실률", _num(vacancy, "%", 1), _field_source(direct.source, "vacancy") if direct else FINANCIAL_CALC))
    return _section("운영 지표", _rows(rows)) if rows else ""


def _exit_report(prop, result):
    exit_result = result["exit"]
    labels = (("price", "매각가"), ("gross_profit", "총액 차익"), ("cost", "매각비용"),
              ("tax", "양도·법인세"), ("net_profit", "순액 차익"), ("debt_repayment", "대출 상환"),
              ("equity_recovery", "대출 상환 후 자기자본 회수액"))
    body = f"<p>{_cell('미확보(매각 입력값 없음)')}</p>"
    if exit_result is not None and exit_result.get("price_status"):
        body = _rows([("매각가", exit_result["price_status"], FINANCIAL_CALC),
                      ("매각 수익률 (이자 전 / 매각가)", "미산출", FINANCIAL_CALC)])
    elif exit_result is not None:
        net_status = exit_result["net_status"]
        rows = []
        for key, label in labels:
            value = _money(exit_result[key], missing="미반영")
            if net_status and key == "net_profit":
                value = net_status
            if net_status and key == "equity_recovery":
                value += " (입력된 비용·세금 기준)"
            source = "수기" if key == "price" and prop.exit.method == "price" else FINANCIAL_CALC
            rows.append((label, value, source))
        basis = prop.exit.basis or prop.declared.exit_basis
        for key, label in (("land", "토지평"), ("building", "건물평")):
            suffix = " (매각 기준)" if key == basis else ""
            rows.insert(1 if key == "land" else 2,
                        (f"{label} 평당가{suffix}", _unit_price(exit_result[f"{key}_price_per_pyeong"]), FINANCIAL_CALC))
        rows.append(("매각 수익률 (이자 전 / 매각가)", _num(exit_result["yield_pct"], "%", 1), FINANCIAL_CALC))
        body = _rows(rows)
    return '<aside>' + _section("예상 매각손익", body) + _indicators(prop, result) + "</aside>"


def _yield_footer(result):
    headers = tuple(label for label, _ in YIELDS.values())
    rates = tuple((_num(result["yields"][key], "%", 1), FINANCIAL_CALC) for key in YIELDS)
    return _section("수익률", _table(headers, [rates]), "yields")


EXIT_WARNING_LABELS = {
    "gross_profit": "총액 차익", "net_profit": "순액 차익", "cost": "매각비용",
    "tax": "세금", "debt_repayment": "대출 상환액", "equity_recovery": "자기자본 회수액",
}


def _warning_value(code, value):
    if code == "C11":
        return _warning_scalar(code, value)
    if isinstance(value, dict):
        return ", ".join(f"{_warning_label(key)} {_warning_scalar(code, item, key)}"
                         for key, item in value.items())
    if isinstance(value, list):
        return ", ".join(map(str, value))
    return _warning_scalar(code, value)


def _warning_label(key):
    if key in YIELDS:
        return YIELDS[key][1]
    return EXIT_WARNING_LABELS.get(key, key)


def _warning_scalar(code, value, key=""):
    if code == "C11":
        if isinstance(value, bool):
            return "예" if value else "아니오"
        if isinstance(value, list):
            return " / ".join(_warning_scalar(code, item) for item in value)
        if isinstance(value, dict):
            return " / ".join(f"{key}: {_warning_scalar(code, item)}" for key, item in value.items())
        if isinstance(value, (int, float)):
            return f"{value:,}"
    if not isinstance(value, (int, float)):
        return "미반영" if value is None else str(value)
    if code in ("C4", "C8", "C10"):
        return _num(value, "%", 1)
    if code in ("C5", "C7", "C14"):
        return _money(value)
    if code == "C6":
        return _money(value, unit="억 원/평")
    if code in ("C2", "C12"):
        return _num(value, "㎡", 1)
    if code == "C3":
        return _num(value, "원")
    return _num(value, "실")


DECLARED_WARNING_FIELDS = {
    "C2": {"연면적": "total_area_m2", "지상 면적": "above_area_m2", "지하 면적": "below_area_m2",
           "지상 면적(평 환산)": "above_area_pyeong", "지하 면적(평 환산)": "below_area_pyeong"},
    "C9": {"객실": "rooms", "호실": "units"},
    "C10": {"용적률": "far_pct", "건폐율": "coverage_pct"},
}


def _declared_warning_source(prop, warning):
    code, declared = warning["code"], warning["declared"]
    fields = prop.declared.source
    if code == "C1":
        return _address_source(prop.site)
    if code == "C12":
        lot = (prop.registry_summary or {}).get("title", {}).get("lot")
        parcels = prop.site.parcels
        selected = [parcel for parcel in parcels if _normalized_lot(parcel.lot) == lot] or parcels
        return _common_source(*(
            _lot_source(prop.site.address, parcel) if label == "지번" else _parcel_source(parcel, "area_m2")
            for parcel in selected for label in declared
        ))
    if code in DECLARED_WARNING_FIELDS:
        mapping = DECLARED_WARNING_FIELDS[code]
        return _common_source(*(_field_source(fields, mapping.get(label)) for label in declared))
    if code == "C3":
        metrics = fields.get("metrics", fields)
        return _common_source(*(_field_source(metrics, label) for label in declared))
    if code == "C8":
        site = prop.site
        far = "far_limit_pct" if site.far_limit_pct is not None else "far_base_pct"
        return _common_source(*(_field_source(site.source, far if label == "용적률" else "coverage_limit_pct")
                                for label in declared))
    field = {"C4": "yield_pct", "C5": "exit_profit", "C6": "exit_price_per_pyeong"}.get(code)
    return _field_source(fields, field) if field else "수기"


def _warning_source(prop, warning):
    code = warning["code"]
    if code in ("C12", "C13", "C14"):
        return _registry_source(prop.registry_summary or {})
    if code == "C11":
        mismatch = next((item for item in prop.references.get("source_mismatches", [])
                         if warning["message"] == source_mismatch_message(item["field"], item.get("used"))), {})
        origin = mismatch.get("source")
        lookup = next((entry for entry in prop.references.get("lookup_status", {}).values()
                       if entry.get("source") == origin), {})
        return {"kind": mismatch.get("source_kind", "공공"), "status": "ok", "source": origin,
                "fetched_at": lookup.get("fetched_at"), "note": mismatch.get("note")}
    if code == "C1":
        return _common_source(*(_lot_source(prop.site.address, parcel) for parcel in prop.site.parcels))
    if code == "C9":
        inputs = []
        for floor in prop.building.floors:
            for field, label in (("rooms", "객실"), ("units", "호실")):
                if label not in warning["computed"]:
                    continue
                if field == "rooms" and floor.revenue is not None:
                    if floor.revenue.kind != "hotel" or floor.revenue.rooms is not None:
                        inputs.append(_field_source(floor.revenue.source, "rooms"))
                        continue
                inputs.append(_field_source(floor.source, field))
        return _calculated(*inputs)
    if code in ("C2", "C8", "C10"):
        building = prop.building
        levels = [_field_source(floor.source, "level") for floor in building.floors]
        above = [_field_source(floor.source, "area_m2") for floor in building.floors if floor.level == "above"]
        below = [_field_source(floor.source, "area_m2") for floor in building.floors if floor.level == "below"]
        labels = warning["computed"]
        if code == "C2":
            floor_inputs = []
            if "연면적" in labels or any(label.startswith("지상") for label in labels):
                floor_inputs.extend(above)
            if "연면적" in labels or any(label.startswith("지하") for label in labels):
                floor_inputs.extend(below)
            if any(label != "연면적" for label in labels):
                floor_inputs.extend(levels)
            return _calculated(*floor_inputs)
        land = [_parcel_source(parcel, "area_m2") for parcel in prop.site.parcels]
        above_inputs = [*levels, *above]
        ratio_inputs = list(land)
        if "용적률" in labels:
            ratio_inputs.extend(above_inputs)
        if "건폐율" in labels:
            ratio_inputs.extend(above_inputs if building.footprint_m2 is None else
                                [_field_source(building.source, "footprint_m2")])
        return _calculated(*ratio_inputs)
    return FINANCIAL_CALC


def _warning_cell(prop, warning, side, source_for):
    code, value = warning["code"], warning[side]
    if code in ("C2", "C3", "C8", "C9", "C10") and isinstance(value, dict) and len(value) > 1:
        pieces = [({key: item}, source_for(prop, {**warning, side: {key: item}})) for key, item in value.items()]
        if len({_is_got(source) for _, source in pieces}) > 1:
            return ", ".join(_cell(_warning_value(code, item), source) for item, source in pieces)
    return _cell(_warning_value(code, value), source_for(prop, warning))


def render_html(prop, result=None, warnings=None):
    """Return one self-contained report, with online map assets when coordinates are present."""
    if result is None:
        result = calculate(prop)
    if warnings is None:
        warnings = check(prop, result)
    meta, site = prop.meta, prop.site
    header = _grid(
        _rows([("프로젝트명", meta.project_name, {"kind": METADATA, "source": meta.source}),
               ("개발목적 / 자산유형", f"{meta.purpose or SCHEMES[meta.scheme]} / {ASSETS[meta.asset_type]}", "수기"),
               ("주소", site.address, _address_source(site)),
               ("고객정보", meta.client, METADATA)]),
        _rows([("작성일 / 작성자", " · ".join(filter(None, (meta.date, meta.author))) or None, METADATA),
               ("회사명", meta.company, METADATA), ("연락처", meta.contact, METADATA)]),
        style="header",
    )
    media, scripts = _media(prop, result)
    alerts = ""
    for warning in warnings:
        severity = warning["severity"]
        label = "오류" if severity == "error" else "주의"
        code = warning["code"]
        compared_label = "등기부" if code in ("C12", "C13", "C14") else "조회" if code == "C11" else "계산"
        declared = _warning_cell(prop, warning, "declared", _declared_warning_source)
        computed = _warning_cell(prop, warning, "computed", _warning_source)
        alerts += (f'<div class="alert {severity}"><strong>{label} {_plain(code)}</strong> '
                   f'{_plain(warning["message"])}<br>표기 {declared} · '
                   f'{compared_label} {computed}</div>')
    lookup = _lookup_notes(prop.references)
    checks = _section("검산 경고", (alerts or "<p>검산 경고 없음</p>") + lookup, "checks")
    title = "프로젝트 타당성분석 자료표"
    main = (f'<main><h1>{title}</h1><section>{header}</section>'
            f'{_grid(_site(prop, result), media)}{_finance(prop, result)}'
            f'{_grid(_operation(prop, result), _exit_report(prop, result))}{_yield_footer(result)}</main>')
    return _document(meta.project_name, main, checks, scripts)


def _lookup_notes(references):
    rows = []
    for label, entry in references.get("lookup_status", {}).items():
        if entry.get("status") == "ok":
            value = "가져옴"
        else:
            state = "일부 미확보" if entry.get("status") == "partial" else "미확보"
            value = f'{state}({entry.get("reason") or "조회 실패"})'
        rows.append((label, value, entry))
    return _section("공공데이터 조회 내역", _rows(rows)) if rows else ""


def render_incomplete(data, input_dir, summary, missing):
    """Render the factual portions of an address lookup without financial guesses."""
    site_data = data["site"]
    site = SimpleNamespace(latitude=None, longitude=None, photo=None, parcel_address=None,
                           coverage_limit_pct=None, far_base_pct=None, far_limit_pct=None)
    vars(site).update(site_data)
    prop = SimpleNamespace(site=site, input_dir=input_dir, references=data["references"],
                           meta=SimpleNamespace(asset_type=data["meta"].get("asset_type")),
                           acquisition=SimpleNamespace(price=data["acquisition"].get("price")))
    media, scripts = _media(prop)
    references = data["references"]
    parcels = site_data["parcels"] or [references["land_parcel"]]
    facts = [("주소", site.address, _address_source(site)), *_existing_building_rows(references)]
    for parcel in parcels:
        sources = parcel.get("source", {})
        for key, label, unit in (("lot", "필지", ""), ("area_m2", "토지 면적", "㎡"),
                                 ("land_category", "지목", ""), ("official_price_per_m2", "공시지가", "원/㎡")):
            value = parcel.get(key)
            source = _field_source(sources, key)
            if key == "lot" and value and not _is_got(source) and address_lot(site.address) == _normalized_lot(value):
                source = ADDRESS_SOURCE
            facts.append((label, _num(value, unit, 1 if key == "area_m2" else 0) if unit else value, source))
    for key, label in (("zoning", "용도지역"), ("districts", "지구"), ("district_plan", "지구단위계획")):
        facts.append((label, site_data.get(key), site.source.get(key)))
    facts.append(("건폐율 한도", _num(site.coverage_limit_pct, "%"), site.source.get("coverage_limit_pct")))
    building = data["building"]
    for key, label, unit in (("total_area_m2", "대장 연면적", "㎡"), ("coverage_pct", "대장 건폐율", "%"),
                             ("far_pct", "대장 용적률", "%"), ("above_floors", "대장 지상층수", "층"),
                             ("below_floors", "대장 지하층수", "층"), ("main_use", "주용도", ""),
                             ("approval_date", "사용승인일", "")):
        value = building.get(key)
        if key == "approval_date":
            value = _approval_date(value)
        facts.append((label, _num(value, unit, 2 if unit in ("㎡", "%") else 0) if unit else value,
                      building.get("source", {}).get(key)))
    floors = _table(("층", "㎡", "평", "용도"), (
        ((row["name"], _field_source(row.get("source"), "name")),
         (_num(row["area_m2"], digits=1), area_source),
         (_num(row["area_m2"] / M2_PER_PYEONG, digits=2), _calculated(area_source)),
         (row["use"], _field_source(row.get("source"), "use")))
        for row in building["floors"] for area_source in (_field_source(row.get("source"), "area_m2"),)
    )) if building["floors"] else ""
    registry = _registry_report(summary, prop.acquisition.price)
    main = ('<main><h1>프로젝트 타당성분석 자료표</h1>' +
            _grid(_section("토지/건물 현황", _rows(facts, _far_limit_row(site)) + registry + floors), media)
            + _section("사업비·운영손익 미산출", f'<p>미입력 항목 · {_plain(", ".join(missing))}</p>') + "</main>")
    checks = _section("검산 경고", "<p>필수값 입력 후 검산 가능</p>" + _lookup_notes(references), "checks")
    return _document(data["meta"]["project_name"], main, checks, scripts)


def _legend(rendered):
    counts = Counter(re.findall(r'<span class="(got|not-got)"', rendered))
    text = "진하게 = 공공데이터에서 가져온 값 · 흐리게 = 가져오지 못한 값(직접 입력·추정·미확보)"
    summary = f'가져옴 {counts["got"]}칸 · 못 가져옴 {counts["not-got"]}칸'
    return f'<div class="legend" aria-label="값 출처 범례">{text} | <span class="source-counts">{summary}</span></div>'


def _document(project, main, checks, scripts, title="프로젝트 타당성분석 자료표"):
    main = main.replace("</h1>", "</h1>" + _legend(main + checks), 1)
    return (f'<!doctype html><html lang="ko"><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{_plain(project)} | {_plain(title)}</title><style>{CSS}</style>'
            f'<body>{main}{checks}{scripts}</body></html>')
