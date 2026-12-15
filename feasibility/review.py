"""Assemble the eight sections of an address-based property review."""

from datetime import datetime, timedelta, timezone

from .calc import M2_PER_PYEONG, trade_comparison, whole_building_trades
from .heights import height_entry
from .render import ADDRESS_SOURCE, FINANCIAL_CALC, METADATA, _calculated, _field_source, _registry_source
from .rules import cost, lodging, tax

INPUT = "입력하면 계산됨"
TITLES = (
    "1. 등기부등본 써머리", "2. 건축물대장 써머리", "3. 토지이용계획 써머리", "4. 인허가 검토",
    "5. 공사비용 측정", "6. 수지분석·은행대출검토", "7. 매각·통임대·밸류업 검토", "8. 세금검토·절세방안",
)
REGISTRY_CONDITION = "확보 조건: 인터넷등기소 등기사항증명서 글자 PDF 첨부"


def _cell(label, value=None, source=None, missing=INPUT):
    if value is None or value == "" or isinstance(value, (list, dict)) and not value:
        if isinstance(source, dict) and source.get("reason"):
            missing = f'{missing} · 미확보({source["reason"]})'
        if isinstance(source, dict):
            source = {**source, "kind": "미확보"}
        else:
            source = "수기"
        return {"label": label, "value": missing, "source": source}
    return {"label": label, "value": value, "source": source or "수기"}


def _fields(title, cells):
    return {"title": title, "cells": cells}


def _table(title, labels, rows):
    return {"title": title, "columns": labels, "rows": rows}


def _source(rule):
    return {"kind": "법령", "status": "ok" if rule["verified"] else "unverified",
            "source": rule["basis"], "note": f'기준 {rule["as_of"]}'}


def _record(data, fields, condition):
    data = data or {}
    return [
        _cell(label, data.get(key), _field_source(_source_map(data), key), condition)
        for key, label in fields
    ]


def _source_map(record):
    source = record.get("source")
    return source if isinstance(source, dict) else {}


def _trade_value(median, area):
    return median * area / M2_PER_PYEONG if median is not None and area is not None else None


def _approved_date(value):
    try:
        return datetime.fromisoformat(value).date()
    except (TypeError, ValueError):
        return None


def _age(approved, today):
    return (today.year - approved.year - ((today.month, today.day) < (approved.month, approved.day))
            if approved and approved <= today else None)


def _registry(summary):
    blocks = []
    for kind, name in (("land", "토지 등기부"), ("building", "건물 등기부")):
        attached = summary and summary.get("status") == "ok" and summary.get("kind") == kind
        fields = (summary.get("summary") or {}) if attached else {}
        source = _registry_source(summary or {}) if attached else None
        restrictions = ", ".join(f'{item["purpose"]} {item["rank"]}순위' for item in (fields.get("restrictions") or []))
        cells = [
            _cell("표제부", (summary.get("title") or None) if attached else None, source, REGISTRY_CONDITION),
            _cell("현 소유자", " / ".join(fields.get("current_owner") or []), source, REGISTRY_CONDITION),
            _cell("취득일", fields.get("acquired_date"), source, REGISTRY_CONDITION),
            _cell("취득원인", fields.get("acquired_cause"), source, REGISTRY_CONDITION),
            _cell("직전 거래가액 (원)", fields.get("last_trade_price"), source, REGISTRY_CONDITION),
            _cell("살아있는 근저당 (건)", len(fields["live_mortgages"]) if fields.get("live_mortgages") is not None else None, source, REGISTRY_CONDITION),
            _cell("채권최고액 합계 (원)", fields.get("live_mortgage_total"), source, REGISTRY_CONDITION),
            _cell("권리 제한", restrictions or ("없음" if attached and {"gap", "eul"}.issubset(summary.get("sections_read") or []) else None),
                  source, REGISTRY_CONDITION),
        ]
        block = _fields(name, cells)
        if attached:
            block["registry"] = summary
        blocks.append(block)
    return blocks


