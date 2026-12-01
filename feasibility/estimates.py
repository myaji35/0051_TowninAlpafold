"""Suggested studio assumptions derived from public ledgers and local trades."""

from .calc import M2_PER_PYEONG, trade_comparison
from .fetch import cached_trade_prices, property_trade_code

PRICE_MULTIPLIER = 1.6
CONSTRUCTION_COST = 9_000_000
RENT = {"office": 80_000, "retail": 120_000, "residential": 60_000, "other": 80_000}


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
    values = {
        "financing.tranches.0.ratio": .6,
        "financing.tranches.0.interest_rate": .045,
        "exit.method": "cap_rate",
        "exit.cap_rate": .055,
        "exit.cost_rate": .02,
    }
    if building.get("approval_date"):
        values["meta.scheme"] = "hold"
    if "trade_price" in basis:
        values["acquisition.price"] = basis["trade_price"]
    elif basis:
        values["acquisition.price"] = round(basis["official_total"] * basis["multiplier"])
    floors = building["floors"]
    lodging_area = sum(floor["area_m2"] for floor in floors if "숙박" in floor.get("use", ""))
    lease_area = sum(floor["area_m2"] for floor in floors)
    operations = {
        asset: {"area_m2": lease_area * .7, "monthly_rent_per_pyeong": rent,
                "vacancy": .1, "expense_rate": .15}
        for asset, rent in RENT.items()
    }
    operations["hotel"] = {"adr": 120_000, "occupancy": .7, "expense_rate": .38}
    if lodging_area:
        operations["hotel"]["rooms"] = int(lodging_area / 30)
    return {"source": "추정", "values": values, "purchase_basis": basis,
            "construction_cost": CONSTRUCTION_COST, "operations": operations}
