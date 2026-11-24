#!/usr/bin/env python3
"""인구 순위로 선택한 법정동의 상가 업소 목록과 요약을 저장한다."""

import argparse
import http.client
import json
import re
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from html import escape
from itertools import count
from pathlib import Path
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
KST = timezone(timedelta(hours=9))


def fetch_stores(stdg_cd, key):
    items = []
    seen_ids = set()
    stdr_ym = None
    api_calls = district_seen = district_total = 0
    for page in count(1):
        query = urlencode({
            "divId": "signguCd", "key": stdg_cd[:5], "numOfRows": 1000,
            "pageNo": page, "type": "json",
        })
        url = f"{API_URL}?{query}&serviceKey={key}"
        for attempt in range(3):
            api_calls += 1
            try:
                with urlopen(url, timeout=30) as response:
                    payload = json.load(response)
                break
            except (OSError, http.client.HTTPException):
                # HTTPError is an OSError through URLError.
                if attempt == 2:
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
                if str(row.get("ldongCd")) != stdg_cd:
                    continue
                store_id = field_text(row.get("bizesId"))
                if store_id:
                    if store_id in seen_ids:
                        continue
                    seen_ids.add(store_id)
                items.append({field: row.get(field) for field in STORE_FIELDS})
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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rank", type=int, default=1)
    parser.add_argument("--rank-file", type=Path, default=VACANCY_ROOT / "priority/bjdong_population_rank.json")
    parser.add_argument("--out-root", type=Path, default=VACANCY_ROOT / "runs")
    parser.add_argument("--date", type=date.fromisoformat, metavar="YYYY-MM-DD")
    args = parser.parse_args(argv)
    if args.rank < 1:
        parser.error("--rank는 1 이상이어야 합니다.")
    now = datetime.now(KST)
    try:
        with args.rank_file.open(encoding="utf-8") as source:
            rank_item = next((item for item in json.load(source)["items"] if item["rank"] == args.rank), None)
        if rank_item is None:
            parser.error(f"순위표에 {args.rank}위 항목이 없습니다.")
        stdg_cd = str(rank_item["stdgCd"])
        if not re.fullmatch(r"[0-9]{10}", stdg_cd):
            parser.error("법정동 코드는 숫자 10자리여야 합니다.")
        int(rank_item["population"])
        for field in ("ctpvNm", "sggNm", "stdgNm"):
            if not isinstance(rank_item[field], str):
                raise ValueError
    except (OSError, AttributeError, KeyError, TypeError, ValueError):
        parser.error("순위표를 읽을 수 없거나 항목 형식이 올바르지 않습니다.")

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
