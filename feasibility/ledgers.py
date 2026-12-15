"""Render the public records used by the Studio and evaluation report."""

import re
from collections import Counter
from html import escape

from .registry import OWNERSHIP, _live_rows, registry_evidence, restriction_label
from .registry import land_evidence, owner_display, server_registry_label, stale_registry

EMPTY = "주소로 공공데이터를 불러오면 장부 자료가 채워집니다"
BUILDING = {
    "main_use": ("주용도", ""), "structure": ("구조", ""),
    "total_area_m2": ("연면적", "㎡"), "footprint_m2": ("건축면적", "㎡"),
    "coverage_pct": ("건폐율", "%"), "far_pct": ("용적률", "%"),
    "above_floors": ("지상 층수", "층"), "below_floors": ("지하 층수", "층"),
    "approval_date": ("사용승인일", ""),
    "elevators_passenger": ("승객용 승강기", "대"), "elevators_emergency": ("비상용 승강기", "대"),
    "parking_indoor_self": ("옥내 자주식 주차", "대"), "parking_indoor_mechanical": ("옥내 기계식 주차", "대"),
    "parking_outdoor_self": ("옥외 자주식 주차", "대"), "parking_outdoor_mechanical": ("옥외 기계식 주차", "대"),
    "violation": ("위반건축물 표시", ""),
}
LAND = {
    "lot": ("지번", ""), "land_category": ("지목", ""), "area_m2": ("면적", "㎡"),
    "official_price_per_m2": ("공시지가", "원/㎡"), "year": ("공시지가 기준연도", "년"),
    "road_frontage": ("도로접면", ""), "topography_elevation": ("지형 높이", ""),
    "topography_shape": ("지형 형상", ""), "land_use_status": ("토지 이용현황", ""),
}
REGISTRY_TITLE = {
    "lot": ("지번", ""), "land_category": ("지목", ""), "area_m2": ("토지 면적", "㎡"),
    "total_area_m2": ("건물 연면적", "㎡"),
}
DISPOSITION_RESTRICTIONS = ("가압류", "가처분", "압류", "경매개시결정")
DISPOSITION_LABEL = "말소되지 않은 처분제한(가압류·가처분·압류·경매)"


def _dict(value):
    return value if isinstance(value, dict) else {}


def _rows(value):
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _text(value):
    return escape(str(value)) if isinstance(value, (str, int, float)) and value != "" else "미확인"


def _display(value, unit):
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if type(value) in (int, float):
        return f"{value}{unit}" if unit == "년" else f"{value:,}{unit}"
    return value


def _table(headers, rows):
    return (
        '<div class="table-scroll"><table class="report-table"><thead><tr>'
        + "".join(f'<th scope="col">{_text(header)}</th>' for header in headers)
        + "</tr></thead><tbody>"
        + "".join("<tr>" + "".join(f"<td>{_text(cell)}</td>" for cell in row) + "</tr>" for row in rows)
        + "</tbody></table></div>"
    )


def _facts(data, fields):
    return _table(("항목", "장부 확인값"), [
        (label, _display(data.get(key), unit))
        for key, (label, unit) in fields.items()
    ])


def _public_values(record, fields):
    sources = _dict(record.get("source"))
    return {key: record[key] for key in fields if key in record and _dict(sources.get(key)).get("kind") == "공공"}


def _card(title, state, reason, body):
    label = {"ok": "확보", "partial": "일부 확보", "error": "미확보"}[state]
    detail = f"<p>{_text(reason)}</p>" if reason else ""
    return (f'<section class="block flow ledger-card"><h3>{title} '
            f'<span class="ledger-badge" data-state="{state}">{label}</span></h3>{detail}{body}</section>')


def _source(source, fallback):
    return f'<p class="muted">출처 {_text(source.get("source") or fallback)} · 조회 시각 {_text(source.get("fetched_at"))}</p>'


