"""Suggested studio assumptions derived from public ledgers and local trades."""

from .calc import M2_PER_PYEONG, trade_comparison
from .fetch import cached_trade_prices, property_trade_code

PRICE_MULTIPLIER = 1.6
CONSTRUCTION_COST = 9_000_000
REMODEL_COST = 3_500_000
HOTEL_CONVERSION_BASIS = "용도변경 가정: 지상 연면적×0.65÷30㎡"
HOLD_REFERENCE_CAP_RATE = .055
TARGET_GROSS_YIELD = .035
RENT = {"office": 80_000, "retail": 120_000, "residential": 60_000, "other": 80_000}


def asset_type_for_use(main_use):
    if not main_use:
        return None
    for asset, uses in (
        ("residential", ("공동주택", "오피스텔")),
        ("office", ("업무시설",)),
        ("retail", ("근린생활시설", "판매")),
        ("hotel", ("숙박시설",)),
    ):
        if any(use in main_use for use in uses):
            return asset
    return "other"


def purchase_basis(site, reference):
    parcels = site["parcels"]
    area = sum(parcel["area_m2"] for parcel in parcels)
    address = site.get("parcel_address") or site["address"]
    code = property_trade_code(site.get("lawd_cd"), site.get("pnu"), address)
    cached = cached_trade_prices(code) if code else None
    for trades in (cached, reference):
        unit_price = trade_comparison(trades, None, address).get("median")
        if area and unit_price:
            return {"trade_price": round(unit_price * area / M2_PER_PYEONG)}
    if parcels and all((parcel.get("official_price_per_m2") or 0) > 0 for parcel in parcels):
        return {"official_total": sum(parcel["official_price_per_m2"] * parcel["area_m2"] for parcel in parcels),
                "multiplier": PRICE_MULTIPLIER}
    return {}


def ledger_estimates(site, building, reference):
    """Return suggestions separately so public and explicitly supplied values retain their provenance."""
    basis = purchase_basis(site, reference)
    address = site.get("parcel_address") or site["address"]
    code = property_trade_code(site.get("lawd_cd"), site.get("pnu"), address)
    values = {
        "financing.tranches.0.ratio": .6,
        "financing.tranches.0.interest_rate": .045,
        "exit.method": "cap_rate",
        "exit.cap_rate": .045 if code and str(code).startswith("11") else .055,
        "exit.cost_rate": .02,
    }
    if building.get("approval_date"):
        values["meta.scheme"] = "hold"
    if "trade_price" in basis:
        values["acquisition.price"] = basis["trade_price"]
    elif basis:
        values["acquisition.price"] = round(basis["official_total"] * basis["multiplier"])
    if values.get("meta.scheme") == "hold":
        values["exit.method"] = "price" if "acquisition.price" in values else None
        if "acquisition.price" in values:
            values["exit.price"] = values["acquisition.price"]
    floors = building["floors"]
    lodging_floors = [floor for floor in floors if "숙박" in (floor.get("use") or "")]
    lease_area = sum(floor["area_m2"] for floor in floors) * .7
    operations = {
        asset: {"area_m2": lease_area, "monthly_rent_per_pyeong": rent,
                "vacancy": .1, "expense_rate": .15}
        for asset, rent in RENT.items()
    }
    operations["hotel"] = {"adr": 120_000, "occupancy": .7, "expense_rate": .38}
    result = {"source": "추정", "values": values, "purchase_basis": basis,
              "asset_type": asset_type_for_use(building.get("main_use")),
              "construction_cost": CONSTRUCTION_COST, "operations": operations}
    result["hold_reference_cap_rate"] = HOLD_REFERENCE_CAP_RATE
    if "trade_price" in basis and lease_area > 0:
        target_rent = basis["trade_price"] * TARGET_GROSS_YIELD / 12 / (lease_area / M2_PER_PYEONG)
        result["rent_basis"] = {"target_yield": TARGET_GROSS_YIELD, "target_rent": target_rent,
                                "asset_rents": RENT}
        for asset, rent in RENT.items():
            operations[asset]["monthly_rent_per_pyeong"] = max(rent, target_rent)
    if lodging_floors:
        operations["hotel"]["rooms"] = int(sum(floor["area_m2"] for floor in lodging_floors) / 30)
    else:
        above_area = sum(floor["area_m2"] for floor in floors if floor["level"] == "above")
        if above_area > 0:
            operations["hotel"]["rooms"] = int(above_area * .65 / 30)
            result["hotel_conversion"] = {"basis": HOTEL_CONVERSION_BASIS, "area_m2": above_area,
                                          "cost_per_pyeong": REMODEL_COST}
    return result
