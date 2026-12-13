"""Import MZ feasibility worksheets using labeled sections and relative columns."""

import argparse
import json
import math
import re
from pathlib import Path

from .calc import M2_PER_PYEONG
from .model import load_property

WON_PER_EOK = 100_000_000
WON_PER_MAN = 10_000
LOCATIONS = {
    "낙원동 150-1": ("pagoda", 37.5717, 126.9887),
    "역삼동 706-12": ("yeoksam-goodpeople", 37.5045, 127.0480),
    "역삼동 678-8": ("yeoksam-hotel", 37.5003, 127.0365),
    "신림동 1655-13": ("sillim-white-tower", 37.4846, 126.9015),
}
SCENARIO_SLUGS = {
    "단순리모델링": "remodel",
    "2개층수직증축": "vertical-extension",
    "토지분할후 개발A건물": "split-a",
    "토지분할후 개발B건물": "split-b",
    "역삼역": "yeoksam",
}

PRIVATE_TEXT = re.compile(
    r"0\d{1,2}-\d{3,4}-\d{4}|\d{6}-\d?|채권최고액|소유자|소유권|지분|상속|임차인"
)
PRIVATE_ROW = re.compile(r"(?:갑구|을구|고객정보)(?:[:：].*)?|TEL[:：]?", re.IGNORECASE)
REDACTED = "[개인정보 제외]"
MONTHLY_SUMMARY_ROWS = 6


def normalize(value):
    return "".join(value.split()) if isinstance(value, str) else ""


def _public_text(value):
    return REDACTED if PRIVATE_TEXT.search(normalize(value)) else value


def _cell(sheet, row, col):
    if 0 <= row < sheet.nrows and 0 <= col < sheet.ncols:
        try:
            return sheet.cell_value(row, col)
        except IndexError:  # xlrd can expose ragged rows.
            pass
    return None


class _PublicSheet:
    def __init__(self, sheet):
        self.sheet = sheet
        self.nrows = sheet.nrows
        self.ncols = sheet.ncols
        self.public_widths = {}

    def _public_width(self, row):
        first = normalize(_cell(self.sheet, row, 0))
        if PRIVATE_ROW.fullmatch(first):
            return 0
        for col in range(1, self.ncols):
            if re.fullmatch(r"TEL[:：]?", normalize(_cell(self.sheet, row, col)), re.I):
                # The published template puts the address and TEL in separate
                # blocks on the same row.
                return col if first == "주소" and col > 2 else 0
        return self.ncols

    def cell_value(self, row, col):
        if not (0 <= row < self.nrows and 0 <= col < self.ncols):
            return None
        if row not in self.public_widths:
            self.public_widths[row] = self._public_width(row)
        if col < self.public_widths[row]:
            return _cell(self.sheet, row, col)
        return None

    def cell_format(self, row, col):
        book = getattr(self.sheet, "book", None)
        if book is None or not book.formatting_info or self.cell_value(row, col) is None:
            return ""
        xf = book.xf_list[self.sheet.cell_xf_index(row, col)]
        return book.format_map[xf.format_key].format_str


def find_label(sheet, pattern, *, start=0, stop=None, column=None):
    """Locate a full label, ignoring embedded spaces and line breaks."""
    columns = range(sheet.ncols) if column is None else (column,)
    for row in range(max(0, start), sheet.nrows if stop is None else min(stop, sheet.nrows)):
        for col in columns:
            if re.fullmatch(pattern, normalize(_cell(sheet, row, col))):
                return row, col
    return None


def _required(sheet, pattern, **bounds):
    position = find_label(sheet, pattern, **bounds)
    if position is None:
        raise ValueError(f"MZ 자료표 필수 항목 누락 ({pattern})")
    return position


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _numeric(value, label):
    if not _number(value):
        raise ValueError(f"MZ 자료표 필수 항목 값 누락 또는 숫자 아님 ({label})")
    return value


def _ratio(value, label, *, cell_format="", scale=1):
    if isinstance(value, str):
        percentages = re.findall(r"(-?\d+(?:\.\d+)?)\s*%", value)
        if percentages:
            return float(percentages[-1]) * (scale / 100)
    value = _numeric(value, label)
    # Excel stores ordinary percentage formats as fractions. Quoted or
    # escaped percent signs display the numeric value without scaling it.
    format_tokens = re.sub(r'"[^"]*"|\\.', "", cell_format)
    if "%" not in format_tokens and (value > 1 or "%" in label or "%" in cell_format):
        return value * (scale / 100) if scale != 1 else value / 100
    return value * scale


def _slug(value):
    return re.sub(r"[^\w]+", "-", value.lower()).strip("-").replace("_", "-")


