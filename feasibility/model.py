"""JSON input and validation for property feasibility reports."""

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from types import UnionType
from typing import Literal, Mapping, Union, get_args, get_origin

from .registry import land_evidence, registry_evidence

@dataclass
class Meta:
    project_name: str
    asset_type: Literal["hotel", "office", "retail", "residential", "other"]
    scheme: Literal["develop", "remodel", "hold"]
    date: str | None = None
    author: str | None = None
    company: str | None = None
    purpose: str | None = None
    slug: str | None = None
    client: str | None = None
    contact: str | None = None
    source: str | None = None
    note: str | None = None
    scenario: str | None = None
    project_key: str | None = None


@dataclass
class Parcel:
    lot: str
    area_m2: float
    official_price_per_m2: float | None = None
    land_category: str | None = None
    source: str | dict | None = None
    year: int | None = None


@dataclass
class Site:
    address: str
    parcels: list[Parcel]
    zoning: str | None = None
    district_plan: str | None = None
    coverage_limit_pct: float | None = None
    far_base_pct: float | None = None
    far_limit_pct: float | None = None
    height_base_m: float | None = None
    height_limit_m: float | None = None
    latitude: float | None = None
    longitude: float | None = None
    photo: str | None = None
    source: dict = field(default_factory=dict)
    districts: str | None = None
    pnu: str | None = None
    lawd_cd: str | None = None
    parcel_address: str | None = None
    remark: str | None = None


@dataclass
class Revenue:
    kind: Literal["hotel", "lease", "sale"]
    rooms: int | None = None
    adr: float | None = None
    days: int = 30
    occupancy: float | None = None
    area_m2: float | None = None
    monthly_rent_per_pyeong: float | None = None
    monthly_management_income: float = 0
    vacancy: float | None = None
    price_per_pyeong: float | None = None
    sale_rate: float | None = None
    sale_cost: float = 0
    source: dict = field(default_factory=dict)


@dataclass
class Floor:
    name: str
    level: Literal["above", "below"]
    area_m2: float
    use: str
    rooms: int | None = None
    units: int | None = None
    lease_area_m2: float | None = None
    revenue: Revenue | None = None
    source: dict = field(default_factory=dict)


@dataclass
class Building:
    floors: list[Floor]
    parking: int | None = None
    elevators: int | None = None
    approval_date: str | None = None
    footprint_m2: float | None = None
    main_use: str | None = None
    total_area_m2: float | None = None
    coverage_pct: float | None = None
    far_pct: float | None = None
    above_floors: int | None = None
    below_floors: int | None = None
    source: dict = field(default_factory=dict)


@dataclass
class Acquisition:
    price: float
    tax_rate: float = 0.046
    other_cost: float = 0


@dataclass
class Construction:
    cost_per_pyeong: float = 0
    area_m2: float | None = None
    area_pyeong: float | None = None
    design_rate: float = 0
    supervision_rate: float = 0
    contingency_rate: float = 0


@dataclass
class Tranche:
    name: str
    interest_rate: float
    amount: float | None = None
    ratio: float | None = None
    balance: float | None = None


@dataclass
class Financing:
    tranches: list[Tranche] = field(default_factory=list)
    equity: float | None = None


@dataclass
class Operation:
    revenue: Revenue
    expense_rate: float | None = None
    monthly_expense: float | None = None


@dataclass
class Exit:
    method: Literal["price", "price_per_pyeong", "cap_rate"]
    price: float | None = None
    price_per_pyeong: float | None = None
    basis: Literal["land", "building"] | None = None
    cap_rate: float | None = None
    cost_rate: float | None = None
    tax_rate: float | None = None
    repay_debt: bool = True


@dataclass
class Declared:
    total_area_m2: float | None = None
    above_area_m2: float | None = None
    above_area_pyeong: float | None = None
    below_area_m2: float | None = None
    below_area_pyeong: float | None = None
    far_pct: float | None = None
    coverage_pct: float | None = None
    rooms: int | None = None
    units: int | None = None
    metrics: dict[str, float] = field(default_factory=dict)
    yield_pct: float | None = None
    exit_profit: float | None = None
    exit_price_per_pyeong: float | None = None
    exit_basis: Literal["land", "building"] | None = None
    source: dict = field(default_factory=dict)


