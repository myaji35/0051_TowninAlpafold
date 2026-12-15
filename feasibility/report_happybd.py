"""Render the formal HappyBD evaluation using the existing calculation and print paths."""

import re
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path

from .heights import HEIGHT_LABELS, height_display, verified_height
from .calc import calculate
from .fetch import cached_trade_prices, property_trade_code
from .ledgers import render_ledgers
from .registry import registry_evidence
from .model import load_property
from .pdf import print_pdf
from .render_form import CSS, _man as form_man, _num as form_num, _won as form_won, form_content
from .studio import analyze

KST = timezone(timedelta(hours=9))
YIELDS = {
    "before_interest_on_cost_pct": "이자 전 / 총사업비",
    "after_interest_on_cost_pct": "이자 후 / 총사업비",
    "after_interest_on_equity_pct": "이자 후 / 자기자본",
}
PRIVATE_KEY = re.compile(
    r"tel|phone|mobile|contact|e_?mail|owner|holder|creditor|debtor|resident|rrn|birth"
    r"|author|memo|note|remark|photo|client|mortgage|customer|registry|personal|lender|borrower|applicant"
    r"|소유자|채권자|채무자|저당권자|연락처|전화|이메일|고객|의뢰인|주민등록",
    re.IGNORECASE,
)
PRIVATE_VALUE = re.compile(
    r"(?<!\d)(?:\d{6}[-. ]?[1-8]\d{6}"
    r"|(?:\(?(?:0(?:1[016789]|2|[3-6][1-5]|70|80))\)?"
    r"|\+82[-. ]?(?:1[016789]|2|[3-6][1-5]|70|80))[-. ]?\d{3,4}[-. ]?\d{4})(?!\d)"
)


def public_property(data):
    """Remove private fields and free-text personal identifiers."""
    def private_text(value):
        return isinstance(value, str) and PRIVATE_VALUE.search(value)

    def clean(value):
        if isinstance(value, dict):
            return {key: clean(item) for key, item in value.items()
                    if not PRIVATE_KEY.search(key) and not private_text(key) and not private_text(item)}
        if isinstance(value, list):
            return [clean(item) for item in value if not private_text(item)]
        return value

    result = clean(data)
    # Keep the verification result, never the original free-text parcel note.
    site = data.get("site") or {}
    for key in HEIGHT_LABELS:
        if key not in site:
            continue
        result["site"][key] = verified_height(site, key)
        if result["site"][key] is not None:
            result["site"]["source"][key]["note"] = "필지별 근거 확인"
    registry = registry_evidence(data.get("registry"), include_masks=False)
    if registry:
        result["registry"] = registry
    for index, loan in enumerate((result.get("financing") or {}).get("tranches", []), 1):
        if isinstance(loan, dict):
            loan["name"] = f"대출 {index}"
    return result


def _text(value):
    return escape(str(value)) if value is not None and value != "" else "미확인"


def _number(value, unit="", digits=2):
    return f"{value:,.{digits}f}{unit}" if type(value) in (int, float) else "미산출"


def _won(value):
    return form_won(value, digits=2) or "미산출"


def _per_pyeong(value):
    return form_man(value, "만원/평") or "미산출"


def _pct(value):
    return form_num(value, "%") or "미산출"


def _table(headers, rows):
    head = "".join(f'<th scope="col">{_text(value)}</th>' for value in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{_text(value)}</td>" for value in row) + "</tr>" for row in rows
    )
    return f'<table class="report-table"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>'


def _facts(rows):
    return _table(("항목", "평가 내용"), rows)


def _section(title, body, css=""):
    return f'<section class="report-section {css}"><h2>{title}</h2>{body}</section>'


def _list(items, empty):
    return ("<ul>" + "".join(f"<li>{_text(item)}</li>" for item in items) + "</ul>"
            if items else f"<p>{empty}</p>")


