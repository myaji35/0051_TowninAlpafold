#!/usr/bin/env python3
"""인구 순위로 선택한 법정동의 상가 업소 목록과 요약을 저장한다."""

import argparse
import http.client
import json
import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from html import escape
from itertools import count
from pathlib import Path
from threading import Condition, Lock
from time import monotonic, sleep
from urllib.parse import urlencode
from urllib.request import urlopen

if __package__:
    from .fetch_vacancy import ROOT, mask_url, normalize_floor, read_key, write_json
else:
    from fetch_vacancy import ROOT, mask_url, normalize_floor, read_key, write_json

API_URL = "https://apis.data.go.kr/B553077/api/open/sdsc2/storeListInDong"
VACANCY_ROOT = ROOT / "data_raw/vacancy"
STORE_FIELDS = (
    "bizesId", "bizesNm", "indsLclsNm", "indsMclsNm", "indsSclsNm", "adongNm",
    "ldongNm", "lnoAdr", "rdnmAdr", "bldMngNo", "bldNm", "flrNo", "hoNo", "lon", "lat",
)
PAGE_SIZE = 1000
ATTEMPTS = 3
KST = timezone(timedelta(hours=9))


def fetch_stores(stdg_cd, key, *, whole_district=False, before_page=None, before_call=None):
    items = []
    seen_ids = set()
    stdr_ym = None
    api_calls = district_seen = district_total = 0
    for page in count(1):
        if before_page is not None:
            before_page(page, district_total)
        query = urlencode({
            "divId": "signguCd", "key": stdg_cd[:5], "numOfRows": PAGE_SIZE,
            "pageNo": page, "type": "json",
        })
        url = f"{API_URL}?{query}&serviceKey={key}"
        for attempt in range(ATTEMPTS):
            if before_call is not None:
                before_call()
            api_calls += 1
            try:
                with urlopen(url, timeout=30) as response:
                    payload = json.load(response)
                break
            except (OSError, http.client.HTTPException):
                # HTTPError is an OSError through URLError.
                if attempt == ATTEMPTS - 1:
                    raise ValueError(f"상가정보 요청 실패 ({api_calls}회 호출) {mask_url(url)}") from None
            except ValueError:
                raise ValueError(f"상가정보 JSON 응답 오류 {mask_url(url)}") from None

        try:
            header = payload["header"]
            stdr_ym = stdr_ym or header.get("stdrYm")
            code = header["resultCode"]
            if code == "03":
                return items, stdr_ym, api_calls, district_total
            if code != "00":
                raise ValueError
            body = payload["body"]
            district_total = int(body["totalCount"])
            rows = body.get("items") or []
            if not isinstance(rows, list) or (not rows and district_seen < district_total):
                raise ValueError
            for row in rows:
                if not whole_district and str(row.get("ldongCd")) != stdg_cd:
                    continue
                store_id = field_text(row.get("bizesId"))
                if store_id:
                    if store_id in seen_ids:
                        continue
                    seen_ids.add(store_id)
                items.append(row if whole_district else {field: row.get(field) for field in STORE_FIELDS})
        except (AttributeError, KeyError, TypeError, ValueError):
            raise ValueError(f"상가정보 API 응답 오류 {mask_url(url)}") from None
        district_seen += len(rows)
        if district_seen >= district_total:
            return items, stdr_ym, api_calls, district_total


def field_text(value):
    return "" if value is None else str(value).strip()


def summarize(items):
    large, medium, floors = Counter(), Counter(), Counter()
    buildings = set()
    has_ho = 0
    for item in items:
        large[field_text(item["indsLclsNm"]) or "미분류"] += 1
        medium[field_text(item["indsMclsNm"]) or "미분류"] += 1
        if building := field_text(item["bldMngNo"]):
            buildings.add(building)
        if label := field_text(item["flrNo"]):
            floor = normalize_floor(label)
            floors[str(floor) if floor is not None else label] += 1
        has_ho += bool(field_text(item["hoNo"]))
    total = len(items)
    return {
        "count": total,
        "by_lcls": dict(large.most_common()),
        "by_mcls": dict(medium.most_common(20)),
        "floor": {
            "has_floor_ratio": sum(floors.values()) / total if total else 0,
            "has_ho_ratio": has_ho / total if total else 0,
            "by_floor": dict(floors.most_common()),
        },
        "buildings_count": len(buildings),
    }