def _building(building, extra, year, max_far):
    base_fields = (
        ("main_use", "주용도"), ("approval_date", "사용승인일"), ("above_floors", "지상 층수"), ("below_floors", "지하 층수"),
        ("total_area_m2", "연면적 (㎡)"), ("footprint_m2", "건축면적 (㎡)"), ("coverage_pct", "건폐율 (%)"), ("far_pct", "용적률 (%)"),
    )
    extras = (
        ("building_name", "건물명"), ("structure", "구조"), ("height_m", "높이 (m)"), ("land_area_m2", "대지면적 (㎡)"),
        ("parking_indoor_self", "옥내 자주식 (대)"), ("parking_indoor_mechanical", "옥내 기계식 (대)"),
        ("parking_outdoor_self", "옥외 자주식 (대)"), ("parking_outdoor_mechanical", "옥외 기계식 (대)"),
        ("elevators_passenger", "승용 승강기 (대)"), ("elevators_emergency", "비상 승강기 (대)"),
    )
    condition = "확보 조건: 건축물대장 원본 발급"
    rows = _record(building, base_fields, condition) + _record(extra, extras, condition)
    approved = _approved_date(building.get("approval_date"))
    if approved:
        approval = next(cell for cell in rows if cell["label"] == "사용승인일")
        approval["value"] = approved.isoformat()
    far, far_source = max_far
    building_source = _source_map(building)
    rows.extend([
        _cell("경과연수 (년)", _age(approved, year), _calculated(_field_source(building_source, "approval_date")), condition),
        _cell("용적률 여유 (%p)", far - building["far_pct"] if far is not None and building.get("far_pct") is not None else None,
              _calculated(far_source, _field_source(building_source, "far_pct")), "확보 조건: 기준 용적률·대장 용적률 확인"),
    ])
    rows.extend(_cell(label, missing="확보 조건: 대장 원본 발급·현장 확인") for label in ("위반건축물 여부", "도면", "실제 용도 일치 여부"))
    columns = ("층", "면적 (㎡)", "용도")
    floors = [_record(floor, tuple(zip(("name", "area_m2", "use"), columns)), condition)
              for floor in (building.get("floors") or []) if floor is not None]
    return [_fields("건축물 현황", rows), _table("층별 면적·용도", columns, floors) if floors else
            _fields("층별 면적·용도", [_cell("층별 현황", missing=condition)])]


def _land(site, refs, parcel):
    city = _source_map(site)
    land = _record(parcel, (("lot", "지번"), ("area_m2", "면적 (㎡)"), ("land_category", "지목"),
                            ("official_price_per_m2", "공시지가 (원/㎡)"), ("year", "공시지가 기준연도")),
                   "확보 조건: 필지별 토지특성 조회")
    land += _record(site, (("zoning", "용도지역"), ("districts", "지구·구역"), ("district_plan", "지구단위계획"),
                          ("coverage_limit_pct", "법정 건폐율 (%)"), ("far_base_pct", "기준 용적률 (%)")),
                    "확보 조건: 토지이용계획·관할 조례 확인")
    land += _record(refs.get("land_extra") or {}, (("road_frontage", "도로접면"), ("topography_elevation", "지형 고저"),
                    ("topography_shape", "지형 형상"), ("land_use_status", "토지이용상황")), "확보 조건: 토지특성 조회")
    area, rate = parcel.get("area_m2"), parcel.get("official_price_per_m2")
    area_source = _field_source(_source_map(parcel), "area_m2")
    rate_source = _field_source(_source_map(parcel), "official_price_per_m2")
    for key, label in (("coverage_limit_pct", "최대 건축면적 (㎡)"), ("far_base_pct", "최대 지상연면적 (㎡)")):
        percent = site.get(key)
        land.append(_cell(label, area * percent / 100 if area is not None and percent is not None else None,
                          _calculated(area_source, city.get(key)), "확보 조건: 필지 면적·법정 기준 확인"))
    land.append(_cell("공시지가 총액 (원)", area * rate if area is not None and rate is not None else None,
                      _calculated(area_source, rate_source), "확보 조건: 필지 면적·공시지가 조회"))
    condition = "확보 조건: 지구단위계획 결정도·시행지침 확보"
    land.extend(_record(site, (("far_limit_pct", "상한 용적률 (%)"),), condition))
    height = site.get("height_limit_m")
    number, detail = height_entry(height, city, "height_limit_m")
    if number == "미확인":
        land.append(_cell("높이 (m)", f"{number}({detail})"))
    else:
        land.append(_cell("높이 (m)", height, city["height_limit_m"]))
    land.extend(_cell(label, missing=condition) for label in ("권장용도", "건축선"))
    land.append(_cell("일조·가로구역 높이", missing="확보 조건: 건축사 검토"))
    uses = refs.get("land_use") or {}
    designations = [[_cell("지정 명칭", row.get("name"), _source_map(uses)),
                     _cell("저촉 구분", row.get("conflict"), _source_map(uses), "확보 조건: 결정도 확인")]
                    for row in (uses.get("designations") or []) if row is not None]
    return [_fields("입력 지번 1필지 기준", land),
            _table("지구·구역 지정 목록", ("지정 명칭", "저촉 구분"), designations) if designations else
            _fields("지구·구역 지정 목록", [_cell("지정 목록", missing="확보 조건: 토지이용계획 조회")])]


