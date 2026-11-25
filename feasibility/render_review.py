"""Render the multi-page property review using the existing report styles."""

import re

from .render import _cell, _document, _grid, _lookup_notes, _plain, _registry_report, _rows, _section, _table, _warning_value

TITLE = "1차 타당성 검토 양식"
REVIEW_CSS = """
<style>
.review > section { border:0; margin-bottom:8px; }
.review > section > h2 { font-size:13px; }
.review .review-block { margin-top:4px; }
.review .review-block h2 { background:#e4f1f3; color:#132c32; }
.review th { overflow-wrap:anywhere; }
.review td { overflow-wrap:anywhere; }
.review .checks { break-before:auto; }
@media print {
  .review > section + section { break-before:page; }
  .review .review-block { page-break-inside:avoid; break-inside:avoid; }
  .review tr { break-inside:avoid; }
}
</style>
"""


def _format(value, label=""):
    if isinstance(value, bool):
        return "예" if value else "아니오"
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        if re.search(r"(?<!\w)원(?!\w)", label):
            return f"{value:,.0f}"
        return f"{value:,.2f}".rstrip("0").rstrip(".")
    if isinstance(value, dict):
        return " · ".join(str(_format(item, label)) for item in value.values())
    if isinstance(value, list):
        return " / ".join(str(_format(item, label)) for item in value)
    return value


def _value(cell):
    return _format(cell["value"], cell["label"]), cell["source"]


def _cell_row(cell):
    return cell["label"], *_value(cell)


def _review_table(columns, rows):
    if all(len(row) == len(columns) for row in rows):
        return _table(columns, (map(_value, row) for row in rows))
    header = "".join(f"<th scope='col'>{_plain(label)}</th>" for label in columns)
    body = []
    for row in rows:
        cells = [f"<td>{_cell(*_value(cell))}</td>" for cell in row[:-1]]
        span = len(columns) - len(row) + 1
        cells.append(f'<td colspan="{span}">{_cell(*_value(row[-1]))}</td>')
        body.append("<tr>" + "".join(cells) + "</tr>")
    return f"<table><thead><tr>{header}</tr></thead><tbody>{''.join(body)}</tbody></table>"


def _block(block, purchase):
    title = block["title"]
    if "registry" in block:
        body = _registry_report(block["registry"], purchase)
    elif "columns" in block:
        body = _review_table(block["columns"], block["rows"])
    else:
        body = _rows(map(_cell_row, block["cells"]))
    if "intro" in block:
        intro = block["intro"]
        body = f'<p>{_plain(intro["label"])}: {_cell(*_value(intro))}</p>' + body
    return _section(_plain(title), body, "review-block")


def _checks(warnings):
    if not warnings:
        return _section("검산 경고", "<p>표시할 검산 경고가 없습니다.</p>", "checks")
    alerts = []
    for warning in warnings:
        severity = "error" if warning["severity"] == "error" else "warn"
        label = "오류" if severity == "error" else "주의"
        code = warning["code"]
        values = _rows((("표기", _warning_value(code, warning["declared"]), "수기"),
                        ("비교", _warning_value(code, warning["computed"]), "수기")))
        alerts.append(f'<div class="alert {severity}"><strong>{label} {_plain(code)}</strong> '
                      f'{_plain(warning["message"])}{values}</div>')
    return _section("검산 경고", "".join(alerts), "checks")


def render_review(review):
    sections = []
    for index, (title, section) in enumerate(review["sections"].items(), 1):
        blocks = [_block(block, review["purchase_price"]) for block in section["blocks"]]
        body = _grid(*blocks, style="finance") if index == 1 else "".join(blocks)
        if index == 7:
            body += _checks(review["warnings"])
        if index == 8:
            body += "<p>세무사 확인 전 참고용</p>"
        sections.append(_section(_plain(title), body, "review-section"))
    lookup = _lookup_notes({"lookup_status": review["lookup_status"]}) or _section("공공데이터 조회 내역", "<p>조회 내역 없음</p>")
    main = (f'<main class="review"><h1>{TITLE}</h1><header>{_rows(map(_cell_row, review["header"]))}</header>'
            + "".join(sections) + f'<footer>{lookup}</footer></main>')
    return _document(review["project"], main, "", REVIEW_CSS, title=TITLE)
