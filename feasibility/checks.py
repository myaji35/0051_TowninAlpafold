"""Compare source declarations with the calculated property report."""

import re

from .calc import M2_PER_PYEONG, calculate
from .registry import restriction_label

ADDRESS_LOT = re.compile(r"(?:동|읍|면|리|가)\s+((?:산\s*)?\d+(?:\s*-\s*\d+)?)(?:\s*번지)?(?=\s|,|$)")


def _normalized_lot(lot):
    return re.sub(r"\s+", "", lot).removesuffix("번지")


def address_lot(address):
    candidates = ADDRESS_LOT.findall(address)
    return _normalized_lot(candidates[-1]) if candidates else None


def source_mismatch_message(field, used=None):
    if used == "manual":
        return f"직접 입력값이 용도지역 기준값과 다릅니다({field}) — 직접 입력값 사용"
    return f"직접 입력값이 공공데이터와 다릅니다({field}) — 조회값 사용"


def _same_rent(declared, computed):
    return abs(declared - computed) <= abs(computed) * 0.005


def _same_hotel_metric(declared, computed):
    return round(declared / 10_000) == round(computed / 10_000)


def _check_registry(prop, purchase, add):
    registry = prop.registry_summary or {}
    if registry.get("status") != "ok":
        return
    if registry.get("kind") == "land":
        title = registry["title"]
        lots = {_normalized_lot(parcel.lot): parcel.area_m2 for parcel in prop.site.parcels}
        lot = _normalized_lot(title["lot"]) if title.get("lot") else None
        declared, recorded = {}, {}
        if lot and lot not in lots:
            declared["지번"], recorded["지번"] = " / ".join(lots), lot
        parcel_area = lots.get(lot) if len(lots) > 1 else next(iter(lots.values()))
        recorded_area = title.get("area_m2")
        if recorded_area is not None and parcel_area and not parcel_area * 0.99 <= recorded_area <= parcel_area * 1.01:
            declared["면적"], recorded["면적"] = parcel_area, recorded_area
        if recorded:
            add("C12", "warn", "등기부 표제부의 지번 또는 토지 면적이 자료표와 다릅니다.", declared, recorded)
    summary = registry.get("summary", {})
    restrictions = summary.get("restrictions", [])
    for severity, label, entries in (
        ("error", "권리 제한", [record for record in restrictions if record["purpose"] != "신탁"]),
        ("warn", "신탁 등기", [record for record in restrictions if record["purpose"] == "신탁"]),
    ):
        if entries:
            add("C13", severity, f"말소되지 않은 {label}이 있습니다.", None, [restriction_label(record) for record in entries])
    total = summary.get("live_mortgage_total", 0)
    if purchase > 0 and total >= purchase:
        add("C14", "warn", "말소되지 않은 근저당의 채권최고액 합계가 매입가 이상입니다.",
            {"매입가": purchase}, {"채권최고액 합계": total})


