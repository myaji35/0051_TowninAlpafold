"""Financial and physical calculations. Monetary values are in won."""

import math
import re
from dataclasses import replace
from datetime import date
from statistics import median, quantiles

M2_PER_PYEONG = 3.3058


def _divide(numerator, denominator):
    return numerator / denominator if denominator else None


def whole_building_trades(trades):
    for trade in trades or ():
        if not isinstance(trade, dict):
            continue
        area, amount = trade.get("land_area_m2"), trade.get("amount")
        if not all(type(value) in (int, float) and math.isfinite(value) and value > 0 for value in (area, amount)):
            continue
        try:
            day = date.fromisoformat(trade.get("date")).isoformat()
        except (TypeError, ValueError):
            continue
        unit_price = amount / (area / M2_PER_PYEONG) if area / M2_PER_PYEONG else None
        if unit_price is not None and math.isfinite(unit_price):
            yield {**trade, "date": day, "unit_price": unit_price}


def trade_comparison(reference, asset_type, address, *, purchase_price=None, land_pyeong=None, exit_unit_price=None):
    """Summarize whole-building comparables and express the median relative to project prices."""
    reference = reference or {}
    if reference.get("status") != "ok":
        return {"reason": reference.get("reason") or "실거래 조회 자료 없음"}

    use_keyword = {"hotel": "숙박", "office": "업무", "retail": "근린생활"}.get(asset_type)
    district_scope = "".join(str(reference.get("district_name") or "").split())
    candidates = []
    for trade in whole_building_trades(reference.get("trades")):
        district = "".join(str(trade.get("district_name") or "").split())
        if district_scope:
            same_district = district == district_scope
        else:
            district_pattern = r"\s*".join(map(re.escape, district))
            same_district = bool(district and re.search(rf"(?<!\w){district_pattern}(?![가-힣A-Za-z])", address))
        same_use = bool(use_keyword and use_keyword in str(trade.get("use") or ""))
        candidates.append((trade["date"], trade["amount"], trade["land_area_m2"], trade["unit_price"],
                           same_district, same_use))
    if not candidates:
        return {"reason": "토지면적이 확인된 건물 통째 거래 없음"}

    # Keep all districts in the summary and prefer local, use-matched records when presenting examples.
    unique = {}
    for row in sorted(candidates, key=lambda row: (row[4], row[5], row[0]), reverse=True):
        unique.setdefault(row[:3], row)
    rows = list(unique.values())
    prices = [row[3] for row in rows]
    center = median(prices)
    quartiles = quantiles(prices, n=4, method="inclusive") if len(prices) > 1 else [center] * 3
    months = [row[0][:7] for row in rows]
    same_use = [{"date": day, "amount": amount, "unit_price": unit_price}
                for day, amount, _, unit_price, _, matches in rows if matches][:3]
    purchase_unit_price = _divide(purchase_price, land_pyeong) if purchase_price is not None else None
    return {"count": len(rows), "period": (min(months), max(months)), "median": center,
            "q1": quartiles[0], "q3": quartiles[2], "same_use": same_use,
            "purchase_ratio": _divide(center, purchase_unit_price), "exit_ratio": _divide(center, exit_unit_price)}


def _floor_hotel_rooms(floor):
    if floor.revenue is not None:
        if floor.revenue.kind != "hotel":
            return 0
        if floor.revenue.rooms is not None:
            return floor.revenue.rooms
    return floor.rooms or 0


def _floor_revenue_area(floor, kind):
    if kind == "lease" and floor.lease_area_m2 is not None:
        return floor.lease_area_m2
    return floor.area_m2


def _revenue_rows(prop):
    base = prop.operation.revenue
    overrides = [floor for floor in prop.building.floors if floor.revenue is not None]
    remaining = [floor for floor in prop.building.floors if floor.revenue is None]

    for floor in overrides:
        revenue = floor.revenue
        if revenue.kind == "hotel":
            revenue = replace(revenue, rooms=_floor_hotel_rooms(floor))
        elif revenue.area_m2 is None:
            revenue = replace(revenue, area_m2=_floor_revenue_area(floor, revenue.kind))
        yield floor.name, revenue
    quantity_field = "rooms" if base.kind == "hotel" else "area_m2"
    if getattr(base, quantity_field) is not None:
        yield "기본 운영", base
        return
    if base.kind == "hotel":
        quantity = sum(_floor_hotel_rooms(floor) for floor in remaining)
    else:
        quantity = sum(_floor_revenue_area(floor, base.kind) for floor in remaining if floor.level == "above")
    if quantity or not overrides:
        yield "기본 운영", replace(base, **{quantity_field: quantity})