def _summary(result):
    warnings = result["warnings"]
    rate = result["yields"]["after_interest_on_equity_pct"]
    if rate is None:
        judgement = "자기자본 수익률을 산출할 수 없어 자금 구조 확인이 필요합니다."
    elif rate <= 0:
        judgement = "이자 후 자기자본 수익률이 0% 이하이므로 수익 가정을 재검토해야 합니다."
    elif warnings:
        judgement = "이자 후 자기자본 수익률은 양수이며 검산 사항 확인 후 판단해야 합니다."
    else:
        judgement = "이자 후 자기자본 수익률은 양수이며 현장 및 사업 가정 확인이 필요합니다."
    return _facts([
        ("총사업비", _won(result["costs"]["total"])),
        ("자기자본", _won(result["equity"])),
        ("연 순수익", _won(result["annual"]["net"])),
        *((f"수익률 · {label}", _pct(result["yields"][key])) for key, label in YIELDS.items()),
        ("총 매각차익", _won((result.get("exit") or {}).get("gross_profit"))),
    ]) + f"<p><strong>판단</strong> {judgement} (검산 {len(warnings)}건)</p>"


def _comparison(rows):
    if not rows:
        return "<p>비교 자료 없음</p>"
    return _table(("안", "총사업비", "자기자본", "연 순수익", *YIELDS.values(), "총 매각차익"), [
        (row["scenario"], _won(row["total"]), _won(row["equity"]), _won(row["annual_net"]),
         *(_pct(row["yields"].get(key)) for key in YIELDS), _won(row["exit_profit"])) for row in rows
    ])


def _trades(trades):
    if trades.get("reason"):
        return f'<p>{_text(trades["reason"])}</p>'
    body = _facts([
        ("거래 표본", f'{trades["count"]}건 · {" ~ ".join(trades["period"])}'),
        ("토지 평당가 중위값", _per_pyeong(trades["median"])),
        ("토지 평당가 25~75백분위", f'{_per_pyeong(trades["q1"])} ~ {_per_pyeong(trades["q3"])}'),
        ("이 물건 매입 평당가", _per_pyeong(trades["purchase_unit_price"])),
        ("이 물건 매각 평당가", _per_pyeong(trades["exit_unit_price"])),
    ])
    recent = [row for row in trades["recent_trades"] if row["land_area_m2"] >= 33]
    if recent:
        body += "<h3>최근 건물 통째 거래</h3>" + _table(("거래일", "대지면적", "평당가", "용도"), [
            (row["date"], _number(row["land_area_m2"], "㎡"), _per_pyeong(row["unit_price"]), row["use"])
            for row in recent
        ])
    return body


def _district(district):
    if district["status"] != "available":
        return f'<p>{_text(district.get("message"))}</p>'
    body = "<p>수집한 상가 자료를 기준으로 물건 좌표에서 직선거리를 계산했습니다.</p>"
    for radius in district["radii"]:
        body += f'<h3>반경 {_text(radius["radius_m"])}m</h3>' + _facts([
            ("전체 업소", radius["total"]), ("음식 비중", _pct(radius["food_share_pct"])),
            ("소매 비중", _pct(radius["retail_share_pct"])), ("경쟁 숙박업소", radius["lodging_count"]),
        ])
        for key, label in (("large", "대분류 상위 업종"), ("medium", "중분류 상위 업종")):
            if radius[key]:
                body += f"<h3>{label}</h3>" + _table(("업종", "업소 수", "비중"), [
                    (item["name"], item["count"], _pct(item["share_pct"])) for item in radius[key]
                ])
        if radius["nearest_lodging"]:
            body += "<h3>가까운 숙박업소</h3>" + _table(("상호", "거리"), [
                (item["name"], _number(item["distance_m"], "m", 0)) for item in radius["nearest_lodging"]
            ])
    return body