def _floors(sheet, first, stop, new_build):
    floors = {}
    name = None
    for row in range(first, stop):
        label, area, second, current, planned = (_cell(sheet, row, col) for col in range(5))
        if _number(label):
            name = None
            continue
        label = normalize(label)
        if label:
            match = re.fullmatch(r"(?:증축)?((?:지(?:하)?)?\d+)층?", label)
            if not match:
                name = None
                continue
            name = match[1].replace("지하", "지") + "층"
        elif (not (normalize(current) or normalize(planned))
              or any(re.fullmatch(r"(?:총계|합계|소계|계)", normalize(value))
                     for value in (second, current, planned))):
            continue
        if name is None or not _number(area) or area <= 0:
            continue
        floor = floors.setdefault(name, {
            "name": name, "level": "below" if name.startswith("지") else "above",
            "area_m2": 0, "source": {},
        })
        floor["area_m2"] += area
        for key, value in (("current_use", "" if new_build else current),
                           ("planned_use", current if new_build else planned)):
            if isinstance(value, str) and value.strip():
                uses = floor["source"].setdefault(key, [])
                public = _public_text(value.strip())
                if public not in uses:
                    uses.append(public)
        plan = _public_text(current if new_build else planned)
        rooms = re.search(r"객실-?(\d+)", normalize(plan))
        units = re.search(r"오피스텔.*?(\d+)ea", normalize(plan))
        for key, count in (("rooms", rooms), ("units", units)):
            if count:
                floor[key] = floor.get(key, 0) + int(count[1])
    for floor in floors.values():
        uses = floor["source"]
        floor["use"] = " · ".join(uses.get("planned_use") or uses.get("current_use") or ["미기재"])
    return list(floors.values())