def check(prop, result=None):
    """Return C1–C14 findings as structured Korean-language messages."""
    if result is None:
        result = calculate(prop)
    warnings = []

    def add(code, severity, message, declared, computed):
        warnings.append(dict(code=code, severity=severity, message=message,
                             declared=declared, computed=computed))

    lots = [_normalized_lot(parcel.lot) for parcel in prop.site.parcels]
    lot = address_lot(prop.site.address)
    if lot and lot not in lots:
        add("C1", "error", "표시주소의 지번이 토지 필지 목록에 없습니다.", lot, lots)

    declared = prop.declared
    areas = result["areas"]
    comparisons = [
        ("연면적", declared.total_area_m2, areas["total_m2"]),
        ("지상 면적", declared.above_area_m2, areas["above_m2"]),
        ("지하 면적", declared.below_area_m2, areas["below_m2"]),
        ("지상 면적(평 환산)", _to_m2(declared.above_area_pyeong), areas["above_m2"]),
        ("지하 면적(평 환산)", _to_m2(declared.below_area_pyeong), areas["below_m2"]),
    ]
    mismatches = [(name, expected, actual) for name, expected, actual in comparisons
                  if expected is not None and abs(expected - actual) > 1]
    if mismatches:
        add("C2", "error", "층별 면적 합계와 다음 비교값이 1㎡ 넘게 다릅니다.",
            {name: expected for name, expected, _ in mismatches},
            {name: actual for name, _, actual in mismatches})

    metrics = {label.upper(): value for label, value in declared.metrics.items()}
    for group, pairs, same in (
        (result["hotel"], (("ADR", "adr"), ("REVPAR", "revpar")), _same_hotel_metric),
        (result["lease"], (("명목임대료", "nominal_rent"), ("실효임대료", "effective_rent")), _same_rent),
    ):
        if group is None:
            continue
        for (label, key), (other_label, other_key) in (pairs, pairs[::-1]):
            value, correct, other = metrics.get(label), group[key], group[other_key]
            if (value is not None and correct is not None and other is not None
                    and not same(value, correct) and same(value, other)):
                add("C3", "error", f"{label} 표기값이 {other_label} 계산값과 가깝습니다. 지표 이름을 확인하세요.",
                    {label: value}, {label: correct, other_label: other})

    yields = result["yields"]
    before = yields["before_interest_on_cost_pct"]
    financing = result["financing"]
    same_without_debt = not financing["debt"] and all(rate == before for rate in yields.values())
    if (not same_without_debt and declared.yield_pct is not None and before is not None
            and round(before, 1) == round(declared.yield_pct, 1)):
        add("C4", "warn", "표기 수익률은 이자를 빼기 전 사업비 기준입니다. 수익률 세 가지를 함께 확인하세요.",
            declared.yield_pct, yields)

    exit_result = result["exit"]
    if exit_result is not None and exit_result["price"] is not None:
        gross = exit_result["gross_profit"]
        net = exit_result["net_profit"]
        before_costs = declared.exit_profit is not None and abs(declared.exit_profit - gross) <= 10_000_000
        matches_net = (declared.exit_profit is not None and net is not None
                       and abs(declared.exit_profit - net) <= 10_000_000)
        debt_omitted = not prop.exit.repay_debt and any(loan["balance"] for loan in financing["tranches"])
        if not matches_net and (before_costs or exit_result["cost"] is None or exit_result["tax"] is None or debt_omitted):
            add("C5", "warn", "총액 차익, 매각비용·세금 반영 순액, 대출 상환 후 자기자본 회수액을 확인하세요.",
                declared.exit_profit, {key: exit_result[key] for key in
                                       ("gross_profit", "net_profit", "cost", "tax", "debt_repayment", "equity_recovery")})
        if declared.exit_price_per_pyeong is not None and declared.exit_basis is None:
            add("C6", "warn", "표기 매각 평당가에 토지평 또는 건물평 기준이 없습니다.",
                declared.exit_price_per_pyeong,
                {"토지평": exit_result["land_price_per_pyeong"], "건물평": exit_result["building_price_per_pyeong"]})

    total = result["costs"]["total"]
    if abs(financing["total"] - total) > 1 or financing["equity"] < 0:
        add("C7", "error", "자금조달 합계나 자기자본 금액을 확인하세요.",
            {"조달합계": financing["total"], "자기자본": financing["equity"]}, {"사업비": total})
    far_limit = prop.site.far_limit_pct
    if far_limit is None:
        far_limit = prop.site.far_base_pct
    limits = [("용적률", far_limit, areas["far_pct"]),
              ("건폐율", prop.site.coverage_limit_pct, areas["coverage_pct"])]
    excess = [(name, limit, actual) for name, limit, actual in limits
              if limit is not None and actual - limit > 1e-9]
    if excess:
        add("C8", "error", "계산한 용적률 또는 건폐율이 허용 한도를 넘습니다.",
            {name: limit for name, limit, _ in excess}, {name: actual for name, _, actual in excess})
    counts = [("객실", declared.rooms, areas["floor_rooms"]), ("호실", declared.units, areas["floor_units"])]
    discrepancies = [(name, expected, actual) for name, expected, actual in counts
                     if expected is not None and expected != actual]
    if discrepancies:
        add("C9", "error", "층별 객실 또는 호실 합계가 표기값과 다릅니다.",
            {name: expected for name, expected, _ in discrepancies},
            {name: actual for name, _, actual in discrepancies})
    ratios = [("용적률", declared.far_pct, areas["far_pct"]),
              ("건폐율", declared.coverage_pct, areas["coverage_pct"])]
    differences = [(name, expected, actual) for name, expected, actual in ratios
                   if expected is not None and abs(expected - actual) > 0.5]
    if differences:
        add("C10", "warn", "용적률·건폐율 표기값과 계산값이 0.5%p 넘게 다릅니다.",
            {name: expected for name, expected, _ in differences},
            {name: actual for name, _, actual in differences})
    for mismatch in prop.references.get("source_mismatches", []):
        add("C11", "warn", source_mismatch_message(mismatch["field"], mismatch.get("used")),
            mismatch["manual"], mismatch["public"])
    _check_registry(prop, result["costs"]["purchase"], add)
    return warnings


def _to_m2(value):
    return None if value is None else value * M2_PER_PYEONG