def render_ledgers(data, *, report=False):
    refs = _dict(data.get("references"))
    statuses = _dict(refs.get("lookup_status"))
    site = _dict(data.get("site"))
    building = _dict(data.get("building"))
    extra = _dict(refs.get("building_extra"))
    building_source = _dict(statuses.get("건축물대장")) or _dict(extra.get("source"))
    title = {**_public_values(building, BUILDING), **_dict(refs.get("building_title")), **extra}
    floors = refs.get("building_floors")
    if floors is None:
        floors = [floor for floor in _rows(building.get("floors"))
                  if _dict(_dict(floor.get("source")).get("area_m2")).get("kind") == "공공"]
    floor_rows = [(row.get("name"), row.get("use"), _display(row.get("area_m2"), "㎡")) for row in _rows(floors)]
    has_title = any(title.get(key) is not None for key in BUILDING)
    state = "ok" if has_title and floor_rows else "partial" if has_title or floor_rows else "error"
    reason = None if state == "ok" else building_source.get("reason") or (
        "층별개요 미확보" if has_title else "표제부 미확보" if floor_rows else EMPTY
    )
    building_body = _facts(title, BUILDING) if has_title else ""
    if floor_rows:
        building_body += "<h4>층별개요</h4>" + _table(("층", "용도", "면적"), floor_rows)
    building_card = _card("건축물대장(건축HUB)", state, reason,
                          building_body + _source(building_source, "국토교통부 건축HUB"))

    parcel, land_extra, use = (_dict(refs.get(key)) for key in ("land_parcel", "land_extra", "land_use"))
    land_source = _dict(statuses.get("토지특성")) or _dict(land_extra.get("source"))
    use_source = _dict(statuses.get("토지이용계획")) or _dict(use.get("source"))
    land = {**parcel, **land_extra}
    has_characteristics = land_source.get("status") == "ok" or any(
        land.get(key) is not None for key in LAND if key != "lot"
    )
    has_use = use_source.get("status") == "ok" or bool(_rows(use.get("designations")))
    has_parcel = any(land.get(key) is not None for key in LAND)
    state = ("ok" if has_characteristics and has_use else
             "partial" if has_characteristics or has_use or has_parcel else "error")
    reasons = [str(source.get("reason") or f"{label} 미확보")
               for available, source, label in ((has_characteristics, land_source, "토지특성"),
                                                 (has_use, use_source, "토지이용계획")) if not available]
    reason = " / ".join(reasons) if has_parcel or has_use or land_source or use_source else EMPTY
    land_body = _facts(land, LAND) if has_parcel else ""
    if not has_use:
        zoning = _public_values(site, ("zoning",)).get("zoning")
        if zoning:
            land_body += _facts({"zoning": zoning}, {"zoning": ("용도지역(토지특성)", "")})
    if has_use:
        designations = []
        for row in _rows(use.get("designations")):
            name = row.get("name")
            if not isinstance(name, str) or not name:
                continue
            group = "지구단위계획" if "지구단위계획" in name else "용도지역" if name.endswith("지역") else "용도지구·기타"
            designations.append((group, name, row.get("conflict")))
        land_body += "<h4>토지이용계획</h4>" + (
            _table(("구분", "지정 내역", "저촉 여부"), designations) if designations else "<p>조회된 지정 내역 없음</p>"
        )
    pnu = site.get("pnu")
    if isinstance(pnu, str) and re.fullmatch(r"[0-9]{19}", pnu):
        land_body += ('<p><a target="_blank" rel="noopener" href="https://www.eum.go.kr/web/ar/lu/luLandDet.jsp'
                      f'?isNoScr=script&amp;mode=search&amp;pnu={pnu}">토지이음에서 원문 보기</a></p>')
    land_card = _card("토지(토지이음·토지특성)", state, reason or None, land_body
                      + _source(land_source, "브이월드 토지특성") + _source(use_source, "브이월드 토지이용계획"))

    registry = registry_evidence(data.get("registry"), include_masks=not report)
    land_doc = land_evidence(data.get("land_registry"), include_masks=not report)
    registry = registry or land_doc
    land_missing = "<p>토지 등기 미확인(토지등기 PDF 미보유)</p>"
    restriction_count = None
    if registry and "gap" in registry["sections_read"]:
        counts = Counter(row["purpose"] for row in _live_rows(registry["gap"]))
        total = sum(counts[purpose] for purpose in DISPOSITION_RESTRICTIONS)
        breakdown = " · ".join(f"{purpose} {counts[purpose]}건" for purpose in DISPOSITION_RESTRICTIONS)
        restriction_count = f"{total}건 ({breakdown})"
    disposition_table = _table(("항목", "장부 확인값"), ((DISPOSITION_LABEL, restriction_count),))
    iros = '<p><a href="https://www.iros.go.kr" target="_blank" rel="noopener">인터넷등기소에서 발급</a></p>'
    if not registry:
        owner = "" if report else f"<p>현재 소유자 {owner_display([], False)}</p>"
        registry_card = _card("등기부등본", "error", "등기부등본 미첨부",
                              "<p>인터넷등기소에서 내려받은 글자 PDF를 물건등록에서 첨부해 주세요.</p>"
                              + owner + land_missing + disposition_table + iros)
    else:
        summary = registry["summary"]
        missing = [label for key, label in (("title", "표제부"), ("gap", "갑구"), ("eul", "을구"))
                   if key not in registry["sections_read"] or (key == "title" and not registry["title"])]
        body = "<h4>표제부</h4>"
        kind = {"land": "토지", "building": "건물"}.get(registry["kind"])
        body += f"<p>등기 대상 {_text(kind)}</p>" + _facts(registry["title"], REGISTRY_TITLE)
        if not report:
            body += _table(("항목", "갑구 확인값"), [("현재 소유자", owner_display(summary["current_owner"], True))])
        if registry["kind"] == "land":
            land_doc = registry
        if land_doc:
            body += "<h4>토지등기 PDF 확보</h4>"
            if land_doc is not registry:
                body += _facts(land_doc["title"], REGISTRY_TITLE)
                if not report:
                    body += _table(("항목", "갑구 확인값"), [("토지 현재 소유자", owner_display(land_doc["summary"]["current_owner"], True))])
        else:
            body += land_missing
        label = server_registry_label(registry)
        if label:
            body += f"<p>{_text(label)}</p>"
            if stale_registry(registry):
                body += "<p>오래된 등기부</p>"
        owners = []
        for row in registry["gap"]:
            if row["purpose"] in OWNERSHIP:
                fields = (row["cause_date"] or row["receipt_date"], row["purpose"], row["cause"])
                owners.append(fields if report else (*fields, " / ".join(row["holders"]) or None))
        headers = ("날짜", "등기 목적", "원인") if report else ("날짜", "등기 목적", "원인", "이름(마스킹)")
        body += "<h4>갑구 소유권 변동</h4>" + (
            _table(headers, owners) if owners else "<p>확인된 소유권 변동 없음</p>"
        )
        body += disposition_table
        eul_read = "eul" in registry["sections_read"]
        live_eul = _live_rows(registry["eul"])
        mortgages = summary["live_mortgages"]
        body += "<h4>을구 권리</h4>" + _table(("항목", "장부 확인값"), (
            ("말소되지 않은 근저당", f"{len(mortgages)}건" if eul_read else None),
            ("채권최고액 합계", _display(summary["live_mortgage_total"], "원")
             if eul_read and all(row["max_claim"] is not None for row in mortgages) else None),
            ("직전 거래가액", _display(summary["last_trade_price"], "원")),
        ))
        warnings = [restriction_label(row) for row in summary["restrictions"]]
        warnings.extend(
            restriction_label({"section": "eul", **row})
            for row in live_eul
            if row["purpose"] in {"근저당권설정", "저당권설정", "전세권설정", "임차권설정"}
        )
        if warnings:
            body += f'<p class="ledger-warning"><strong>말소되지 않은 권리</strong> {_text(" / ".join(warnings))}</p>'
        registry_card = _card("등기부등본", "partial" if missing else "ok",
                              "·".join(missing) + " 미확보" if missing else None,
                              body + "<p>출처 인터넷등기소 등기부등본 PDF</p>")
    guidance = "<p>투자 판단 전 건축물대장, 토지이음 및 최신 등기부등본 원문을 확인해 주세요.</p>" if report else ""
    return building_card + land_card + registry_card + guidance