def import_sheet(sheet):
    """Return (filename, property mapping) for one MZ scenario."""
    # The two published 토지분할 titles contain 지분 across a word boundary.
    scenario = sheet.name if sheet.name in SCENARIO_SLUGS else _public_text(sheet.name)
    sheet = _PublicSheet(sheet)
    cell = sheet.cell_value

    def row(pattern, **bounds):
        return _required(sheet, pattern, **bounds)[0]

    def number(r, c, label):
        return _numeric(cell(r, c), label)

    def read_number(pattern, offset, **bounds):
        r, c = _required(sheet, pattern, **bounds)
        return number(r, c + offset, pattern)

    def read_text(pattern, offset):
        r, c = _required(sheet, pattern, column=0)
        value = cell(r, c + offset)
        if not normalize(value):
            raise ValueError(f"MZ 자료표 필수 항목 문자 값 누락 ({pattern})")
        return _public_text(value.strip())

    def ratio(r, c, label, *, scale=1):
        return _ratio(cell(r, c), label, cell_format=sheet.cell_format(r, c), scale=scale)

    project = read_text("프로젝트명", 2)
    purpose = read_text("개발목적", 2)
    address = read_text("주소", 2)
    location = next((point for lot, point in LOCATIONS.items()
                     if re.search(rf"(?<![\w-]){re.escape(lot)}(?:번지)?(?![\w-])", address)), None)
    key = location[0] if location else _slug(address)
    site = {"address": address, "parcels": []}
    if location:
        site.update(latitude=location[1], longitude=location[2],
                    source={"latitude": "수기·근사", "longitude": "수기·근사"})
    land = row("토지", column=0)
    for r in range(land, row("계", start=land + 1, column=1)):
        lot, area = cell(r, 1), cell(r, 2)
        if isinstance(lot, str) and _number(area):
            lot = _public_text(lot.strip())
            if re.fullmatch(r"(?:[가-힣]+\s+)?\d+(?:-\d+)?(?:번지)?", lot):
                site["parcels"].append({
                    "lot": lot.split()[-1].removesuffix("번지"), "area_m2": area, "source": "수기",
                })

    area_row = row("(?:증축후)?연면적", column=0)
    zoning = read_text("지역/지구", 1)
    site["zoning"] = zoning.split(",")[0].strip()
    district = re.search(r"지구단위계획\([^)]*\)", zoning)
    plan = find_label(sheet, "지구단위계획", start=land, stop=area_row, column=5)
    if district:
        site["district_plan"] = district[0]
    constraints = _public_text(cell(plan[0], plan[1] + 1)) if plan else None
    if isinstance(constraints, str):
        for key_name, pattern in (
            ("coverage_limit_pct", r"건폐[율울]\s*(\d+(?:\.\d+)?)%"),
            ("far_base_pct", r"기준\s*(\d+(?:\.\d+)?)%"),
            ("far_limit_pct", r"허용\s*(\d+(?:\.\d+)?)%"),
            ("height_limit_m", r"높이\s*(\d+(?:\.\d+)?)\s*[Mm]"),
        ):
            match = re.search(pattern, constraints)
            if match:
                site[key_name] = float(match[1])

    floor_start = row(r"지(?:하)?\d+층?|1층", start=area_row + 1, column=0)
    coverage_row = row("건폐율", start=floor_start, column=0)
    new_build = "신축" in purpose
    floors = _floors(sheet, floor_start, coverage_row, new_build)
    footprint_row = row(r"건축면적(?:[（(]?(?:평|㎡)[）)]?)?", start=coverage_row, column=0)
    coverage = ratio(coverage_row, 1, "건폐율", scale=100)
    far_row, far_col = _required(sheet, "용적[율률]", start=coverage_row, stop=coverage_row + 2)
    far = ratio(far_row, far_col + 1, "용적률", scale=100)
    footprint = number(footprint_row, 1, "건축면적")
    adjacent = cell(footprint_row, 2)
    # Prefer the label and unit headers before falling back to the old layout.
    unit_sources = (normalize(cell(footprint_row, 0)), normalize(adjacent),
                    normalize(cell(footprint_row - 1, 1)), sheet.cell_format(footprint_row, 1))
    unit = next((match[0] for source in unit_sources if (match := re.search(r"㎡|평", source))), None)
    footprint_m2 = footprint
    if unit == "평" or (unit is None and not _number(adjacent)):
        footprint_m2 *= M2_PER_PYEONG

    purchase_row = row("부동산금액", column=0)
    cost_start = row("호[텔탤](?:시설|예상)공사비", start=purchase_row, column=0)
    cost_end = row("사업비계", start=cost_start, column=1)
    tax_row, tax_col = _required(sheet, r"취득세(?:\(%\)|%)?", start=purchase_row,
                                 stop=cost_end, column=1)
    tax = ratio(tax_row, tax_col + 1, normalize(cell(tax_row, tax_col)))
    work = [(cell(r, 1), cell(r, 2) * WON_PER_MAN)
            for r in range(cost_start, cost_end)
            if all(_number(cell(r, c)) and cell(r, c) > 0 for c in (1, 2, 3))]
    work_area = sum(area for area, _ in work)
    work_cost = sum(area * rate for area, rate in work)

    income_row = row("수입", start=cost_end, column=0)
    interest = row("-금융이자", start=income_row, column=0)
    summary_stop = interest + MONTHLY_SUMMARY_ROWS + 1
    tranches = [{"name": "부동산담보대출", "amount": number(interest, 1, "금융이자") * WON_PER_EOK,
                 "interest_rate": ratio(interest, 2, "금융이자")}]
    tourism = find_label(sheet, "관광기금", start=income_row, stop=summary_stop, column=0)
    loan_rows = []
    if tourism:
        loan_rows.append(tourism[0])
        if not normalize(cell(tourism[0] + 1, 0)) and not _number(cell(tourism[0] + 1, 0)):
            loan_rows.append(tourism[0] + 1)
    elif (find_label(sheet, "관광기금", start=purchase_row, stop=cost_end, column=5)
          and not cell(interest + 1, 0)
          and "시설자금" in sheet.cell_format(interest + 1, 1)):
        # MZ's legacy operating table puts the loan label in the amount format.
        loan_rows.append(interest + 1)
    for r in loan_rows:
        amount, monthly = cell(r, 1), cell(r, 3)
        if not (_number(amount) and amount > 0 and _number(monthly) and monthly > 0):
            continue
        rate = ratio(r, 2, "관광기금")
        if rate > 0:
            tranches.append({"name": "관광기금", "amount": amount * WON_PER_EOK,
                             "interest_rate": rate})
            break

    rooms = int(number(income_row, 1, "수입 객실 수"))
    hotel_rooms = re.search(r"호텔객실(\d+)실", normalize(_public_text(cell(income_row, 2))))
    medical = find_label(sheet, r"1\.메디컬임대수익예상", start=income_row, stop=interest, column=0)
    if medical:
        floor = next((floor for floor in floors if "메디컬" in floor["use"]), None)
        management = cell(medical[0], 3)
        if floor is not None and _number(management):
            floor["revenue"] = {"kind": "lease", "monthly_rent_per_pyeong": 0, "vacancy": 0,
                                "monthly_management_income": management * WON_PER_MAN}
    exit_row = row("매각금액", start=income_row, stop=interest, column=5)
    before_row = row(r"월수익\(금융이자(?:제외|미산정)\)|\(금융이자공제안된수익\)",
                     start=max(income_row, interest - MONTHLY_SUMMARY_ROWS), stop=summary_stop,
                     column=1)
    net_row = row(r"월수익(?:\(금융이자공제한수익\))?", start=interest + 1,
                  stop=summary_stop, column=1)
    occupancy = "◐?(?:OCC|가동[율률])"
    occ_row = row(occupancy, start=income_row, stop=summary_stop, column=5)
    total_area = number(area_row, 1, "연면적")
    declared = {
        "total_area_m2": total_area, "above_area_pyeong": number(area_row, 3, "지상 연면적"),
        "below_area_pyeong": number(area_row, 4, "지하 연면적"), "coverage_pct": coverage, "far_pct": far,
        "rooms": int(hotel_rooms[1]) if hotel_rooms else rooms,
        "metrics": {
            "ADR": read_number("◐ADR", 1, start=income_row, stop=summary_stop, column=5) * WON_PER_MAN,
            "ARR": read_number("◐ARR", 1, start=income_row, stop=summary_stop, column=5) * WON_PER_MAN,
            "사업비 계": number(cost_end, 3, "사업비계") * WON_PER_EOK,
            "월수익": number(net_row, 3, "월수익") * WON_PER_MAN,
            "월 수익(금융이자제외)": number(before_row, 3, "월수익(금융이자제외)") * WON_PER_MAN,
        },
        "yield_pct": ratio(occ_row, 4, "수익률", scale=100),
        "exit_profit": read_number(r"매각이익\(매각금액-총사업비\)", 3, start=exit_row, stop=interest, column=5) * WON_PER_EOK,
        "exit_price_per_pyeong": number(exit_row, 7, "매각금액(평당)") * WON_PER_MAN,
        "exit_basis": "land",
    }
    if hotel_rooms:
        declared["units"] = rooms - int(hotel_rooms[1])
    data = {
        "meta": {"project_name": project, "project_key": key, "scenario": scenario,
                 "purpose": purpose, "company": "(주)엠지그룹", "source": "MZ 프로젝트 타당성분석 자료표",
                 "asset_type": "hotel", "scheme": "develop" if new_build else "remodel"},
        "site": site,
        "building": {"floors": floors, "footprint_m2": footprint_m2, "total_area_m2": total_area,
                     "coverage_pct": coverage, "far_pct": far},
        "acquisition": {"price": number(purchase_row, 3, "부동산금액") * WON_PER_EOK, "tax_rate": tax},
        "construction": {"area_pyeong": work_area, "cost_per_pyeong": work_cost / work_area if work_area else 0},
        "financing": {"tranches": tranches, "equity": read_number("총자기자본금", 3, start=purchase_row, stop=cost_end, column=5) * WON_PER_EOK},
        "operation": {"revenue": {"kind": "hotel", "rooms": rooms,
                                  "adr": read_number(r"객단가(?:\(ARR\))?", 1, start=income_row, stop=interest, column=1) * WON_PER_MAN,
                                  "occupancy": ratio(occ_row, 6, "가동률")},
                      "expense_rate": ratio(row("월운영비", start=income_row, stop=interest, column=1), 2, "월운영비")},
        "exit": {"method": "price", "price": number(exit_row, 8, "매각금액") * WON_PER_EOK},
        "declared": declared,
    }
    if medical and any(floor.get("revenue", {}).get("kind") == "lease" for floor in floors):
        data["operation"]["expense_scope"] = "hotel"
    load_property(data)
    return f"mz_{key}_{SCENARIO_SLUGS.get(scenario, _slug(scenario))}.json", data


class XlrdUnavailable(ImportError):
    pass


def import_workbook(body):
    """Read uploaded bytes in memory using the same public columns as the CLI."""
    try:
        import xlrd
    except ImportError as error:
        raise XlrdUnavailable from error

    with xlrd.open_workbook(file_contents=body, on_demand=True, formatting_info=True) as book:
        properties = [import_sheet(sheet)[1] for sheet in book.sheets()]
    if not properties:
        raise ValueError("자료표 시트 없음")
    return properties


def main():
    parser = argparse.ArgumentParser(description="MZ 타당성분석 자료표를 물건 JSON으로 변환합니다.")
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    try:
        import xlrd
    except ImportError:
        parser.error("엑셀을 읽으려면 xlrd가 필요합니다.")

    presets = {}
    for path in args.files:
        with xlrd.open_workbook(path, on_demand=True, formatting_info=True) as book:
            for sheet in book.sheets():
                name, data = import_sheet(sheet)
                if name in presets:
                    parser.error(f"중복 프리셋 파일명 ({name})")
                presets[name] = data
    args.out.mkdir(parents=True, exist_ok=True)
    for name, data in presets.items():
        (args.out / name).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(name)


if __name__ == "__main__":
    main()