@dataclass
class Property:
    meta: Meta
    site: Site
    building: Building
    acquisition: Acquisition
    construction: Construction
    financing: Financing
    operation: Operation
    exit: Exit | None
    declared: Declared
    registry: str | None = None
    input_dir: Path = field(default_factory=Path.cwd)
    references: dict = field(default_factory=dict)
    land_registry: dict | None = None
    registry_summary: dict | None = field(default=None, init=False)


def _validate(value, annotation, path):
    origin, args = get_origin(annotation), get_args(annotation)
    if origin in (Union, UnionType):
        for candidate in args:
            try:
                return _validate(value, candidate, path)
            except ValueError:
                pass
    elif origin is Literal:
        if value in args:
            return value
    elif origin is list and isinstance(value, list):
        return [_validate(item, args[0], f"{path}[{i}]") for i, item in enumerate(value)]
    elif origin is dict and isinstance(value, dict):
        for key, item in value.items():
            _validate(key, args[0], path)
            _validate(item, args[1], f"{path}.{key}")
        return value
    elif hasattr(annotation, "__dataclass_fields__") and isinstance(value, dict):
        return _read(annotation, value, path)
    elif annotation is float:
        if type(value) in (int, float) and math.isfinite(value):
            key = path.rsplit(".", 1)[-1]
            if key == "latitude" and -90 <= value <= 90:
                return value
            if key == "longitude" and -180 <= value <= 180:
                return value
            if key not in ("latitude", "longitude") and value >= 0:
                if not (key.endswith("_rate") or key in ("ratio", "occupancy", "vacancy")) or value <= 1:
                    return value
    elif type(value) is annotation:
        if annotation is not int or value >= 0:
            return value
    raise ValueError(f"{path}: 입력값의 형식 또는 범위가 올바르지 않습니다.")


def _read(cls, data, path):
    if not isinstance(data, dict):
        raise ValueError(f"{path}: JSON 객체가 필요합니다.")
    fields = cls.__dataclass_fields__
    result = {key: _validate(value, fields[key].type, f"{path}.{key}")
              for key, value in data.items() if key in fields}
    unknown = data.keys() - fields.keys()
    if unknown:
        raise ValueError(f"{path}: 알 수 없는 항목 {', '.join(sorted(unknown))}")
    try:
        return cls(**result)
    except TypeError as error:
        raise ValueError(f"{path}: 필수 항목이 빠졌습니다. {error}") from error


REVENUE_FIELDS = {
    "sale": ("price_per_pyeong", "sale_rate"),
    "hotel": ("adr", "occupancy"),
    "lease": ("monthly_rent_per_pyeong", "vacancy"),
}


def infer_revenue_kind(data, default_kind):
    if "kind" in data:
        return data["kind"]
    for kind, fields in REVENUE_FIELDS.items():
        candidates = fields if kind != "lease" else ("monthly_rent_per_pyeong",)
        if any(data.get(field) is not None for field in candidates):
            return kind
    return default_kind


def _revenue(data, default_kind, fallback=None):
    if not isinstance(data, dict):
        raise ValueError("revenue: JSON 객체가 필요합니다.")
    kind = infer_revenue_kind(data, default_kind)
    defaults = {}
    if fallback is not None and fallback.kind == kind:
        # Each override has its own quantity and fixed income or expense.
        defaults = {key: value for key, value in vars(fallback).items()
                    if key not in ("rooms", "area_m2", "monthly_management_income", "sale_cost", "source")}
        defaults["source"] = {key: value for key, value in fallback.source.items() if key in defaults and key not in data}
    result = _read(Revenue, {**defaults, "kind": kind, **data}, "revenue")
    if any(getattr(result, name) is None for name in REVENUE_FIELDS[result.kind]):
        raise ValueError(f"revenue: {result.kind} 수입의 필수 가정이 빠졌습니다.")
    if result.days < 1:
        raise ValueError("revenue: 운영 일수와 객실수를 확인하세요.")
    return result


def _optional_block(data, key):
    value = data.get(key)
    return {} if value is None else value


