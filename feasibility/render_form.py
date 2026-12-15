"""Render the nine-column client property worksheet."""

import math
import re
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from types import SimpleNamespace

from .calc import M2_PER_PYEONG
from .registry import land_evidence, owner_display, _holder, _redact, registry_evidence
from .render import (
    ADDRESS_SOURCE, ASSETS, SCHEMES, _calculated, _cell, _common_source, _field_source, _is_got,
    _media_parts, _plain, _registry_source,
)
from .zoning_rules import NATIONAL_CAPS

WIDTHS = (118, 144, 148, 188, 162, 100, 118, 135, 137)
FORM_MAP_ZOOM = 14
CSS = """
@page{size:A4 portrait;margin:6mm}
*{box-sizing:border-box}body{margin:0 auto;max-width:198mm;color:#102a30;font:8.3pt/1.1 "Apple SD Gothic Neo",sans-serif}
h1{font-size:15pt;text-align:center;margin:0 0 5px}
.sheet{width:100%;border-collapse:collapse;table-layout:fixed;border:2px solid #247888}
.sheet th,.sheet td{border:1px solid #247888;padding:1px 3px;vertical-align:middle;overflow-wrap:anywhere}
th{font-weight:700;text-align:center;background:#e2f1f4}.section{text-align:left;background:#fff;font-size:8.5pt}
.center{text-align:center}.right{text-align:right}.sheet td.media{padding:0;position:relative}
.emphasis,.emphasis span{font-weight:700;font-size:9.3pt}
.sheet .remark{background:#fce9dc}.sheet .limits{white-space:nowrap;overflow-wrap:normal;font-size:7.6pt}
.sheet .finance-block,.sheet .operating,.sheet .sales{border:2px solid #2f6fb5}
.sheet .finance-divider{border-left:2px solid #2f6fb5}
.sheet .operations-block > tr:first-child th{border-top:2px solid #2f6fb5}
.media-frame{position:absolute;inset:0;display:grid;place-items:center;overflow:hidden;background:#f4f8f8}
.media-frame img{width:100%;height:100%;object-fit:contain}.media-frame #map{width:100%;height:100%}
#map .print-map-image{display:none}
.maplibregl-ctrl-attrib{font-size:6pt}
.got{font-weight:700;color:#102a30}.not-got{color:#9aa6a9;font-weight:400}
.use .got{color:#1b66a1}.use .not-got{color:#729ab9}
.compact{width:100%;border-collapse:collapse;table-layout:fixed}.sheet .compact td{border:0;padding:0 2px}
.sheet .compact:not(.operating):not(.sales) td:nth-child(n+2){text-align:right}
.sheet .operating td,.sheet .sales td{border:1px solid #247888}
.sheet td.subgrid{vertical-align:top;padding:0}
.sales{color:#102a30}.callout{padding:13px 2px;text-align:center;background:#e2f1f4;font-size:10pt}
.company{text-align:right;margin-top:4px}.checks{font-size:7pt;margin:3px 0 0;color:#486269}
tr{break-inside:avoid}*{print-color-adjust:exact;-webkit-print-color-adjust:exact}
@media print{
  .form{height:calc(285mm - 1px);display:grid;grid-template-rows:auto minmax(0,1fr) auto}
  .form.dense{font-size:8pt}
  .form.dense .sheet td,.form.dense .sheet th{padding-top:0;padding-bottom:0}
  .form.dense .emphasis,.form.dense .emphasis span{font-size:9pt}
  .sheet{height:100%;align-self:stretch}
  .sheet td.subgrid > table{height:100%}
  #map[data-snapshot] canvas{visibility:hidden}
  #map[data-snapshot] .print-map-image{display:block;position:absolute;inset:0;object-fit:fill}
}
"""

SCREEN_CSS = """
body{max-width:none;overflow:hidden;font-family:"Apple SD Gothic Neo","Malgun Gothic",system-ui,sans-serif}
.form{width:198mm;padding:3px 1px 1px;transform-origin:top left}
.sheet .limits{white-space:normal;overflow-wrap:anywhere}
.sheet .company{font-size:12pt;font-weight:750;color:#176474;padding:4px}
.not-got{color:#63767c}
.use .not-got{color:#557993}
"""

SCREEN_SCRIPT = """
<script>
const sheet = document.querySelector('.form');
function fitSheet() {
  if (!window.innerWidth) return;
  const scale = window.innerWidth / parseFloat(getComputedStyle(sheet).width);
  sheet.style.transform = `scale(${scale})`;
  const height = Math.ceil(sheet.getBoundingClientRect().height);
  if (height && window.parent !== window) {
    window.parent.postMessage({type:'feasibility-form-size', height}, '*');
  }
}
new ResizeObserver(fitSheet).observe(sheet);
window.addEventListener('resize', fitSheet);
fitSheet();
</script>
"""