def _permits(site, building, refs):
    lodging_columns = (("law", "근거법"), ("procedure", "인허가 형태"), ("min_rooms", "최소 객실 수"),
                       ("min_room_area_m2", "객실 면적 (㎡)"), ("required_facilities", "필수 시설"),
                       ("building_use", "건축물 용도"), ("operator_requirements", "주체 요건"))
    types = lodging.lodging_requirements()
    lodging_rows = []
    for kind, rule in types.items():
        source = _source(rule)
        cells = [_cell("업종", kind, source)]
        for key, label in lodging_columns:
            value = rule.get(key)
            if key == "min_rooms" and rule.get("max_rooms") is not None:
                value = f'{value}~{rule["max_rooms"]}'
            cells.append(_cell(label, value, source, "확보 조건: 업종별 최신 등록·신고 기준 확인"))
        lodging_rows.append(cells)
    permissions = [
        [_cell("업종", kind, _source(rule)),
         _cell("판정", f'용도지역 기준 {rule["status"]} — 조례·지구단위계획 확인 · {rule["condition"]}', _source(rule))]
        for kind, rule in lodging.zone_permission(site.get("zoning"), site.get("address")).items()
    ]
    flags = [_cell(rule["name"], rule["message"], _source(rule))
             for rule in lodging.special_zone_flags((refs.get("land_use") or {}).get("designations") or [])]
    change = lodging.use_change(building.get("main_use"))
    if change["procedure"]:
        change_value = f'{change["current_group"]} → {change["target_group"]} · {change["procedure"]} — {change["condition"]}'
    else:
        change_value = None
    permission_table = _table("용도지역별 허용 판정", ("업종", "판정"), permissions)
    permission_table["intro"] = _cell("판정 기준 용도지역", site.get("zoning"), _field_source(_source_map(site), "zoning"),
                                     "확보 조건: 토지이용계획 조회")
    return [_table("업종별 요건", ("업종", *(label for _, label in lodging_columns)), lodging_rows),
            permission_table,
            _fields("특별구역과 용도변경", [
                *(flags or [_cell("특별구역", missing="확보 조건: 토지이용계획과 관할 부서 확인")]),
                _cell("숙박시설로 용도변경", change_value, _source(change), f'확보 조건: {change["condition"]}'),
                *(_cell(label, missing="확보 조건: 건축사·소방 검토")
                  for label in ("주차 대수", "소방", "장애인 편의시설", "정화조 용량")),
            ])]