def _income(name, revenue):
    row = {"name": name, "kind": revenue.kind}
    if revenue.kind == "hotel":
        available = (revenue.rooms or 0) * revenue.days
        potential = available * revenue.adr
        return {**row, "rooms": revenue.rooms or 0, "adr": revenue.adr, "days": revenue.days,
                "occupancy": revenue.occupancy, "available_room_nights": available,
                "monthly_full": potential, "monthly_revenue": potential * revenue.occupancy}
    area = (revenue.area_m2 or 0) / M2_PER_PYEONG
    if revenue.kind == "lease":
        potential = area * revenue.monthly_rent_per_pyeong
        rent = potential * (1 - revenue.vacancy)
        return {**row, "area_pyeong": area, "monthly_rent_per_pyeong": revenue.monthly_rent_per_pyeong,
                "vacancy": revenue.vacancy, "monthly_rent": rent,
                "monthly_management_income": revenue.monthly_management_income,
                "monthly_full": potential + revenue.monthly_management_income,
                "monthly_revenue": rent + revenue.monthly_management_income}
    return {**row, "area_pyeong": area, "price_per_pyeong": revenue.price_per_pyeong,
            "sale_rate": revenue.sale_rate, "sale_revenue": area * revenue.price_per_pyeong * revenue.sale_rate,
            "sale_cost": revenue.sale_cost}


def calculate(prop):
    """Compute the report from a validated property."""
    floors = prop.building.floors
    land = sum(parcel.area_m2 for parcel in prop.site.parcels)
    above = sum(floor.area_m2 for floor in floors if floor.level == "above")
    below = sum(floor.area_m2 for floor in floors if floor.level == "below")
    footprint = prop.building.footprint_m2
    if footprint is None:
        footprint = max((floor.area_m2 for floor in floors if floor.level == "above"), default=0)
    areas = {"land_m2": land, "above_m2": above, "below_m2": below, "total_m2": above + below,
             "footprint_m2": footprint}
    areas.update({key.replace("_m2", "_pyeong"): value / M2_PER_PYEONG for key, value in list(areas.items())})
    areas.update(far_pct=above / land * 100, coverage_pct=footprint / land * 100,
                 coverage_estimated=prop.building.footprint_m2 is None,
                 floor_rooms=sum(_floor_hotel_rooms(floor) for floor in floors),
                 floor_units=sum(floor.units or 0 for floor in floors))

    construction = prop.construction
    area = construction.area_pyeong
    if area is None:
        area = (construction.area_m2 if construction.area_m2 is not None else
                areas["total_m2"] if prop.meta.scheme == "develop" else 0) / M2_PER_PYEONG
    base_cost = area * construction.cost_per_pyeong
    tax = prop.acquisition.price * prop.acquisition.tax_rate
    costs = {"purchase": prop.acquisition.price, "acquisition_tax": tax,
             "other": prop.acquisition.other_cost, "construction": base_cost,
             "design": base_cost * construction.design_rate,
             "supervision": base_cost * construction.supervision_rate,
             "contingency": base_cost * construction.contingency_rate}
    total = sum(costs.values())
    costs.update(total=total, construction_area_pyeong=area)

    loans = []
    for loan in prop.financing.tranches:
        amount = loan.amount if loan.amount is not None else total * loan.ratio
        loans.append({"name": loan.name, "amount": amount, "interest_rate": loan.interest_rate,
                      "balance": loan.balance if loan.balance is not None else amount,
                      "monthly_interest": amount * loan.interest_rate / 12})
    debt = sum(loan["amount"] for loan in loans)
    equity = prop.financing.equity if prop.financing.equity is not None else total - debt
    financing = {"tranches": loans, "debt": debt, "equity": equity, "total": debt + equity}
    rows = [_income(name, revenue) for name, revenue in _revenue_rows(prop)]
    monthly_full = sum(row.get("monthly_full", 0) for row in rows)
    monthly_revenue = sum(row.get("monthly_revenue", 0) for row in rows)
    monthly_expense = prop.operation.monthly_expense
    if monthly_expense is None:
        expense_base = sum(row.get("monthly_revenue", 0) for row in rows
                           if prop.operation.expense_scope == "all" or row["kind"] == "hotel")
        monthly_expense = expense_base * (prop.operation.expense_rate or 0)
    interest = sum(loan["monthly_interest"] for loan in loans)
    monthly = {"full_revenue": monthly_full, "revenue": monthly_revenue, "expense": monthly_expense,
               "interest": interest, "before_interest": monthly_revenue - monthly_expense,
               "net": monthly_revenue - monthly_expense - interest}
    annual = {key: value * 12 for key, value in monthly.items()}
    yields = {"before_interest_on_cost_pct": _divide(annual["before_interest"] * 100, total),
              "after_interest_on_cost_pct": _divide(annual["net"] * 100, total),
              "after_interest_on_equity_pct": _divide(annual["net"] * 100, equity) if equity > 0 else None}

    hotels = [row for row in rows if row["kind"] == "hotel"]
    leases = [row for row in rows if row["kind"] == "lease"]
    sales = [row for row in rows if row["kind"] == "sale"]
    hotel = None
    if hotels:
        available = sum(row["available_room_nights"] for row in hotels)
        occupied = sum(row["available_room_nights"] * row["occupancy"] for row in hotels)
        revenue = sum(row["monthly_revenue"] for row in hotels)
        adr = _divide(revenue, occupied)
        if adr is None and len(hotels) == 1:
            adr = hotels[0]["adr"]
        hotel = {"adr": adr, "revpar": _divide(revenue, available),
                 "rooms": sum(row["rooms"] for row in hotels)}
    lease = None
    if leases:
        area = sum(row["area_pyeong"] for row in leases)
        rent = sum(row["monthly_rent"] for row in leases)
        gross = sum(row["monthly_revenue"] for row in leases)
        allocated_expense = monthly_expense if len(leases) == len(rows) else (
            monthly_expense * (_divide(gross, monthly_revenue) or 0))
        if prop.operation.monthly_expense is None and prop.operation.expense_scope == "hotel":
            allocated_expense = 0
        lease = {"noi": (gross - allocated_expense) * 12,
                 "nominal_rent": _divide(sum(row["area_pyeong"] * row["monthly_rent_per_pyeong"]
                                             for row in leases), area),
                 "effective_rent": _divide(rent, area)}
    sale = None
    if sales:
        revenue = sum(row["sale_revenue"] for row in sales)
        expense = sum(row["sale_cost"] for row in sales)
        sale = {"revenue": revenue, "expense": expense, "profit": revenue - total - expense}
    return {"areas": areas, "costs": costs, "financing": financing, "monthly": monthly, "annual": annual,
            "yields": yields, "hotel": hotel, "lease": lease, "sale": sale, "revenue_rows": rows,
            "exit": _exit(prop.exit, areas, total, annual["before_interest"], loans)}