def load_property(path_or_dict):
    """Read a JSON file or mapping. Rates are fractions unless named *_pct."""
    input_dir = Path.cwd()
    if isinstance(path_or_dict, Mapping):
        data = dict(path_or_dict)
    else:
        path = Path(path_or_dict).resolve()
        input_dir = path.parent
        data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("물건 입력은 JSON 객체여야 합니다.")
    unknown = data.keys() - (Property.__dataclass_fields__.keys() - {"input_dir", "registry_summary"})
    if unknown:
        raise ValueError(f"알 수 없는 입력 항목: {', '.join(sorted(unknown))}")
    meta = _read(Meta, data.get("meta"), "meta")
    site = _read(Site, data.get("site"), "site")
    if not site.parcels or any(parcel.area_m2 <= 0 for parcel in site.parcels):
        raise ValueError("site.parcels: 양수 면적의 필지가 필요합니다.")
    if (site.latitude is None) != (site.longitude is None):
        raise ValueError("site: 위도와 경도를 함께 입력하세요.")
    operation_input = data.get("operation")
    if not isinstance(operation_input, dict):
        raise ValueError("operation: 운영 가정이 필요합니다.")
    default_kind = "hotel" if meta.asset_type == "hotel" else "lease"
    revenue = _revenue(operation_input.get("revenue"), default_kind)
    operation = _read(Operation, {**operation_input, "revenue": vars(revenue)}, "operation")
    building_input = data.get("building")
    if not isinstance(building_input, dict) or not isinstance(building_input.get("floors"), list):
        raise ValueError("building.floors: 층 목록이 필요합니다.")
    floors = []
    for item in building_input["floors"]:
        if not isinstance(item, dict):
            raise ValueError("building.floors: 층별 JSON 객체가 필요합니다.")
        floor = _read(Floor, {**item, "revenue": None}, "floor")
        if item.get("revenue") is not None:
            floor.revenue = _revenue(item["revenue"], revenue.kind, revenue)
        floors.append(floor)
    building = _read(Building, {**building_input, "floors": []}, "building")
    building.floors = floors
    construction = _read(Construction, _optional_block(data, "construction"), "construction")
    if construction.area_m2 is not None and construction.area_pyeong is not None:
        raise ValueError("construction: 공사 면적 단위를 하나만 입력하세요.")
    if (meta.scheme == "remodel" and construction.cost_per_pyeong
            and construction.area_m2 is None and construction.area_pyeong is None):
        raise ValueError("construction: 리모델링 공사 면적을 입력하세요.")
    financing = _read(Financing, _optional_block(data, "financing"), "financing")
    if any((loan.amount is None) == (loan.ratio is None) for loan in financing.tranches):
        raise ValueError("financing: 대출 금액이나 비율 중 하나를 입력하세요.")
    exit_plan = _read(Exit, data["exit"], "exit") if data.get("exit") is not None else None
    if exit_plan:
        if getattr(exit_plan, exit_plan.method) is None:
            raise ValueError("exit: 매각 방식에 맞는 가정이 필요합니다.")
        if exit_plan.method == "price_per_pyeong" and exit_plan.basis is None:
            raise ValueError("exit.basis: 토지평 또는 건물평 기준이 필요합니다.")
        if exit_plan.method == "cap_rate" and not exit_plan.cap_rate:
            raise ValueError("exit.cap_rate: 0보다 커야 합니다.")
    if operation.expense_rate is not None and operation.monthly_expense is not None:
        raise ValueError("operation: 월 운영비 또는 운영비율 중 하나를 입력하세요.")
    registry = data.get("registry")
    prop = Property(
        meta, site, building, _read(Acquisition, data.get("acquisition"), "acquisition"),
        construction, financing, operation, exit_plan, _read(Declared, _optional_block(data, "declared"), "declared"),
        None if isinstance(registry, dict) else _validate(registry, str | None, "registry"), input_dir,
        _validate(_optional_block(data, "references"), dict, "references"),
    )
    prop.land_registry = land_evidence(data.get("land_registry"))
    prop.registry_summary = registry_evidence(registry)
    return prop