def _construction(building, site, parcel, costs):
    area, far = parcel.get("area_m2"), site.get("far_base_pct")
    max_area = area * far / 100 if area is not None and far is not None else None
    existing = building.get("total_area_m2")
    existing_source = _field_source(_source_map(building), "total_area_m2")
    max_area_source = _calculated(_field_source(_source_map(parcel), "area_m2"), _source_map(site).get("far_base_pct"))
    labels = ("하한 (원/㎡)", "상한 (원/㎡)", "하한 (원/평)", "상한 (원/평)", "공사비 하한 (원)", "공사비 상한 (원)")
    unit_rows = []
    for kind, rule in cost.UNIT_COSTS.items():
        source = _source(rule)
        quantity, quantity_source = (max_area, max_area_source) if kind.startswith("신축") else (existing, existing_source)
        lower, upper = cost.cost_range(quantity, kind)
        rates = (rule["min_per_m2"], rule["max_per_m2"])
        if all(rate is None for rate in rates):
            unit_rows.append([_cell("공종", kind, source),
                              _cell("단가 및 공사비", source=source, missing=f'확보 조건: {rule["note"]}')])
            continue
        values = (*rates, *(rate * M2_PER_PYEONG if rate is not None else None for rate in rates), lower, upper)
        unit_rows.append([_cell("공종", kind, source), *(
            _cell(label, value, _calculated(source, quantity_source) if index >= 4 else source,
                  f'확보 조건: {rule["note"]}') for index, (label, value) in enumerate(zip(labels, values))
        )])
    inputs = [_cell(label, costs.get(key), FINANCIAL_CALC) for key, label in
              (("construction", "건축공사비 (원)"), ("design", "설계비 (원)"), ("supervision", "감리비 (원)"), ("contingency", "예비비 (원)"))]
    inputs.extend(_cell(label) for label in ("철거비", "지하 굴착", "가구·비품(FF&E)"))
    return [
        _fields("공사 물량", [_cell("현 연면적 (㎡)", existing, existing_source,
                                    "확보 조건: 건축물대장 확인"),
                             _cell("법정 최대 지상연면적 (㎡)", max_area, max_area_source,
                                 "확보 조건: 필지 면적·기준 용적률 확인")]),
        _table("공종별 단가·공사비 범위", ("공종", *labels), unit_rows), _fields("공사비 입력 항목", inputs),
    ]


def _finance(data, result, purchase, public_total, trade, summary, parcel):
    costs, funding = result.get("costs") or {}, result.get("financing") or {}
    cost_fields = (
        ("purchase", "매입가 (원)"), ("acquisition_tax", "취득세 (원)"), ("construction", "공사비 (원)"),
        ("other", "기타 매입비용 (원)"), ("design", "설계비 (원)"), ("supervision", "감리비 (원)"),
        ("contingency", "예비비 (원)"), ("total", "총 사업비 (원)"),
    )
    cash = [_cell(label, costs.get(key, purchase if key == "purchase" else None), FINANCIAL_CALC)
            for key, label in cost_fields]
    pnl_fields = (("full_revenue", "정상 가동 매출"), ("revenue", "예상 매출"), ("expense", "운영비"), ("interest", "금융이자"),
                  ("before_interest", "이자 전 수익"), ("net", "이자 후 순수익"))
    pnl = [[_cell("항목", label), *(_cell(f"{period} (원)", (result.get(key) or {}).get(field), FINANCIAL_CALC)
             for period, key in (("월", "monthly"), ("연", "annual")))] for field, label in pnl_fields]
    yield_fields = (("before_interest_on_cost_pct", "이자 전 / 사업비 (%)"),
                    ("after_interest_on_cost_pct", "이자 후 / 사업비 (%)"),
                    ("after_interest_on_equity_pct", "이자 후 / 자기자본 (%)"))
    yields = [_cell(label, (result.get("yields") or {}).get(field), FINANCIAL_CALC) for field, label in yield_fields]
    loan_inputs = (data.get("financing") or {}).get("tranches") or []
    tranches = [loan for loan in (funding.get("tranches", loan_inputs) or []) if loan is not None]
    debt = funding.get("debt")
    if debt is None and tranches and all(loan.get("amount") is not None for loan in tranches):
        debt = sum(loan["amount"] for loan in tranches)
    loans = []
    for loan in tranches:
        name = loan.get("name") or "대출"
        rate = loan.get("interest_rate")
        loans.extend([
            _cell(f"{name} (원)", loan.get("amount"), FINANCIAL_CALC),
            _cell(f"{name} 금리 (%)", rate * 100 if rate is not None else None),
        ])
    loans.extend(_cell(label, funding.get(field), FINANCIAL_CALC) for field, label in
                 (("equity", "자기자본 (원)"), ("total", "자금조달 합계 (원)")))
    annual = result.get("annual") or {}
    interest, noi = annual.get("interest"), annual.get("before_interest")
    loans.extend([
        _cell("대출액 합계 (원)", debt, FINANCIAL_CALC),
        _cell("LTV (%)", debt / purchase * 100 if purchase and debt is not None else None, FINANCIAL_CALC),
        _cell("이자보상배율 (배)", noi / interest if interest and noi is not None else None, FINANCIAL_CALC),
        _cell("은행 금리·RTI·DSCR 기준", missing="확보 조건: 은행 탁상감정·여신 상담 결과 입력"),
    ])
    median, trade_source = trade
    area = parcel.get("area_m2")
    attach = summary and summary.get("status") == "ok" and "eul" in (summary.get("sections_read") or [])
    liens = (summary.get("summary") or {}).get("live_mortgage_total") if attach else None
    collateral = [public_total,
                  _cell("실거래 참고가 (중앙 토지평당가 × 대지 평수, 원)",
                        _trade_value(median, area), _calculated(trade_source, _field_source(_source_map(parcel), "area_m2")),
                        "확보 조건: 주변 실거래·필지 면적 조회"),
                  _cell("등기부 채권최고액 합계 (원)", liens, _registry_source(summary or {}), REGISTRY_CONDITION)]
    return [_fields("사업비", cash), _table("월·연 운영손익", ("항목", "월 (원)", "연 (원)"), pnl),
            _fields("수익률 3종", yields), _fields("자금조달·은행 지표", loans), _fields("담보 참고값", collateral)]