def _exit(plan, areas, total, noi, loans):
    if plan is None:
        return None
    if plan.method == "price":
        price = plan.price
    elif plan.method == "price_per_pyeong":
        area = areas["land_pyeong" if plan.basis == "land" else "total_pyeong"]
        price = plan.price_per_pyeong * area
    else:
        price = noi / plan.cap_rate if noi > 0 else None
    repayment = sum(loan["balance"] for loan in loans) if plan.repay_debt else 0
    if price is None:
        return {"price": None, "price_status": "NOI 0 이하 — 환원율 매각가 산출 불가",
                "gross_profit": None, "cost": None, "tax": None, "net_profit": None, "net_status": None,
                "debt_repayment": repayment, "equity_recovery": None, "yield_pct": None,
                "land_price_per_pyeong": None, "building_price_per_pyeong": None}
    gross = price - total
    cost = price * plan.cost_rate if plan.cost_rate is not None else None
    tax = max(0, gross - (cost or 0)) * plan.tax_rate if plan.tax_rate is not None else None
    net_proceeds = price - (cost or 0) - (tax or 0)
    missing = [label for label, amount in (("매각비용", cost), ("세금", tax)) if amount is None]
    net_status = f"{'·'.join(missing)} 미입력(순액 미산출)" if missing else None
    return {"price": price, "price_status": None, "gross_profit": gross, "cost": cost, "tax": tax,
            "net_profit": None if missing else net_proceeds - total, "net_status": net_status,
            "debt_repayment": repayment,
            "equity_recovery": net_proceeds - repayment, "yield_pct": _divide(noi * 100, price),
            "land_price_per_pyeong": _divide(price, areas["land_pyeong"]),
            "building_price_per_pyeong": _divide(price, areas["total_pyeong"])}