def _permitting(permit, lodging):
    body = _facts([
        ("용도지역", permit["zoning"]),
        ("건폐율 한도", _pct(permit["coverage_limit_pct"])),
        ("이 물건 건폐율" + (" (추정)" if permit["coverage_estimated"] else ""), _pct(permit["coverage_pct"])),
        ("법정 용적률", _pct(permit["far_base_pct"])),
        ("허용 용적률 한도", _pct(permit["far_limit_pct"])),
        ("이 물건 용적률", _pct(permit["far_pct"])),
        *((label, permit["height_display"][key]) for key, label in HEIGHT_LABELS.items()),
    ])
    body += f'<h3>{_text(lodging["title"])}</h3>' + _facts([
        ("현재 용도", "신축 계획" if lodging["new_build"] else
         " · ".join(use or "미확인" for use in lodging["current_uses"])),
        ("계획 객실 수", _number(lodging["rooms"], "실", 0)),
        ("층별 객실당 면적 추정", " · ".join(
            f'{floor["floor"]} {_number(floor["gross_area_per_room_m2"], "㎡")}'
            for floor in lodging["room_floors"]
        )),
    ])
    if lodging["room_counts_differ"]:
        body += "<p>계획 객실 수와 층별 합계가 달라 면적 추정값은 판정에 반영하지 않았습니다.</p>"
    body += _table(("업종", "판정·근거", "절차·요건"), [
        (row["name"], " · ".join([row["status"], *row["notes"], *row["basis"]]),
         " · ".join(filter(None, [" → ".join(row["procedures"]), row["facilities"],
                                  row["operator_requirements"]]))) for row in lodging["rows"]
    ])
    return body + _list([
        *lodging["site_checks"],
        *(f'{flag["name"]} · {flag["message"]} · {flag["basis"]}' for flag in lodging["designations"]),
    ], "추가 확인 사항 없음")


def _sources(data, result):
    refs = data.get("references") or {}
    sources = dict(refs.get("lookup_status") or {})
    site = data["site"]
    if result["trade_comparison"]["has_cache"]:
        code = property_trade_code(site.get("lawd_cd"), site.get("pnu"), site.get("parcel_address") or site["address"])
        sources["실거래가"] = (cached_trade_prices(code) if code else None) or {"source": "국토교통부 실거래가 캐시"}
    elif refs.get("trade_prices"):
        sources["실거래가"] = refs["trade_prices"]
    rows = [(name, source.get("source"), source.get("fetched_at"))
            for name, source in sources.items() if isinstance(source, dict)]
    if result["district"]["status"] == "available":
        rows.append(("상권", "소상공인시장진흥공단 상가(상권)정보 · 수집본", None))
    if data["meta"].get("source"):
        rows.append(("입력 자료", data["meta"]["source"], None))
    return (_table(("항목", "출처", "조회 시각"), rows) if rows else "<p>조회 시각과 출처가 기록된 자료 없음</p>")


REPORT_CSS = """
@page{
  size:A4 portrait;margin:13mm 6mm 12mm;
  @top-left{content:"HappyBD";font:700 9pt sans-serif;color:#111}
  @top-right{content:"__REPORT_NUMBER__";font:9pt sans-serif;color:#111}
  @bottom-center{content:counter(page) " / " counter(pages);font:9pt sans-serif;color:#111}
}
@page :first{@top-left{content:none}@top-right{content:none}}
body{color:#111}
.cover,.report-section:not(.worksheet){padding:5mm 8mm;font-size:10pt;line-height:1.45}
.cover{min-height:270mm;display:flex;flex-direction:column;padding-top:12mm}
.cover h1{text-align:left;font-size:27pt;margin:20mm 0 10mm;letter-spacing:-.03em}
.cover .brand{margin:0;padding-bottom:4mm;border-bottom:2px solid #111;font-size:22pt;font-weight:800}
.cover .formal{margin:auto 0 0;padding-top:4mm;border-top:1px solid #111}
.cover-metrics{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:3mm;margin:12mm 0}
.cover-metrics div{border:1px solid #111;padding:4mm;min-height:24mm}
.cover-metrics dt{font-weight:bold}
.cover-metrics dd{margin:2mm 0 0;font-size:19pt;font-weight:800;font-variant-numeric:tabular-nums}
.report-section{break-before:page}
.report-section h2,.report-section h3{break-after:avoid}
.report-section h2{font-size:15pt;margin:0 0 3mm}
.report-section h3{font-size:11pt;margin:4mm 0 2mm}
.report-table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
.report-table th,.report-table td{border:1px solid #444;padding:1.5mm;overflow-wrap:anywhere}
.report-table th{background:#eee;text-align:left}
.worksheet h2{font-size:11pt}
.worksheet .sheet,.worksheet .sheet th,.worksheet .sheet td,.worksheet .sheet tbody{border-color:#444}
.worksheet .sheet th,.worksheet .sheet .remark,.worksheet .sheet .callout,.worksheet .media-frame{background:#eee}
.worksheet .form *{color:#111}
@media print{.worksheet .form{height:263mm}}
"""