def _value(value, source=None):
    return _cell("—" if value is None or value == "" else value, source if value is not None and value != "" else "수기")


def _num(value, unit="", digits=2):
    if value is None:
        return None
    if unit == "%" or digits is None:
        digits = 0 if math.isclose(value, round(value), rel_tol=0, abs_tol=1e-10) else 1
        if digits:
            value = Decimal(str(value)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return f"{value:,.{digits}f}{unit}"


def _won(value, scale=100_000_000, unit="억원", digits=None):
    return _num(None if value is None else value / scale, f" {unit}", digits)


def _man(value, unit="만원"):
    return _won(value, 10_000, unit, 0)


def _quotient(value, denominator):
    return value / denominator if value is not None and denominator else None


def _scaled(value, factor):
    return value * factor if value is not None else None


def _sum_complete(values):
    values = list(values)
    return sum(values) if values and all(value is not None for value in values) else None


def _revenue_rows(result, kind):
    return [row for row in ((result or {}).get("revenue_rows") or []) if row and row.get("kind") == kind]


def _prefix(label, value):
    return None if value is None else f"{label} {value}"


def _part(text, span=1, rows=1, *, tag="td", css=""):
    attrs = (f' colspan="{span}"' if span > 1 else "") + (f' rowspan="{rows}"' if rows > 1 else "")
    if css:
        attrs += f' class="{css}"'
    return f"<{tag}{attrs}>{text}</{tag}>"


def _label(text, span=1, rows=1, css=""):
    return _part(_plain(text), span, rows, tag="th", css=css)


def _data(value=None, source=None, span=1, rows=1, css=""):
    if isinstance(value, str) and re.search(r"\d\s*(?:㎡|평|만원|만/평|억원|%)(?:$|/)", value):
        css = f"{css} right".strip() if "right" not in css.split() else css
    return _part(_value(value, source), span, rows, css=css)


def _row(*cells):
    return "<tr>" + "".join(cells) + "</tr>"


def _group(left, right, width=4, *, divider=False):
    return _row(_label(left, width, css="section"),
                _label(right, 9 - width, css="section finance-divider" if divider else "section"))


def _em(value):
    return f'<strong class="emphasis">{_value(value)}</strong>'


def _source(record, field):
    return _field_source(record.get("source"), field)


def _compact(rows):
    return '<table class="compact">' + "".join(_row(*(_part(cell) for cell in row)) for row in rows) + "</table>"


def _columns(widths):
    return "<colgroup>" + "".join(f'<col style="width:{width / sum(widths):.6%}">' for width in widths) + "</colgroup>"


def _detail(value, label="", source=None):
    return (f"{_plain(label)} " if label else "") + _value(value, source)


def _header(meta, address, *, screen=False, anonymous=False):
    asset = meta.get("asset_type")
    use = {"hotel": "관광숙박시설", "office": "업무시설", "retail": "근린생활시설"}.get(asset, ASSETS.get(asset))
    return [
        _row(_label("프로젝트명", 2), _data(meta.get("project_name"), span=4, css="center"),
             _label("작성일/작성자"), _data(meta.get("date"), css="center"),
             _part("HappyBD", css="center") if screen else _data(meta.get("author"), css="center")),
        _row(_label("개발 목적", 2), _data(SCHEMES.get(meta.get("scheme")) or meta.get("purpose"), span=2, css="center"),
             _data(use, span=2, css="center"),
             _label("회사명"), _data(meta.get("company"), span=2, css="center")),
        _row(_label("주 소", 2), _data(address, ADDRESS_SOURCE, span=4), _label("TEL"),
             _part("", 2) if screen or anonymous else _data(meta.get("contact"), span=2)),
        _row(_label("고객 정보", 2), _part("", 4) if screen or anonymous else _data(meta.get("client"), span=4),
             _label("출처"), _data(meta.get("source"), span=2)),
    ]


def _parcels(parcels, summary, *, land_doc=None, screen=False, anonymous=False):
    summary = summary or land_doc
    registry = (summary or {}).get("summary") or {}
    reg_source = _registry_source(summary or {})
    safe_owners = []
    for name in registry.get("current_owner") or []:
        if isinstance(name, str):
            masked = name if re.fullmatch(r"[가-힣A-Za-z]○+", name) else _holder(_redact(name))
            if masked:
                safe_owners.append(masked)
    owner_names = owner_display(safe_owners, bool(summary))
    ownership = " · ".join(filter(None, (owner_names,
                                         registry.get("acquired_date"), registry.get("acquired_cause"))))
    claims = registry.get("live_mortgages") or []
    rights = [f'{claim.get("rank") or "—"}순위 근저당 {_won(claim.get("max_claim")) or "—"}' for claim in claims if claim]
    rights.extend(f'{item.get("purpose") or "—"} {item.get("rank") or "—"}순위'
                  for item in (registry.get("restrictions") or []) if item)
    if not rights and summary and {"gap", "eul"}.issubset(summary.get("sections_read") or ()):
        rights = ["없음"]
    if (summary or {}).get("kind") == "land":
        land_doc = registry_evidence(summary)
    land_info = (land_doc or {}).get("summary") or {}
    lot = ((land_doc or {}).get("title") or {}).get("lot")
    land_source = _registry_source(land_doc or {})
    rows = []
    for index, parcel in enumerate(parcels):
        area = parcel.get("area_m2")
        source = _source(parcel, "area_m2")
        matches = lot and parcel.get("lot") == lot
        bought = " / ".join(land_info.get("current_owner") or []) if matches and not anonymous else None
        rows.append(_row(
            _label("토지", rows=len(parcels) + 1) if index == 0 else "",
            _data(parcel.get("lot"), _source(parcel, "lot")), _data(_num(area, " ㎡"), source),
            _data(_num(_quotient(area, M2_PER_PYEONG), " 평"), _calculated(source)),
            _data(" · ".join(filter(None, (bought, land_info.get("acquired_cause")))) if matches else None, land_source),
            _data(span=2), _data(), _data(land_info.get("acquired_date") if matches else None, land_source),
        ))
    total = _sum_complete(parcel.get("area_m2") for parcel in parcels)
    total_source = _calculated(*(_source(parcel, "area_m2") for parcel in parcels))
    rows.extend([
        _row(_label("계"), _data(_num(total, " ㎡"), total_source, css="emphasis"),
             _data(_num(_quotient(total, M2_PER_PYEONG), " 평"), total_source, css="emphasis"), _data(), _data(span=2), _data(), _data()),
        _row(_label("갑 구"), _label("소유자"), _part("", 7) if anonymous or (screen and not summary) else _data(ownership or None, reg_source, span=7)),
        _row(_label("을 구"), _label("저당권"), _part("", 7) if screen or anonymous else _data(" · ".join(rights) or None, reg_source, span=7)),
    ])
    return rows, total, total_source


def _floor_order(floor):
    name = str(floor.get("name") or "")
    if "옥탑" in name or re.search(r"\bPH(?=\d|\b)", name, re.IGNORECASE):
        return 2, 0
    number = re.search(r"\d+", name)
    number = int(number[0]) if number else 0
    return (0, -number) if floor.get("level") == "below" else (1, number)


def _floor_label(floor):
    name = floor.get("name")
    if floor.get("level") == "below" and name and (number := re.search(r"\d+", name)):
        return f"지{number[0]}층"
    return name


def _region(site):
    zones = re.split(r"\s*[/,]\s*", site.get("zoning") or "")
    zoning = next((zone for zone in zones if any("".join(zone.split()).startswith(kind) for kind in NATIONAL_CAPS)), None)
    if not zoning:
        zoning = next((zone for zone in zones if zone and zone not in ("도시지역", "관리지역")), None)
    plan = (site.get("district_plan") or "").split(" / ", 1)[0].strip()
    if plan and plan != "해당 없음":
        plan = plan if plan.startswith("지구단위계획") else f"지구단위계획({plan})"
        return f'{_value(zoning, _source(site, "zoning"))}, {_value(plan, _source(site, "district_plan"))}'
    return _value(zoning, _source(site, "zoning"))


def _building_limits(site):
    def value(key, unit):
        return _value(_num(site.get(key), unit, 0), _source(site, key))

    return (f'건{value("coverage_limit_pct", "%")}, 용(기준{value("far_base_pct", "%")},허용{value("far_limit_pct", "%")}),'
            f'높이(기준{value("height_base_m", "m")},최고{value("height_limit_m", "m")})')


def _official_prices(parcels):
    visible = parcels[:3]
    years = {parcel.get("year") for parcel in visible}
    year = next(iter(years)) if len(years) == 1 else None
    rows = [_row(_label(f"공시지가({year}년)" if year else "공시지가"), _label("필지"),
                 _label("공시지가 X 1.0"), _label("공시지가 X 2.0"), _data())]
    for parcel in visible:
        rate, area = parcel.get("official_price_per_m2"), parcel.get("area_m2")
        total_price = _scaled(rate, area) if area is not None else None
        rate_source = _source(parcel, "official_price_per_m2")
        total_source = _calculated(rate_source, _source(parcel, "area_m2"))
        pyeong_rate, pyeong_source = _scaled(rate, M2_PER_PYEONG), _calculated(rate_source)
        rows.extend([
            _row(_data(_man(rate, "만원/㎡"), rate_source), _data(parcel.get("lot"), _source(parcel, "lot"), rows=2),
                 _data(_won(total_price), total_source), _data(_won(_scaled(total_price, 2)), total_source), _data()),
            _row(_data(_man(pyeong_rate, "만원/평"), pyeong_source), _data(_man(pyeong_rate, "만원/평"), pyeong_source),
                 _data(_man(_scaled(pyeong_rate, 2), "만원/평"), pyeong_source), _data()),
        ])
    if len(parcels) > len(visible):
        rows.append(_row(_data(f"외 {len(parcels) - len(visible)}필지", span=5)))
    return rows


def _physical(data, parcels, land, land_source, result, *, screen=False, anonymous=False):
    site, building = data.get("site") or {}, data.get("building") or {}
    refs = data.get("references") or {}
    extra = refs.get("building_extra") or {}
    original = refs.get("existing_building") or {}
    as_recorded = {**building, **original} if original else building
    floors = sorted((floor for floor in building.get("floors") or [] if floor), key=_floor_order)
    shown = floors[:20]
    floor_rows = []
    for floor in shown:
        area, source = floor.get("area_m2"), _source(floor, "area_m2")
        rooms = floor.get("rooms")
        use = floor.get("use")
        use_source = _source(floor, "use")
        if rooms is not None:
            has_use = bool(use and use not in ("미확보", "—"))
            use_source = _common_source(use_source if has_use else None, _source(floor, "rooms"))
            use = f"{use} {rooms}실" if has_use else f"{rooms}실"
        floor_rows.append((_data(_floor_label(floor), _source(floor, "name"), css="center"),
                           _data(_num(area, " ㎡"), source), _data(_num(_quotient(area, M2_PER_PYEONG), " 평"), _calculated(source)),
                           _data(use, use_source, css="use"), _data()))
    if len(floors) > 20:
        floor_rows[-1] = (_data(f"외 {len(floors) - 19}개 층", span=5),)
    site_media = SimpleNamespace(latitude=site.get("latitude"), longitude=site.get("longitude"),
                                 photo=None if screen else site.get("photo"), source=site.get("source") or {},
                                 address=site.get("address"))
    if anonymous:
        map_body, photo, scripts = "", "", ""
    else:
        map_body, _, photo, _, scripts = _media_parts(site_media, Path.cwd(), print_map=not screen, zoom=FORM_MAP_ZOOM)
    if screen:
        scripts = scripts.replace('<link rel="stylesheet"', '<link rel="stylesheet" media="print" onload="this.media=\'all\'"', 1)
    if 'id="map"' not in map_body:
        map_body = _value("좌표 미확보" if screen else None)
    if not photo.startswith("<img"):
        photo = _value("사진 미첨부")
    before_photo = (len(floor_rows) + 1) // 2
    official_rows = _official_prices(parcels)
    photo_spans = len(floor_rows) - before_photo + 4 + len(official_rows)
    map_rows = 2 + before_photo + (photo_spans if screen else 0)
    map_cell = _part(f'<div class="media-frame">{map_body}</div>', 4, map_rows, css="media")
    photo_cells = () if screen else (_data(rows=photo_spans),
                   _part(f'<div class="media-frame">{photo}</div>', 3, photo_spans, css="media"))

    areas = (result or {}).get("areas") or {}
    area_inputs = [_source(floor, "area_m2") for floor in floors]
    level_inputs = [_source(floor, "level") for floor in floors]

    def floor_area(level):
        selected = [floor.get("area_m2") for floor in floors if floor.get("level") == level]
        return sum(selected) if floors and all(area is not None for area in selected) else None

    above = areas.get("above_m2", floor_area("above"))
    below = areas.get("below_m2", floor_area("below"))
    total = areas.get("total_m2")
    total_source = _calculated(*area_inputs)
    recorded_total, recorded_source = building.get("total_area_m2"), _source(building, "total_area_m2")
    if total is not None and recorded_total is not None and _is_got(recorded_source) and math.isclose(total, recorded_total):
        total, total_source = recorded_total, recorded_source
    if total is None:
        total, total_source = recorded_total, recorded_source
        if total is None and above is not None and below is not None:
            total, total_source = above + below, _calculated(*area_inputs)

    price = ((result or {}).get("costs") or {}).get("purchase")
    level_source = _calculated(*area_inputs, *level_inputs)
    note = (data.get("meta") or {}).get("note") or site.get("remark")
    rows = [
        _row(_label("* 건축물개요"), _label("매매가"), _data(_won(price), css="emphasis"),
             _data(_prefix("토지평당", _man(_quotient(price, _quotient(land, M2_PER_PYEONG))))),
             _data(_prefix("건물평당", _man(_quotient(price, _quotient(total, M2_PER_PYEONG))))),
             _part(_building_limits(site), 4, css="limits")),
        _row(_label("지역/지구"), _part(_region(site), 2), _data(note, span=2, css="remark"), map_cell),
        _row(_label("연면적"), _data(_num(total, " ㎡"), total_source, css="emphasis"),
             _data(_num(_quotient(total, M2_PER_PYEONG), " 평"), _calculated(total_source), css="emphasis"),
             _data(_prefix("지상", _num(_quotient(above, M2_PER_PYEONG), " 평")), level_source, css="emphasis"),
             _data(_prefix("지하", _num(_quotient(below, M2_PER_PYEONG), " 평")), level_source, css="emphasis")),
    ]
    rows.extend(_row(*cells, *(photo_cells if index == before_photo else ())) for index, cells in enumerate(floor_rows))

    footprint = building.get("footprint_m2")
    footprint_source = _source(building, "footprint_m2")
    upper_areas = [floor.get("area_m2") for floor in floors if floor.get("level") == "above"]
    if footprint is None and ("footprint_m2" in areas or upper_areas and all(area is not None for area in upper_areas)):
        footprint = areas.get("footprint_m2", max(upper_areas, default=None) if None not in upper_areas else None)
        footprint_source = _calculated(*area_inputs, *level_inputs, detail="최대 지상층 면적으로 추정")
    coverage, far = building.get("coverage_pct"), building.get("far_pct")
    coverage_source, far_source = _source(building, "coverage_pct"), _source(building, "far_pct")
    if coverage is None and footprint is not None and land:
        coverage, coverage_source = footprint / land * 100, _calculated(footprint_source, land_source)
    if far is None and above is not None and land:
        far, far_source = above / land * 100, _calculated(level_source, land_source)
    operation = (data.get("operation") or {}).get("revenue") or {}
    lease = operation.get("kind") == "lease" or "monthly_rent_per_pyeong" in operation
    lease_area = _sum_complete(row.get("area_pyeong") for row in _revenue_rows(result, "lease"))
    count = (result or {}).get("hotel")
    rooms = count.get("rooms") if count else (sum(floor["rooms"] for floor in floors if floor.get("rooms") is not None)
                                          if any(floor.get("rooms") is not None for floor in floors) else None)
    counts = []
    for level, label in (("below", "지하"), ("above", "지상")):
        key = f"{level}_floors"
        count = building.get(key)
        source = _source(building, key)
        if count is None:
            matching = [floor for floor in floors if floor.get("level") == level]
            if matching:
                count = len(matching)
                source = _calculated(*(_source(floor, "level") for floor in matching))
        if count is not None:
            counts.append(_value(f"{label}{count}층", source))
    floor_counts = "~".join(counts) or _value(None)
    parking = building.get("parking")
    parking_fields = ("parking_indoor_self", "parking_indoor_mechanical", "parking_outdoor_self", "parking_outdoor_mechanical")
    if parking is None and all(extra.get(key) is not None for key in parking_fields):
        parking = sum(extra[key] for key in parking_fields)
    elevators = building.get("elevators")
    if elevators is None and all(extra.get(key) is not None for key in ("elevators_passenger", "elevators_emergency")):
        elevators = extra["elevators_passenger"] + extra["elevators_emergency"]
    parking_source = _source(building, "parking") if building.get("parking") is not None else _calculated(extra.get("source"))
    elevator_source = _source(building, "elevators") if building.get("elevators") is not None else _calculated(extra.get("source"))
    approval = as_recorded.get("approval_date")
    if approval and re.fullmatch(r"\d{8}", approval):
        approval = f"{approval[:4]}-{approval[4:6]}-{approval[6:]}"
    rows.extend([
        _row(_label("건폐율"), _data(_num(coverage, "%"), coverage_source, 2), _label("용적률"), _data(_num(far, "%"), far_source),
             *(photo_cells if before_photo == len(floor_rows) else ())),
        _row(_label("건축 면적"), _data(_num(footprint, " ㎡"), footprint_source),
             _data(_num(_quotient(footprint, M2_PER_PYEONG), " 평"), _calculated(footprint_source)),
             _label("임대면적" if lease else "객 실"),
             _data(_num(lease_area if result else None, " 평") if lease else _prefix("객실", _num(rooms, " 실", 0)))),
        _row(_label("주 용 도"), _data(as_recorded.get("main_use"),
             original.get("source") if original.get("main_use") is not None else _source(building, "main_use"), 2),
             _label("주차대수/엘리베이터"), _part(f'{_value(_num(parking, "대", 0), parking_source)} / {_value(_num(elevators, "대", 0), elevator_source)}')),
        _row(_label("층 수"), _part(floor_counts, 2), _label("사용승인일"),
             _data(approval, original.get("source") if original.get("approval_date") else _source(building, "approval_date"))),
    ])
    rows.extend(official_rows)
    return rows, scripts


def _finance(data, result, land, land_source):
    result = result or {}
    costs, funding = result.get("costs") or {}, result.get("financing") or {}
    purchase, tax, construction = (costs.get(key) for key in ("purchase", "acquisition_tax", "construction"))
    land_pyeong = _quotient(land, M2_PER_PYEONG)
    property_total = _sum_complete((purchase, tax))
    tax_rate = _quotient(tax, purchase)
    construction_rate = (data.get("construction") or {}).get("cost_per_pyeong") if costs else None
    funds = funding.get("total")
    loans = funding.get("tranches") or []
    credit = [(_plain(loan.get("name") or "대출"), _value(_num(_quotient(_scaled(loan.get("amount"), 100), funds), "%")),
               _value(_won(loan.get("amount")))) for loan in loans if loan]
    equity = funding.get("equity")
    credit.append(("총 자기자본금", _value(_num(_quotient(equity * 100 if equity is not None else None, funds), "%", 0)),
                   _value(_won(equity))))
    name = "호텔 건축공사비" if (data.get("meta") or {}).get("asset_type") == "hotel" else "건축공사비"
    return [
        _group("Ⅰ 사업비", "Ⅰ 자금조달", divider=True),
        _row(_label("부동산금액"),
             _part(_compact([(_detail(_num(land_pyeong, " 평"), "토지", _calculated(land_source)),
                              _value(_man(_quotient(purchase, land_pyeong), "만/평")), _value(_won(purchase))),
                             ("취득세", _value(_num(tax_rate * 100 if tax_rate is not None else None, "%", 0)), _value(_won(tax))),
                             ("", "", _em(_won(property_total)))]), 3),
             _label("토지,건물대출", css="finance-divider"), _data(span=4)),
        _row(_label(name),
             _part(_compact([(_detail(_num(costs.get("construction_area_pyeong"), " 평"), "건물"), _value(_man(construction_rate, "만/평")), _value(_won(construction))),
                             ("소계", "", _em(_won(construction)))]), 3),
             _label("건설사업비조달", css="finance-divider"), _data(span=4)),
        _row(_data(), _data(span=3), _label("자금조달 계", css="finance-divider"), _part(_compact(credit), 4)),
        _row(_label("합 계"), _part(f'사업비 계 · {_em(_won(costs.get("total")))}', 3, css="right"),
             _label("합 계", css="finance-divider"),
             _part(_compact([("조달금액", _value("100%" if funds is not None else None), _em(_won(funds)))]), 4)),
    ]


def _sales(data, result):
    sale = (result or {}).get("exit") or {}
    annual = (result or {}).get("annual") or {}
    equity = ((result or {}).get("financing") or {}).get("equity")
    net, gross = annual.get("net"), sale.get("gross_profit")
    combined = net + gross if net is not None and gross is not None else None
    price = _won(sale.get("price"))
    caption = _num(_quotient(equity, 100_000_000), "억투자로", digits=None)
    payoff = ("1년운영수익 " + _won(net, unit="억") + " + 매각수익 " + _won(gross, unit="억")
              + " = " + _won(combined, unit="억") + " 수익") if combined is not None else None
    rows = [
        _row(_label("매각금액"), _data(_man(sale.get("land_price_per_pyeong"), "만원/평")), _data(price, css="emphasis right")),
        _row(_label("매각이익 (매각금액-총사업비)", 2), _data(_won(gross), css="emphasis right")),
        _row(_label("매각수익율", 2), _data(_num(sale.get("yield_pct"), "%", 1), css="right")),
        _row(_part(f'연운영수익 {_value(_won(annual.get("before_interest"), unit="억"))} ÷ 매각금액 {_value(price)} × 100', 3)),
        _row(_part(f'<div class="callout"><strong class="emphasis">■ {_value(caption)}</strong><br>{_value(payoff)}</div>', 3)),
    ]
    hotel = (result or {}).get("hotel") or {}
    hotel_rows = _revenue_rows(result, "hotel")
    kind = ((data.get("operation") or {}).get("revenue") or {}).get("kind")
    asset = (data.get("meta") or {}).get("asset_type")
    if hotel_rows or (kind not in ("lease", "sale") and asset in (None, "hotel")):
        available = _sum_complete(row.get("available_room_nights") for row in hotel_rows)
        occupied = _sum_complete(
            _scaled(row.get("available_room_nights"), row["occupancy"]) if row.get("occupancy") is not None else None
            for row in hotel_rows
        )
        occ = _scaled(_quotient(occupied, available), 100)
        arr = hotel.get("adr")
        adr = hotel.get("revpar")
        rows.extend(_row(_part(f'{label} {_value(value)}', 3)) for label, value in
                    (("◐ ARR", _man(arr)), ("◐ ADR", _man(adr)), ("◐ OCC", _num(occ, "%", 0))))
    company = (data.get("meta") or {}).get("company")
    rows.append(_row(_data(company, span=3, css="company")))
    return '<table class="compact sales">' + _columns((218, 135, 137)) + "<tbody>" + "".join(rows) + "</tbody></table>"


def _operating(data, result):
    result = result or {}
    monthly, annual = result.get("monthly") or {}, result.get("annual") or {}
    revenue = (data.get("operation") or {}).get("revenue") or {}
    asset = (data.get("meta") or {}).get("asset_type")
    default = ("sale" if "price_per_pyeong" in revenue else "lease"
               if "monthly_rent_per_pyeong" in revenue or asset in ("office", "retail") else "hotel")
    kind = revenue.get("kind") or default
    inputs = _revenue_rows(result, kind)
    base = next((row for row in inputs if row.get("name") == "기본 운영"), inputs[0] if inputs else {})
    if kind == "hotel":
        quantity = _prefix("객실", _num((result.get("hotel") or {}).get("rooms"), " 실", 0))
    else:
        area = _sum_complete(row.get("area_pyeong") for row in inputs)
        quantity = _prefix("임대면적" if kind == "lease" else "분양면적", _num(area, " 평"))
    unit_label, method, rate_label = {
        "hotel": ("객단가", "호텔", "평균가동율"), "lease": ("평당 월임대료", "임대", "공실률"), "sale": ("평당 분양가", "분양", "분양률"),
    }[kind]
    rate_key, unit_key = {"hotel": ("occupancy", "adr"), "lease": ("vacancy", "monthly_rent_per_pyeong"),
                          "sale": ("sale_rate", "price_per_pyeong")}[kind]
    rate = base.get(rate_key)
    full_revenue = monthly.get("full_revenue")
    full = _prefix("가동율", "100%") if full_revenue is not None and kind == "hotel" else None
    rate_text = _num(rate * 100 if rate is not None else None, "%", 0)
    rows = [
        _row(_label("수 입"), _data(quantity), _data(), _data(), _data()),
        _row(_label(method), _data(full), _data(_prefix(unit_label, _man(base.get(unit_key)))),
             _data(_prefix("월", _man(monthly.get("full_revenue")))), _data(_prefix("연", _won(annual.get("full_revenue"))))),
        _row(_label(rate_label), _data(rate_text),
             _data(f'월 {_man(full_revenue)} X {rate_text}가동률'
                   if rate_text and full_revenue is not None and kind == "hotel" else None),
             _data(_prefix("월", _man(monthly.get("revenue"))), css="emphasis"),
             _data(_prefix("연", _won(annual.get("revenue"))), css="emphasis")),
    ]
    if kind == "sale":
        sales = result.get("sale") or {}
        rows.append(_row(_label("분양손익"), _data(_prefix("분양수입", _won(sales.get("revenue"))), span=2),
                         _data(_prefix("비용", _won(sales.get("expense")))), _data(_prefix("이익", _won(sales.get("profit"))))))
    hotel = result.get("hotel") or {}
    room_revenue = _quotient(monthly.get("revenue"), hotel.get("rooms"))
    detail = (f'평균가동율 객단가 {_man(hotel["revpar"])} / 객실월평균수익 {_man(room_revenue)}'
              if hotel.get("revpar") is not None and room_revenue is not None else None)
    op_rate = _quotient(monthly.get("expense"), monthly.get("revenue"))
    rows.extend([
        _row(_label("지 출"), _data(detail, span=4)),
        _row(_label("- 호텔운영비" if kind == "hotel" else "- 운영비"), _label("월운영비"),
             _data(_num(op_rate * 100 if op_rate is not None else None, "%", 0)),
             _data(_prefix("월", _man(monthly.get("expense")))), _data(_prefix("연", _won(annual.get("expense"))))),
    ])
    loans = [loan for loan in ((result.get("financing") or {}).get("tranches") or []) if loan]
    for index, loan in enumerate(loans):
        interest = loan.get("monthly_interest")
        rows.append(_row(_label("- 금융이자", rows=len(loans) + 1) if index == 0 else "",
                         _data(_prefix(loan.get("name") or "대출", _won(loan.get("amount")))),
                         _data(_num(_scaled(loan.get("interest_rate"), 100), "%")),
                         _data(_prefix("월", _man(interest))), _data(_prefix("연", _won(_scaled(interest, 12))))))
    rows.append(_row(_label("- 금융이자") if not loans else "", _label("대출 계", 2),
                     _data(_prefix("월", _man(monthly.get("interest")))), _data(_prefix("연", _won(annual.get("interest"))))))
    month_spend = _sum_complete((monthly.get("expense"), monthly.get("interest")))
    annual_spend = _sum_complete((annual.get("expense"), annual.get("interest")))
    rows.append(_row(_label("총 월지출", 3), _data(_prefix("월", _man(month_spend)), css="emphasis"),
                     _data(_prefix("연", _won(annual_spend)), css="emphasis")))
    for idx, (key, label) in enumerate((("net", "월 수익"), ("before_interest", "월 수익(금융이자별도)"))):
        rows.append(_row(_label("수 익", rows=2) if idx == 0 else "", _label(label, 2),
                         _data(_prefix("월", _man(monthly.get(key))), css="emphasis"),
                         _data(_prefix("연", _won(annual.get(key))), css="emphasis")))
    total = (result.get("costs") or {}).get("total")
    yields = (result.get("yields") or {}).get("before_interest_on_cost_pct")
    operating_income = annual.get("before_interest")
    message = (f'총사업비 {_won(total)}의 수익율 (연수익 {_won(operating_income)} / 총사업비 {_won(total)}) × 100'
               if total is not None and operating_income is not None else "총사업비의 수익율")
    rows.append(_row(_label(message, 4), _data(_num(yields, "%", 1), css="emphasis")))
    return [
        _group("*예상 운영손익", "*예상 매각손익", 5),
        _row(_part('<table class="compact operating">' + _columns(WIDTHS[:5]) + "<tbody>" + "".join(rows)
                   + "</tbody></table>", 5, css="subgrid"), _part(_sales(data, result), 4, css="subgrid")),
    ]


def render_form(data, result=None, warnings=None, summary=None, address=None, *, screen=False):
    """Build an A4 client form from factual lookup data and optional analysis."""
    sheet, scripts = form_content(data, result, warnings, summary, address, screen=screen)
    css = CSS + SCREEN_CSS if screen else CSS
    return (f'<!doctype html><html lang="ko"><meta charset="utf-8"><title>프로젝트 타당성분석 자료표</title>'
            f'<style>{css}</style><body>{sheet}{SCREEN_SCRIPT if screen else ""}{scripts}</body></html>')


def form_content(data, result=None, warnings=None, summary=None, address=None, *,
                 screen=False, anonymous=False):
    site, meta = data.get("site") or {}, data.get("meta") or {}
    if screen or anonymous:
        meta = {**meta, "company": "HappyBD"}
        data = {**data, "meta": meta}
        summary = None if anonymous else registry_evidence(data.get("registry"))
    address = address or site.get("address")
    parcels = [parcel for parcel in site.get("parcels") or [] if parcel] or [(data.get("references") or {}).get("land_parcel") or {}]
    land_doc = land_evidence(data.get("land_registry"), include_masks=not anonymous)
    land_rows, land, land_source = _parcels(parcels, summary, land_doc=land_doc, screen=screen, anonymous=anonymous)
    physical, scripts = _physical(data, parcels, land, land_source, result, screen=screen, anonymous=anonymous)
    rows = [
        *_header(meta, address, screen=screen, anonymous=anonymous),
        _group("Ⅰ 토지 / 건물 현황 (등기부등본, 건축물대장 기준)", "Ⅰ 부동산 매입현황"),
        *land_rows, *physical,
    ]
    checks = " · ".join(f'{warning["code"]} {warning["message"]}' for warning in (warnings or [])[:4])
    if len(warnings or []) > 4:
        checks += f" · 외 {len(warnings) - 4}건"
    title = "프로젝트 타당성분석 자료표"
    map_marker = ' data-print-map="1"' if scripts and not screen else ""
    density = " dense" if len(parcels) > 1 else ""
    checks_html = "" if screen else f'<p class="checks">{_plain(checks or "검산 경고 없음")}</p>'
    return (f'<main class="form{density}"{map_marker}><h1>{title}</h1><table class="sheet">{_columns(WIDTHS)}'
            f'<tbody>{"".join(rows)}</tbody>'
            f'<tbody class="finance-block">{"".join(_finance(data, result, land, land_source))}</tbody>'
            f'<tbody class="operations-block">{"".join(_operating(data, result))}</tbody>'
            f'</table>{checks_html}</main>', scripts)