def _market_blocks(reference, summary, source):
    available = reference.get("status") == "ok"
    trades = reference.get("trades") or []
    whole = sorted(whole_building_trades(trades), key=lambda row: row["date"], reverse=True) if available else []
    lodging_trade = next((row for row in whole if "숙박" in str(row.get("use") or "")), None)
    condition = "확보 조건: 주변 실거래 조회" if not available else "확보 조건: 토지면적 있는 거래 확인"
    sample = (
        f'{lodging_trade["date"]} · {lodging_trade["amount"]:,.0f}원 · {lodging_trade["unit_price"]:,.0f}원/평'
        if lodging_trade else None
    )
    overview = [
        _cell("전체 거래 (건)", len(trades) if available else None, source, condition),
        _cell("토지면적 있는 거래 (건)", len(whole) if available else None, source, condition),
        *(_cell(f"토지평당가 {label} (원/평)", summary.get(key), source, condition)
          for key, label in (("median", "중앙값"), ("q1", "하위 25%"), ("q3", "상위 25%"))),
        _cell("같은 용도(숙박) 최근 사례", sample, source, "확보 조건: 토지면적 있는 숙박 거래 확인"),
    ]
    columns = (("date", "거래일"), ("amount", "거래가 (원)"), ("land_area_m2", "토지면적 (㎡)"),
               ("unit_price", "토지평당가 (원/평)"), ("building_area_m2", "건물면적 (㎡)"),
               ("use", "용도"), ("district_name", "법정동"))
    rows = [[_cell(label, row.get(key), source, "확보 조건: 거래 상세 자료 확인") for key, label in columns]
            for row in whole[:10]]
    title = "주변 상업업무용 실거래"
    return [_fields("주변 실거래 요약", overview),
            _table(title, tuple(label for _, label in columns), rows) if rows else
            _fields(title, [_cell("거래 사례", missing=condition)])]