def render_report(data, result=None, *, number, evaluated_at=None, comparison=()):
    """Create a standalone A4 HTML evaluation from a property and its analysis."""
    data = public_property(data)
    result = analyze(data) if result is None else result
    if "error" in result:
        raise ValueError(result["error"])
    evaluated_at = evaluated_at or datetime.now(KST)
    date = evaluated_at.date().isoformat()
    metrics = (
        ("총사업비", _won(result["costs"]["total"])),
        ("자기자본 수익률(이자 후)", _pct(result["yields"]["after_interest_on_equity_pct"])),
        ("매각차익", _won((result.get("exit") or {}).get("gross_profit"))),
    )
    metric_boxes = "".join(f"<div><dt>{label}</dt><dd>{value}</dd></div>" for label, value in metrics)
    cover = (
        '<section class="cover"><p class="brand">HappyBD</p>'
        '<h1>부동산 물건 타당성 평가서</h1>' + _facts([
            ("물건명", data["meta"]["project_name"]), ("주소", data["site"]["address"]),
            ("평가일", date), ("평가 번호", number),
        ]) + f'<dl class="cover-metrics">{metric_boxes}</dl>'
        '<p class="formal">정식 평가 · 본 평가서는 공공데이터와 의뢰 자료 기반이며 현장 확인이 필요합니다</p>'
        '</section>'
    )
    css_number = re.sub(r"[^A-Za-z0-9-]", lambda match: f"\\{ord(match[0]):x} ", str(number))
    sheet, _ = form_content(data, calculate(load_property(data)), result["warnings"], anonymous=True)
    warning_items = [f'{item["code"]} · {item["message"]}' for item in result["warnings"]]
    warnings = _list(warning_items, "검산 경고 없음") + "<p>입력 가정, 원본 자료 및 현장 조건을 확인해 주세요.</p>"
    sources = _sources(data, result) + (
        f"<p>평가서 작성 시각 {_text(evaluated_at.isoformat(timespec='seconds'))}</p>"
        "<p>투자 판단과 그 결과에 대한 책임은 투자자에게 있습니다. 공공데이터는 조회 당시 자료이며 "
        "이후 변경되거나 현황과 다를 수 있습니다. 투자 전 현장과 최신 공적 자료를 확인해야 합니다.</p>"
    )
    print_css = REPORT_CSS.replace("__REPORT_NUMBER__", css_number)
    return "".join([
        '<!doctype html><html lang="ko"><meta charset="utf-8"><title>HappyBD 평가서</title>',
        f"<style>{CSS}{print_css}</style><body>", cover,
        _section("한눈 요약", _summary(result)),
        _section("원본 자료표", sheet, "worksheet"),
        _section("안 비교", _comparison(comparison)),
        _section("주변 실거래 시세", _trades(result["trade_comparison"])),
        _section("상권분석", _district(result["district"])),
        _section("용도변경·인허가 판정", _permitting(
            {**result["permitting"], "height_display": height_display(data["site"])}, result["lodging_review"])),
        _section("공적 장부 근거", render_ledgers(data, report=True)),
        _section("검산 경고와 확인 필요 사항", f'<div class="checks">{warnings}</div>'),
        _section("자료 출처·조회 시각과 면책", sources), "</body></html>",
    ])


def write_report_pdf(data, pdf_path, *, number, comparison=()):
    """Print the formal report beside its temporary HTML input."""
    html_path = Path(pdf_path).with_suffix(".html")
    html_path.write_text(render_report(data, number=number, comparison=comparison), encoding="utf-8")
    print_pdf(html_path, pdf_path)