def bars(values):
    if not values:
        return '<p class="empty">집계된 업소가 없습니다.</p>'
    maximum = max(values.values())
    return "\n".join(
        f'<div class="bar-row"><span>{escape(label)}</span>'
        f'<div class="track" aria-hidden="true"><div class="bar" '
        f'style="width:{total / maximum:.2%}"></div></div><span>{total:,}</span></div>'
        for label, total in values.items()
    )


def render_html(report):
    item = report["rank_item"]
    location = escape(" ".join(str(item[field]) for field in ("ctpvNm", "sggNm", "stdgNm")))
    title = f'{location} 상가 업소 현황 (인구 {int(item["rank"])}위)'
    population = int(item["population"])
    total = report["count"]
    floor = report["floor"]
    floor_ratio = floor["has_floor_ratio"]
    missing_ratio = 1 - floor_ratio if total else 0
    density = f"{total * 1000 / population:,.1f}" if population else "—"
    cards = (
        ("인구", f"{population:,}명"), ("업소 수", f"{total:,}개"),
        ("인구 1천 명당 업소 수", density), ("건물 수", f'{report["buildings_count"]:,}개'),
        ("층 정보 있는 비율", f"{floor_ratio:.1%}"),
    )
    card_html = "\n".join(f"<div><dt>{label}</dt><dd>{value}</dd></div>" for label, value in cards)
    table_rows = "\n".join(
        f'<tr><th scope="row">{escape(label)}</th><td>{value:,}</td></tr>'
        for label, value in report["by_mcls"].items()
    ) or '<tr><td colspan="2">집계된 업소가 없습니다.</td></tr>'
    missing = f"{missing_ratio:.1%}" if total else "해당 없음"
    return f"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; background: white; color: #18291d; font: 1rem/1.55 system-ui, sans-serif; }}
  main {{ max-width: 64rem; margin: auto; padding: clamp(1rem, 4vw, 3rem); }}
  h1 {{ font-size: clamp(1.65rem, 4vw, 2.5rem); line-height: 1.2; }}
  h2 {{ font-size: 1.25rem; }}
  section {{ margin-top: 2rem; }}
  .cards {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(9rem, 1fr)); gap: .75rem; }}
  .cards > div {{ border: 1px solid #d9e7da; border-top: 3px solid #55A25C; padding: .75rem; }}
  dt {{ color: #36563e; }}
  dd {{ margin: .25rem 0 0; font-weight: 700; font-size: 1.3rem; }}
  .bar-row {{ display: grid; grid-template-columns: minmax(5.5rem, 1fr) minmax(2rem, 2fr) auto;
              align-items: center; gap: .65rem; margin: .5rem 0; overflow-wrap: anywhere; }}
  .track {{ background: #eef4ee; border-radius: .25rem; overflow: hidden; }}
  .bar {{ height: .85rem; background: #55A25C; }}
  table {{ width: 100%; border-collapse: collapse; }}
  th, td {{ border-bottom: 1px solid #d9e7da; padding: .5rem; text-align: left; }}
  table tr > :last-child {{ text-align: right; }}
  tbody th {{ font-weight: 400; }}
  .note {{ background: #eef4ee; padding: .75rem; }}
</style>
</head>
<body>
<main>
<h1>{title}</h1>
<dl class="cards">{card_html}</dl>
<section>
<h2>업종 대분류</h2>
{bars(report["by_lcls"])}
</section>
<section>
<h2>업종 중분류 상위 20</h2>
<table><thead><tr><th scope="col">중분류</th><th scope="col">업소 수</th></tr></thead>
<tbody>{table_rows}</tbody></table>
</section>
<section>
<h2>층별 업소</h2>
{bars(floor["by_floor"])}
<p class="note">층 정보 없음 비율 {missing}<br>
상가정보의 층·호 정보가 비어 있는 업소가 많아 공실은 층 단위 추정만 가능</p>
</section>
</main>
</body>
</html>
"""


def reserve_run(out_root, name):
    out_root.mkdir(parents=True, exist_ok=True)
    for number in count(1):
        path = out_root / (name if number == 1 else f"{name}-{number}")
        try:
            path.mkdir()
        except FileExistsError:
            continue
        return path


class BudgetStop(Exception):
    pass


class CallBudget:
    def __init__(self, limit):
        self.limit = limit
        self.calls = 0
        self.calls_by_district = Counter()
        self.observed_totals = {}
        self.reserved = {}
        self.condition = Condition()
        self.pacing_lock = Lock()
        self.next_call = 0

    def reserve(self, district, slots):
        with self.condition:
            if slots <= self.reserved.get(district, 0):
                self.reserved[district] = slots
                self.condition.notify_all()
                return
            # Release the old reservation before waiting for a larger one.
            self.reserved.pop(district, None)
            self.condition.notify_all()
            while slots > self.limit - self.calls - sum(self.reserved.values()):
                if slots > self.limit - self.calls:
                    raise BudgetStop
                self.condition.wait()
            self.reserved[district] = slots

    def finish(self, district):
        with self.condition:
            self.reserved.pop(district, None)
            self.condition.notify_all()

    def before_call(self, district):
        with self.pacing_lock:
            delay = self.next_call - monotonic()
            if delay > 0:
                sleep(delay)
            with self.condition:
                self.reserved[district] -= 1
                self.calls += 1
                self.calls_by_district[district] += 1
                self.condition.notify_all()
            self.next_call = monotonic() + 0.2


def fetch_district(district, key, path, budget):
    def before_page(page, total):
        if page > 1:
            # Recheck if totalCount changes during pagination.
            budget.observed_totals[district] = total
            pages_left = (total + PAGE_SIZE - 1) // PAGE_SIZE - page + 1
            budget.reserve(district, max(1, pages_left) * ATTEMPTS)

    try:
        items, stdr_ym, calls, total = fetch_stores(
            district, key, whole_district=True, before_page=before_page,
            before_call=lambda: budget.before_call(district),
        )
        write_json(path, {
            "signguCd": district, "items": items, "stdr_ym": stdr_ym,
            "api_calls": calls, "district_total": total,
        }, None)
    except BudgetStop:
        return "budget", district
    except (OSError, ValueError) as error:
        return "error", str(error)
    finally:
        budget.finish(district)
    return None


def write_district_reports(output, group, raw, now):
    by_code = defaultdict(list)
    by_prefix = defaultdict(list)
    for row in raw["items"]:
        code = field_text(row.get("ldongCd"))
        item = {field: row.get(field) for field in STORE_FIELDS}
        by_code[code].append(item)
        by_prefix[code[:8]].append(item)
    for rank_item in group:
        code = str(rank_item["stdgCd"])
        items = by_prefix[code[:8]] if rank_item.get("kind") == "eupmyeon" else by_code[code]
        stats = summarize(items)
        folder = f'{rank_item["rank"]:04d}-{code}'
        write_json(output / folder / "stores.json", {
            "generated_at": now.isoformat(), "rank_item": rank_item,
            "stdr_ym": raw["stdr_ym"], "api_calls": raw["api_calls"],
            "district_total": raw["district_total"], **stats, "items": items,
        }, None)
        population = int(rank_item["population"])
        yield {
            "rank_item": rank_item, "signguCd": code[:5], "stores_path": f"{folder}/stores.json",
            "population": population, "count": stats["count"],
            "stores_per_1000": stats["count"] * 1000 / population if population else None,
            "has_floor_ratio": stats["floor"]["has_floor_ratio"],
        }


def render_batch_html(summary):
    rows = []
    for row in summary["items"]:
        item = row["rank_item"]
        density = row["stores_per_1000"]
        density_label = f"{density:,.1f}" if density is not None else "—"
        rows.append(
            f'<tr data-count="{row["count"]}" data-rank="{item["rank"]}">'
            f'<td>{item["rank"]:,}</td><td>{escape(item["ctpvNm"])} {escape(item["sggNm"])}</td>'
            f'<td><a href="{row["stores_path"]}">{escape(item["stdgNm"])}</a></td>'
            f'<td>{row["population"]:,}</td><td>{row["count"]:,}</td>'
            f'<td>{density_label}</td><td>{row["has_floor_ratio"]:.1%}</td></tr>'
        )
    provinces = [
        f'<tr><th scope="row">{escape(name)}</th><td>{totals["regions"]:,}</td>'
        f'<td>{totals["population"]:,}</td><td>{totals["count"]:,}</td></tr>'
        for name, totals in summary["by_ctpv"].items()
    ]
    remaining = summary["remaining_districts"]
    stop = summary["stopped_at"]
    progress = f" · 남은 시군구 {remaining:,}개 · 중단 시군구 {stop}" if remaining else ""
    title = summary["title"]
    return f"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; background: white; color: #18291d; font: 1rem/1.55 system-ui, sans-serif; }}
  main {{ max-width: 72rem; margin: auto; padding: clamp(1rem, 4vw, 3rem); }}
  .note {{ border-top: 3px solid #55A25C; background: #eef4ee; padding: .75rem; }}
  .table-scroll {{ overflow-x: auto; }}
  table {{ width: 100%; border-collapse: collapse; }}
  th, td {{ border-bottom: 1px solid #d9e7da; padding: .5rem; text-align: left; }}
  th {{ background: #eef4ee; }}
  td {{ font-variant-numeric: tabular-nums; }}
  button {{ font: inherit; color: inherit; cursor: pointer; }}
  a {{ color: #36563e; }}
</style>
</head>
<body><main>
<h1>{title}</h1>
<p class="note">총 API 호출 {summary["api_calls"]:,}회 · 이번 실행 {summary["run_api_calls"]:,}회{progress}</p>
<h2>법정동별 업소</h2>
<div class="table-scroll"><table>
<thead><tr><th scope="col" aria-sort="ascending" id="rank">순위</th><th scope="col">시군구</th>
<th scope="col">법정동</th><th scope="col">인구</th>
<th scope="col" id="count"><button type="button" aria-pressed="false">업소 수 ↓</button></th>
<th scope="col">인구 1천 명당 업소</th><th scope="col">층 정보 비율</th></tr></thead>
<tbody id="regions">{"".join(rows)}</tbody></table></div>
<h2>시도별 합계</h2>
<div class="table-scroll"><table>
<thead><tr><th scope="col">시도</th><th scope="col">법정동 수</th><th scope="col">인구</th>
<th scope="col">업소 수</th></tr></thead><tbody>{"".join(provinces)}</tbody></table></div>
</main>
<script>
const header = document.querySelector('#count');
const button = header.querySelector('button');
const rankHeader = document.querySelector('#rank');
const body = document.querySelector('#regions');
button.addEventListener('click', () => {{
  const descending = button.getAttribute('aria-pressed') === 'false';
  button.setAttribute('aria-pressed', descending);
  (descending ? rankHeader : header).removeAttribute('aria-sort');
  (descending ? header : rankHeader).setAttribute('aria-sort', descending ? 'descending' : 'ascending');
  const rows = Array.from(body.rows);
  rows.sort((a, b) => (descending ? b.dataset.count - a.dataset.count : 0)
    || a.dataset.rank - b.dataset.rank);
  body.append(...rows);
}});
</script>
</body></html>
"""


def run_batch(args, selected, now, parser):
    groups = defaultdict(list)
    for item in sorted(selected, key=lambda item: item["rank"]):
        groups[str(item["stdgCd"])[:5]].append(item)
    output = args.out_root / f"{args.date or now.date()}-top30"
    output.mkdir(parents=True, exist_ok=True)
    paths = {district: output / "_sgg" / f"{district}.json" for district in groups}
    pending = [district for district, path in paths.items() if not path.is_file()]
    summary_path = output / "summary.json"
    previous = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else {}
    call_totals = Counter(previous.get("api_calls_by_district", {}))
    observed_totals = previous.get("observed_district_totals", {})
    budget = CallBudget(args.max_calls)
    key = None
    errors = {}
    reason = None
    with ThreadPoolExecutor(max_workers=4) as executor:
        while pending:
            wave = []
            available = budget.limit - budget.calls
            for district in pending[:4]:
                expected = observed_totals.get(district, 0)
                slots = max(1, (expected + PAGE_SIZE - 1) // PAGE_SIZE) * ATTEMPTS
                if slots > available:
                    break
                budget.reserve(district, slots)
                available -= slots
                wave.append(district)
            if not wave:
                reason = "budget"
                break
            if key is None:
                key = read_key()
                if not key:
                    parser.error("DATA_GO_KR_KEY가 없습니다.")
            pending = pending[len(wave):]
            futures = [executor.submit(fetch_district, district, key, paths[district], budget)
                       for district in wave]
            for district, future in zip(wave, futures):
                if result := future.result():
                    status, detail = result
                    if status == "error":
                        errors[district] = detail
                    reason = "error" if errors else "budget"
            if reason:
                break

    rows = []
    remaining = []
    call_totals.update(budget.calls_by_district)
    observed_totals.update(budget.observed_totals)
    for district, path in paths.items():
        if not path.is_file():
            remaining.append(district)
            continue
        raw = json.loads(path.read_text(encoding="utf-8"))
        call_totals[district] = max(call_totals[district], raw["api_calls"])
        rows.extend(write_district_reports(output, groups[district], raw, now))
    rows.sort(key=lambda row: row["rank_item"]["rank"])
    provinces = defaultdict(lambda: {"regions": 0, "population": 0, "count": 0})
    for row in rows:
        totals = provinces[row["rank_item"]["ctpvNm"]]
        totals["regions"] += 1
        totals["population"] += row["population"]
        totals["count"] += row["count"]
    label = "상위 30%" if args.top30 else f'{args.ranks[0]}–{args.ranks[1]}위'
    summary = {
        "generated_at": now.isoformat(), "title": f"인구 순위 {label} 상가 업소 현황",
        "api_calls": sum(call_totals[district] for district in groups),
        "run_api_calls": budget.calls, "api_calls_by_district": dict(call_totals),
        "observed_district_totals": observed_totals,
        "max_calls": args.max_calls, "stopped_at": remaining[0] if remaining else None,
        "stop_reason": reason, "remaining_districts": len(remaining),
        "remaining_signgu_codes": remaining, "errors": errors,
        "districts": len(groups), "completed_districts": len(groups) - len(remaining),
        "by_ctpv": dict(sorted(provinces.items())), "items": rows,
    }
    write_json(summary_path, summary, None)
    (output / "index.html").write_text(render_batch_html(summary), encoding="utf-8")
    print(f"{output} · API {budget.calls:,}회 호출 · 남은 시군구 {len(remaining):,}개")
    return 1 if errors else 0


def parse_rank_range(value):
    match = re.fullmatch(r"([1-9][0-9]*)-([1-9][0-9]*)", value)
    if match:
        start, end = map(int, match.groups())
        if start <= end:
            return start, end
    raise argparse.ArgumentTypeError("순위 범위는 1-1503 형식이어야 합니다.")


def validate_rank_item(item):
    if not re.fullmatch(r"[0-9]{10}", str(item["stdgCd"])):
        raise ValueError
    int(item["population"])
    for field in ("ctpvNm", "sggNm", "stdgNm"):
        if not isinstance(item[field], str):
            raise ValueError


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--rank", type=int, default=1)
    mode.add_argument("--top30", action="store_true", help="순위표의 top30 항목을 수집")
    mode.add_argument("--ranks", type=parse_rank_range, metavar="START-END", help="양 끝을 포함한 순위 범위를 수집")
    parser.add_argument("--max-calls", type=int, default=9000,
                        help="배치 실행당 API 호출 예산 (기본 9000, 재시도 포함)")
    parser.add_argument("--rank-file", type=Path, default=VACANCY_ROOT / "priority/bjdong_population_rank.json")
    parser.add_argument("--out-root", type=Path, default=VACANCY_ROOT / "runs")
    parser.add_argument("--date", type=date.fromisoformat, metavar="YYYY-MM-DD")
    args = parser.parse_args(argv)
    if args.rank < 1:
        parser.error("--rank는 1 이상이어야 합니다.")
    if args.max_calls < 0:
        parser.error("--max-calls는 0 이상이어야 합니다.")
    now = datetime.now(KST)
    try:
        with args.rank_file.open(encoding="utf-8") as source:
            rank_items = json.load(source)["items"]
        if args.top30 or args.ranks:
            if args.top30:
                selected = [item for item in rank_items if item.get("top30") is True]
            else:
                start, end = args.ranks
                selected = [item for item in rank_items if start <= item["rank"] <= end]
            if not selected:
                parser.error("순위표에 선택한 항목이 없습니다.")
            for item in selected:
                validate_rank_item(item)
        else:
            selected = None
            rank_item = next((item for item in rank_items if item["rank"] == args.rank), None)
            if rank_item is None:
                parser.error(f"순위표에 {args.rank}위 항목이 없습니다.")
            stdg_cd = str(rank_item["stdgCd"])
            if not re.fullmatch(r"[0-9]{10}", stdg_cd):
                parser.error("법정동 코드는 숫자 10자리여야 합니다.")
            validate_rank_item(rank_item)
    except (OSError, AttributeError, KeyError, TypeError, ValueError):
        parser.error("순위표를 읽을 수 없거나 항목 형식이 올바르지 않습니다.")

    if selected is not None:
        return run_batch(args, selected, now, parser)

    key = read_key()
    if not key:
        parser.error("DATA_GO_KR_KEY가 없습니다.")
    try:
        items, stdr_ym, api_calls, district_total = fetch_stores(stdg_cd, key)
    except ValueError as error:
        parser.exit(1, f"{error}\n")
    report = {
        "generated_at": now.isoformat(), "rank_item": rank_item, "stdr_ym": stdr_ym,
        "api_calls": api_calls, "district_total": district_total, **summarize(items),
        "items": items,
    }
    html = render_html(report)
    run_date = args.date or now.date()
    output = reserve_run(args.out_root, f"{run_date}-rank{args.rank}-{stdg_cd}")
    write_json(output / "stores.json", report, None)
    (output / "index.html").write_text(html, encoding="utf-8")
    print(f"{output} · 업소 {len(items):,}개 · API {api_calls}회 호출")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