def _strategy(data, result, parcel, trade, today):
    reference = (data.get("references") or {}).get("trade_prices") or {}
    summary, source = trade
    fields = [
        _cell("실거래 환산가 (원)", _trade_value(summary.get("median"), parcel.get("area_m2")),
              _calculated(source, _field_source(_source_map(parcel), "area_m2")), "확보 조건: 실거래·대지면적 조회"),
        _cell("목표 매각가 (원)", (result.get("exit") or {}).get("price"), FINANCIAL_CALC),
        _cell("환원율 (%)", data.get("exit", {}).get("cap_rate") * 100
              if data.get("exit") and data["exit"].get("cap_rate") is not None else None),
    ]
    exit_result = result.get("exit") or {}
    fields.extend(_cell(label, exit_result.get(key), FINANCIAL_CALC, exit_result.get("net_status") or INPUT
                        if key == "net_profit" else INPUT)
                  for key, label in (("gross_profit", "총액 차익 (원)"), ("net_profit", "순액 차익 (원)"),
                                     ("equity_recovery", "대출 상환 후 자기자본 회수액 (원)"),
                                     ("yield_pct", "매각수익률 (%)")))
    site, building = data.get("site") or {}, data.get("building") or {}
    far, used, area = site.get("far_base_pct"), building.get("far_pct"), parcel.get("area_m2")
    surplus = far - used if far is not None and used is not None else None
    permit = lodging.use_change(building.get("main_use"))
    age = _age(_approved_date(building.get("approval_date")), today)
    margin_source = _calculated(_source_map(site).get("far_base_pct"), _source_map(building).get("far_pct"))
    return [_fields("매각", fields), *_market_blocks(reference, summary, source),
            _fields("통임대", [_cell("임대료", missing="확보 조건: 인근 임대 시세·임차의향서 확보"),
                             _cell("월 예상 임대수입 (원)", (result.get("monthly") or {}).get("revenue")
                                   if result.get("lease") and not result.get("hotel") else None, FINANCIAL_CALC)]),
            _fields("밸류업", [
                _cell("용적률 여유 (%p)", surplus, margin_source, "확보 조건: 대장·법정 기준 확인"),
                _cell("증축 검토 연면적 (㎡)", max(0, surplus) * area / 100 if surplus is not None and area is not None else None,
                      _calculated(margin_source, _field_source(_source_map(parcel), "area_m2")), "확보 조건: 면적·용적률 확인"),
                _cell("경과연수 (년)", age, _calculated(_source_map(building).get("approval_date")),
                      "확보 조건: 사용승인일 확인"),
                _cell("숙박시설로 용도변경", permit["procedure"], _source(permit), "확보 조건: 건축물대장 주용도 확인"),
                _cell("리모델링 특례", missing="확보 조건: 건축법 시행령 제6조 및 관할 조례 확인"),
            ])]


def _tax(purchase, official_total):
    rows = []
    for category, table in (
        ("취득세", tax.ACQUISITION), ("재산세", tax.PROPERTY_TAX), ("종합부동산세", tax.COMPREHENSIVE),
        ("양도소득세", tax.TRANSFER), ("법인세", tax.CORPORATE), ("부가가치세", tax.VAT),
    ):
        for name, rule in table.items():
            rate = rule.get("total_rate", rule.get("rate"))
            if rate is not None:
                rates = f"{rate * 100:g}%"
                if rule.get("acquisition_rate") is not None:
                    parts = " + ".join(f'{rule[key] * 100:g}%' for key in ("acquisition_rate", "rural_rate", "education_rate"))
                    rates = f"{parts} = {rate * 100:g}%"
            elif rule.get("exempt"):
                rates = "면세"
            elif rule.get("rates"):
                low, high = rule["rates"]
                rates = f"{low * 100:g}%~{high * 100:g}%"
            elif rule.get("brackets"):
                rates = " / ".join(f"{step_rate * 100:g}%" for _, step_rate in rule["brackets"])
                boundaries = "·".join(f"{upper:,}" for upper, _ in rule["brackets"] if upper is not None)
                rates += f" · 과세표준 {boundaries}원 구간"
            else:
                rates = "현행 기준 확인"
            details = [rates]
            if rule.get("assessment_ratio"):
                details.append(f'공정시장가액비율 {rule["assessment_ratio"]:.0%}')
            if rule.get("deduction"):
                details.append(f'공제 {rule["deduction"]:,}원')
            if rule.get("note"):
                details.append(rule["note"])
            source = _source(rule)
            rows.append([_cell("세목", f"{category} · {name}", source), _cell("세율·적용 기준", " · ".join(details), source),
                         _cell("근거", rule["basis"], source)])
    return [_table("세율·적용 기준표", ("세목", "세율·적용 기준", "근거"), rows),
            _fields("세액 참고 계산", [
                _cell("유상취득 관련 세액 (원)", tax.acquisition_tax(purchase, "유상"), FINANCIAL_CALC),
                _cell("토지분 재산세 개략 (원)", tax.land_property_tax(official_total["value"])
                      if isinstance(official_total["value"], (int, float)) else None,
                      _calculated(official_total["source"], _source(tax.PROPERTY_TAX["별도합산 토지"])),
                      "확보 조건: 공시지가 총액 확인"),
                _cell("건물분 재산세", missing="확보 조건: 건축물 시가표준액 확인"),
            ]),
            _fields("절세 검토 항목", [_cell(label, missing="확보 조건: 세무사 검토")
                     for label in ("포괄양수도", "토지·건물 가액 안분", "개인·법인 취득 주체",
                                   "대도시 중과 해당 여부", "지자체 감면 조례")])]


def build_review(data, summary, result=None, warnings=None, address=None):
    """Build the review without requiring a complete or validated project model."""
    site, building, meta = data.get("site") or {}, data.get("building") or {}, data.get("meta") or {}
    refs, result = data.get("references") or {}, result or {}
    year = datetime.now(timezone(timedelta(hours=9))).date()
    parcel = (site.get("parcels") or [refs.get("land_parcel")])[0] or {}
    land = _land(site, refs, parcel)
    official_total = next(cell for cell in land[0]["cells"] if cell["label"] == "공시지가 총액 (원)")
    purchase = (data.get("acquisition") or {}).get("price")
    reference = refs.get("trade_prices") or {}
    site_address = site.get("address")
    trade = trade_comparison(reference, meta.get("asset_type"), site.get("parcel_address") or site_address or "")
    trade_source = {"kind": "공공", **{key: reference.get(key) for key in ("status", "source", "fetched_at")}}
    existing = refs.get("existing_building")
    register = building
    if existing:
        register = {**building, **existing, "floors": building.get("floors") or []}
        register["source"] = {**_source_map(building), **{key: _source_map(existing) for key in existing if key != "source"}}
    blocks = (
        _registry(summary),
        _building(register, refs.get("building_extra") or {}, year, (site.get("far_base_pct"), _source_map(site).get("far_base_pct"))),
        land,
        _permits(site, register, refs),
        _construction(register, site, parcel, result.get("costs") or {}),
        _finance(data, result, purchase, official_total, (trade.get("median"), trade_source), summary, parcel),
        _strategy({**data, "building": register}, result, parcel, (trade, trade_source), year),
        _tax(purchase, official_total),
    )
    display_address = address or site_address
    header = [_cell("주소", display_address, ADDRESS_SOURCE, "확보 조건: 주소 입력")]
    review_warnings = list(warnings or ())
    if address and site_address and "".join(address.split()) != "".join(site_address.split()):
        header.append(_cell("입력 자료 주소", site_address, "수기"))
        review_warnings.append({
            "code": "C15", "severity": "warn", "message": "입력 주소와 입력 자료(프리셋) 주소가 다름",
            "declared": site_address, "computed": address,
        })
    header.append(_cell("작성일", meta.get("date") or year.isoformat(), METADATA))
    return {
        "project": meta.get("project_name") or display_address or "미확보",
        "header": header,
        "sections": {title: {"blocks": section} for title, section in zip(TITLES, blocks)},
        "warnings": review_warnings, "lookup_status": {
            label: entry for label, entry in (refs.get("lookup_status") or {}).items() if isinstance(entry, dict)
        }, "purchase_price": purchase,
    }
