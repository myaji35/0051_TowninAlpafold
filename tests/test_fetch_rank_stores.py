import http.client
import io
import json
from urllib.error import HTTPError

import pytest

from scripts import fetch_rank_stores as rank_stores


KEY = "fake%2Bsecret%3D"
DONG = "4111710300"
RANK_ITEM = {
    "rank": 4, "stdgCd": DONG, "ctpvNm": "경기도", "sggNm": "수원시 영통구",
    "stdgNm": "가나다동", "population": 2000, "households": 800,
    "cum_ratio": 0.25, "top30": True,
}


def respond(rows, total=None):
    return io.StringIO(json.dumps({
        "header": {"resultCode": "00", "stdrYm": "202609"},
        "body": {"items": rows, "totalCount": len(rows) if total is None else total},
    }))


def test_cli_pagination_filter_summary_and_html(tmp_path, monkeypatch, capsys):
    rank_file = tmp_path / "ranks.json"
    rank_file.write_text(json.dumps({
        "stats_ym": "202609", "items": [dict(RANK_ITEM, rank=1), RANK_ITEM],
    }), encoding="utf-8")
    out_root = tmp_path / "runs"
    existing = out_root / f"2026-11-24-rank4-{DONG}"
    existing.mkdir(parents=True)
    (existing / "stores.json").write_text("original", encoding="utf-8")
    existing.with_name(existing.name + "-2").mkdir()
    calls = []
    rows = [
        {"bizesId": "s1", "ldongCd": DONG, "indsLclsNm": "음식", "indsMclsNm": "한식",
         "flrNo": "1층", "hoNo": "101", "bldMngNo": "b1", "skip": "unneeded"},
        {"bizesId": "s2", "ldongCd": DONG, "indsLclsNm": "음식", "indsMclsNm": "한식",
         "flrNo": "1", "hoNo": " ", "bldMngNo": "b1"},
        {"bizesId": "s3", "ldongCd": DONG, "indsLclsNm": "<소매>", "indsMclsNm": KEY,
         "bizesNm": "fake+secret=", "flrNo": None, "bldMngNo": "b2"},
    ]

    def open_fake(url, *, timeout):
        page = len(calls) + 1
        assert url == (
            f"{rank_stores.API_URL}?divId=signguCd&key=41117&numOfRows=1000"
            f"&pageNo={page}&type=json&serviceKey={KEY}"
        )
        assert timeout == 30
        calls.append(page)
        if page == 1:
            return respond([rows[0], *[{"ldongCd": "4111710400"}] * 999], 1002)
        return respond(rows[1:], 1002)

    monkeypatch.setattr(rank_stores, "read_key", lambda: KEY)
    monkeypatch.setattr(rank_stores, "urlopen", open_fake)
    assert rank_stores.main([
        "--rank", "4", "--rank-file", str(rank_file), "--out-root", str(out_root),
        "--date", "2026-11-24",
    ]) == 0
    assert calls == [1, 2]
    assert (existing / "stores.json").read_text(encoding="utf-8") == "original"
    output = existing.with_name(existing.name + "-3")
    stored = (output / "stores.json").read_text(encoding="utf-8")
    page_html = (output / "index.html").read_text(encoding="utf-8")
    report = json.loads(stored)
    assert report["rank_item"] == RANK_ITEM
    assert report["stdr_ym"] == "202609"
    assert report["api_calls"] == 2
    assert report["district_total"] == 1002
    assert report["count"] == 3
    assert list(report["by_lcls"].items()) == [("음식", 2), ("<소매>", 1)]
    assert report["by_mcls"] == {"한식": 2, KEY: 1}
    assert report["floor"] == {"has_floor_ratio": 2 / 3, "has_ho_ratio": 1 / 3, "by_floor": {"1": 2}}
    assert report["buildings_count"] == 2
    assert [item["bizesId"] for item in report["items"]] == ["s1", "s2", "s3"]
    assert all(set(item) == set(rank_stores.STORE_FIELDS) for item in report["items"])
    assert "<title>경기도 수원시 영통구 가나다동 상가 업소 현황 (인구 4위)</title>" in page_html
    assert page_html.count('<div class="bar"') == 3
    assert "층 정보 없음 비율 33.3%" in page_html
    assert "상가정보의 층·호 정보가 비어 있는 업소가 많아 공실은 층 단위 추정만 가능" in page_html
    assert "&lt;소매&gt;" in page_html
    assert f'<th scope="row">{KEY}</th>' in page_html
    assert report["items"][2]["bizesNm"] == "fake+secret="
    assert "1.5" in page_html
    captured = capsys.readouterr()
    for content in (stored, page_html, captured.out, captured.err):
        assert "serviceKey=" not in content


def test_empty_response(monkeypatch):
    monkeypatch.setattr(rank_stores, "urlopen", lambda url, timeout: io.StringIO(
        '{"header":{"resultCode":"03"},"body":{"items":[],"totalCount":0}}'
    ))
    assert rank_stores.fetch_stores(DONG, KEY) == ([], None, 1, 0)
    summary = rank_stores.summarize([])
    assert summary["floor"] == {"has_floor_ratio": 0, "has_ho_ratio": 0, "by_floor": {}}
    assert "층 정보 없음 비율 해당 없음" in rank_stores.render_html(
        dict(summary, rank_item=RANK_ITEM)
    )


def test_no_data_on_later_page_preserves_collected_stores(monkeypatch):
    responses = iter([
        respond([{"bizesId": "first", "ldongCd": DONG}], total=2),
        io.StringIO('{"header":{"resultCode":"03"}}'),
    ])
    monkeypatch.setattr(rank_stores, "urlopen", lambda url, timeout: next(responses))

    items, stdr_ym, calls, district_total = rank_stores.fetch_stores(DONG, KEY)

    assert [item["bizesId"] for item in items] == ["first"]
    assert (stdr_ym, calls, district_total) == ("202609", 2, 2)


def test_duplicate_store_ids_keep_first_row_and_missing_ids_are_kept(monkeypatch):
    responses = iter([
        respond([
            {"bizesId": "s1", "ldongCd": DONG, "indsLclsNm": "음식"},
            {"ldongCd": DONG, "indsLclsNm": "소매"},
        ], total=5),
        respond([
            {"bizesId": "s1", "ldongCd": DONG, "indsLclsNm": "서비스"},
            {"ldongCd": DONG, "indsLclsNm": "소매"},
            {"bizesId": "", "ldongCd": DONG, "indsLclsNm": "소매"},
        ], total=5),
    ])
    monkeypatch.setattr(rank_stores, "urlopen", lambda url, timeout: next(responses))

    items, _, calls, district_total = rank_stores.fetch_stores(DONG, KEY)
    summary = rank_stores.summarize(items)

    assert (calls, district_total) == (2, 5)
    assert [item["bizesId"] for item in items] == ["s1", None, None, ""]
    assert summary["count"] == 4
    assert summary["by_lcls"] == {"음식": 1, "소매": 3}


@pytest.mark.parametrize("error_type", [HTTPError, OSError, http.client.HTTPException])
@pytest.mark.parametrize("succeeds", [True, False])
def test_retries_and_masks_failed_request(monkeypatch, error_type, succeeds):
    calls = []

    def open_fake(url, *, timeout):
        calls.append(url)
        assert timeout == 30
        if len(calls) == 3 and succeeds:
            return respond([])
        if error_type is HTTPError:
            raise HTTPError(url, 503, url, None, None)
        raise error_type(url)

    monkeypatch.setattr(rank_stores, "urlopen", open_fake)
    if succeeds:
        assert rank_stores.fetch_stores(DONG, KEY) == ([], "202609", 3, 0)
    else:
        with pytest.raises(ValueError, match=r"3회 호출.*serviceKey=\*\*\*") as caught:
            rank_stores.fetch_stores(DONG, KEY)
        assert KEY not in str(caught.value)
    assert len(calls) == 3
    assert len(set(calls)) == 1


def test_medium_category_limit():
    items = [
        dict.fromkeys(rank_stores.STORE_FIELDS) | {"indsMclsNm": f"업종 {index}"}
        for index in range(21)
    ]
    summary = rank_stores.summarize(items + [items[-1]])
    assert len(summary["by_mcls"]) == 20
    assert next(iter(summary["by_mcls"].items())) == ("업종 20", 2)


def batch_args(tmp_path, monkeypatch, items):
    rank_file = tmp_path / "ranks.json"
    rank_file.write_text(json.dumps({"items": items}), encoding="utf-8")
    monkeypatch.setattr(rank_stores, "read_key", lambda: KEY)
    monkeypatch.setattr(rank_stores, "sleep", lambda seconds: None)
    current = {}
    for item in items:
        name = f'{item["ctpvNm"]} {item["sggNm"]}'
        code = item["stdgCd"]
        current.setdefault(name, {}).update({code[:5] + "00000": name, code: name})
    monkeypatch.setattr(rank_stores, "current_lookup", lambda key: current.__getitem__)
    return [
        "--rank-file", str(rank_file), "--out-root", str(tmp_path),
        "--date", "2026-11-24",
    ], tmp_path / "2026-11-24-top30"


def read_report(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_batch_groups_district_and_matches_dong_and_eupmyeon(tmp_path, monkeypatch):
    eup = "4111725000"
    args, output = batch_args(tmp_path, monkeypatch, [
        dict(RANK_ITEM, kind="dong"),
        dict(RANK_ITEM, rank=5, stdgCd=eup, kind="eupmyeon"),
        dict(RANK_ITEM, rank=6, stdgCd="4111726000", top30=False),
    ])
    rows = [
        {"bizesId": "dong", "ldongCd": DONG, "flrNo": "1", "extra": "raw"},
        {"bizesId": "dong-prefix-only", "ldongCd": "4111710301"},
        {"bizesId": "eup", "ldongCd": eup},
        {"bizesId": "ri", "ldongCd": "4111725021"},
        {"bizesId": "ri", "ldongCd": "4111725022"},
        {"bizesId": "other-eup", "ldongCd": "4111726021"},
    ]
    urls = []

    def open_fake(url, *, timeout):
        urls.append(url)
        if len(urls) == 1:
            return respond(rows[:2], total=1001)
        if len(urls) == 2:
            return respond(rows[2:], total=1001)
        return io.StringIO('{"header":{"resultCode":"03"}}')

    monkeypatch.setattr(rank_stores, "urlopen", open_fake)
    assert rank_stores.main([*args, "--top30"]) == 0
    assert len(urls) == 3
    for page, url in enumerate(urls, 1):
        assert f"divId=signguCd&key=41117&numOfRows=1000&pageNo={page}" in url
        assert url.endswith(f"&serviceKey={KEY}")
    raw = read_report(output / "_sgg/41117.json")
    assert raw["items"] == [*rows[:4], rows[5]]
    for rank, code, ids in [(4, DONG, ["dong"]), (5, eup, ["eup", "ri"])]:
        folder = output / f"{rank:04d}-{code}"
        report = read_report(folder / "stores.json")
        assert [item["bizesId"] for item in report["items"]] == ids
        assert all(set(item) == set(rank_stores.STORE_FIELDS) for item in report["items"])
        assert not (folder / "index.html").exists()
    summary = read_report(output / "summary.json")
    assert summary["api_calls"] == 3
    assert summary["remaining_districts"] == 0
    assert summary["by_ctpv"] == {"경기도": {"regions": 2, "population": 4000, "count": 3}}
    assert summary["items"][0]["stores_per_1000"] == 0.5
    assert summary["items"][0]["has_floor_ratio"] == 1
    assert "#55A25C" in (output / "index.html").read_text(encoding="utf-8")


def test_batch_budget_stops_before_next_district_and_resumes(tmp_path, monkeypatch):
    other = "4111810300"
    args, output = batch_args(tmp_path, monkeypatch, [
        RANK_ITEM, dict(RANK_ITEM, rank=5, stdgCd=other, top30=False),
    ])
    calls = []

    def open_fake(url, *, timeout):
        district = "41117" if "&key=41117&" in url else "41118"
        calls.append(district)
        return respond([{"bizesId": district, "ldongCd": DONG if district == "41117" else other}])

    monkeypatch.setattr(rank_stores, "urlopen", open_fake)
    args += ["--ranks", "4-5", "--max-calls", "3"]
    assert rank_stores.main(args) == 0
    assert calls == ["41117"]
    summary = read_report(output / "summary.json")
    assert summary["stop_reason"] == "budget"
    assert summary["stopped_at"] == "41118"
    assert summary["remaining_districts"] == 1
    assert not (output / "_sgg/41118.json").exists()

    assert rank_stores.main(args) == 0
    assert calls == ["41117", "41118"]
    summary = read_report(output / "summary.json")
    assert summary["stop_reason"] is None
    assert summary["remaining_districts"] == 0
    assert summary["api_calls"] == 2
    assert summary["run_api_calls"] == 1
    monkeypatch.setattr(rank_stores, "read_key", lambda: pytest.fail("cached run read credentials"))
    assert rank_stores.main(args) == 0
    assert calls == ["41117", "41118"]
    assert read_report(output / "summary.json")["run_api_calls"] == 0


def test_batch_budget_uses_first_page_total_and_remembers_estimate(tmp_path, monkeypatch):
    args, output = batch_args(tmp_path, monkeypatch, [RANK_ITEM])
    calls = []

    def open_fake(url, *, timeout):
        calls.append(url)
        return respond([{"bizesId": "first", "ldongCd": DONG}], total=2001)

    monkeypatch.setattr(rank_stores, "urlopen", open_fake)
    args += ["--top30", "--max-calls", "6"]
    assert rank_stores.main(args) == 0
    assert len(calls) == 1
    assert not (output / "_sgg/41117.json").exists()
    assert rank_stores.main(args) == 0
    assert len(calls) == 1
    summary = read_report(output / "summary.json")
    assert summary["api_calls"] == 1
    assert summary["run_api_calls"] == 0
    assert summary["stopped_at"] == "41117"
    assert summary["remaining_districts"] == 1


def test_top30_remaps_legacy_cache_and_reuses_mapping(tmp_path, monkeypatch):
    old = "4159025300"
    new = "4159325000"
    bongdam = dict(RANK_ITEM, stdgCd=old, ctpvNm="경기도", sggNm="화성시",
                   stdgNm="봉담읍", kind="eupmyeon")
    split = dict(bongdam, rank=5, stdgCd="4159011800", stdgNm="능동", kind="dong")
    targets = ["4159510300", "4159710100"]
    args, output = batch_args(tmp_path, monkeypatch, [bongdam, split])
    (tmp_path / "code_remap.json").write_text(json.dumps({
        split["stdgCd"]: {"method": "unmapped", "new_stdgCd": None},
    }), encoding="utf-8")
    cache = output / "_sgg"
    cache.mkdir(parents=True)
    old_cache = {"signguCd": "41590", "district_total": 0, "items": [],
                 "stdr_ym": None, "api_calls": 1}
    (cache / "41590.json").write_text(json.dumps(old_cache), encoding="utf-8")
    lookups = {
        "봉담읍": {new: "경기도 화성시 효행구 봉담읍", "4159325025": "경기도 화성시 효행구 봉담읍 상리"},
        "능동": {
            targets[1]: "경기도 화성시 동탄구 능동",
            targets[0]: "경기도 화성시 병점구 능동",
            "1121510200": "서울특별시 광진구 능동",
        },
    }
    monkeypatch.setattr(rank_stores, "current_lookup", lambda key: lookups.__getitem__)

    def open_fake(url, *, timeout):
        if "&key=41593&" in url:
            return respond([{"bizesId": "ri-store", "ldongCd": "4159325025"}])
        target = next(code for code in targets if f"&key={code[:5]}&" in url)
        return respond([{"bizesId": target, "ldongCd": target},
                        {"bizesId": "shared", "ldongCd": target}])

    monkeypatch.setattr(rank_stores, "urlopen", open_fake)
    assert rank_stores.main([*args, "--top30", "--max-calls", "4"]) == 0
    partial = read_report(output / "summary.json")
    assert partial["remaining_signgu_codes"] == ["41597"]
    assert [row["rank_item"]["stdgCd"] for row in partial["items"]] == [old]
    assert not (output / f'0005-{split["stdgCd"]}/stores.json').exists()

    assert rank_stores.main([*args, "--top30"]) == 0
    summary = read_report(output / "summary.json")
    assert summary["remapped_count"] == 2
    assert summary["unmapped"] == []
    assert summary["api_calls"] == 4
    assert summary["run_api_calls"] == 1
    assert summary["districts"] == summary["completed_districts"] == 3
    split_row = summary["items"][1]
    assert split_row["signguCds"] == ["41595", "41597"]
    split_report = read_report(output / split_row["stores_path"])
    assert split_report["rank_item"]["store_stdgCds"] == targets
    assert split_report["api_calls"] == 2
    assert split_report["count"] == 3
    assert {row["bizesId"] for row in split_report["items"]} == {*targets, "shared"}
    assert read_report(tmp_path / "code_remap.json")[split["stdgCd"]] == {
        "new_stdgCds": targets, "method": "split",
    }
    assert summary["items"][0]["signguCd"] == "41593"
    report = read_report(output / f"0004-{old}/stores.json")
    assert report["rank_item"] == dict(bongdam, store_stdgCd=new, remap_method="name")
    assert [item["bizesId"] for item in report["items"]] == ["ri-store"]
    assert read_report(cache / "41590.json") == old_cache
    assert read_report(tmp_path / "code_remap.json")[old] == {
        "new_stdgCd": new, "new_address": lookups["봉담읍"][new], "method": "name",
    }

    monkeypatch.setattr(rank_stores, "read_key", lambda: pytest.fail("cached run read credentials"))
    assert rank_stores.main([*args, "--top30"]) == 0
    assert read_report(output / "summary.json")["run_api_calls"] == 0


def test_top30_remaps_new_nodata_in_same_run(tmp_path, monkeypatch):
    item = dict(RANK_ITEM, stdgCd="2826012200", ctpvNm="인천광역시",
                sggNm="서구", stdgNm="청라동", kind="dong")
    args, output = batch_args(tmp_path, monkeypatch, [item])
    new = "2827511100"
    lookups = {
        "인천광역시 서구": {
            "2826000000": "인천광역시 서구",
            item["stdgCd"]: "인천광역시 서구 청라동",
        },
        "청라동": {new: "인천광역시 서해구 청라동"},
    }
    monkeypatch.setattr(rank_stores, "current_lookup", lambda key: lookups.__getitem__)
    calls = []

    def open_fake(url, *, timeout):
        if "&key=28260&" in url:
            calls.append("28260")
            return io.StringIO('{"header":{"resultCode":"03"}}')
        assert "&key=28275&" in url
        calls.append("28275")
        return respond([{"bizesId": "cheongna", "ldongCd": new}])

    monkeypatch.setattr(rank_stores, "urlopen", open_fake)
    assert rank_stores.main([*args, "--top30"]) == 0
    assert calls == ["28260", "28275"]
    summary = read_report(output / "summary.json")
    assert summary["remapped_count"] == 1
    assert summary["api_calls"] == summary["run_api_calls"] == 2
    assert summary["items"][0]["count"] == 1


def test_ranks_applies_saved_remap_and_updates_summary(tmp_path, monkeypatch):
    new_code = "4159325000"
    changed = dict(RANK_ITEM, kind="eupmyeon", stdgCd="4159025300")
    current = dict(RANK_ITEM, rank=5)
    failed = dict(RANK_ITEM, rank=6, stdgCd="4111710400")
    args, output = batch_args(tmp_path, monkeypatch, [changed, current, failed])
    output.mkdir()
    (output / "summary.json").write_text(json.dumps({
        "verified_current_codes": ["4111700000"],
        "remapped_count": 9,
        "unmapped": [current],
    }), encoding="utf-8")
    reason = "법정동 코드 조회 실패 (HTTP 503)"
    (tmp_path / "code_remap.json").write_text(json.dumps({
        changed["stdgCd"]: {"method": "name", "new_stdgCd": new_code},
        current["stdgCd"]: {"method": "current", "new_stdgCd": current["stdgCd"]},
        failed["stdgCd"]: {"method": "unmapped", "new_stdgCd": None, "reason": reason},
    }), encoding="utf-8")
    monkeypatch.setattr(rank_stores, "current_lookup", lambda key: pytest.fail("ranks queried codes"))
    monkeypatch.setattr(rank_stores, "urlopen", lambda url, *, timeout: respond(
        [{"bizesId": "remapped", "ldongCd": new_code}] if "&key=41593&" in url else []
    ))

    assert rank_stores.main([*args, "--ranks", "4-6"]) == 0

    summary = read_report(output / "summary.json")
    assert summary["verified_current_codes"] == ["4111700000", current["stdgCd"]]
    assert summary["remapped_count"] == 1
    assert summary["unmapped"] == [dict(failed, reason=reason)]
    assert summary["items"][0]["signguCd"] == "41593"
    assert summary["items"][0]["count"] == 1
    assert reason in (output / "index.html").read_text(encoding="utf-8")


@pytest.mark.parametrize("targets", [None, ["4159710400", "4159711600"]])
def test_manual_remap_overrides_automatic_mapping(tmp_path, monkeypatch, targets):
    old = "4159012900"
    item = dict(RANK_ITEM, stdgCd=old, sggNm="화성시", stdgNm="오산동", kind="dong")
    args, output = batch_args(tmp_path, monkeypatch, [item])
    (tmp_path / "code_remap.json").write_text(json.dumps({
        old: {"method": "name", "new_stdgCd": "4159510300"},
    }), encoding="utf-8")
    if targets is not None:
        (tmp_path / "code_remap_manual.json").write_text(json.dumps({
            old: {"method": "manual", "new_stdgCds": targets},
        }), encoding="utf-8")
    else:
        targets = ["4159710400", "4159711500"]
    monkeypatch.setattr(rank_stores, "current_lookup", lambda key: pytest.fail("manual mapping queried codes"))

    def open_fake(url, *, timeout):
        assert "&key=41597&" in url
        return respond([{"bizesId": code, "ldongCd": code} for code in targets])

    monkeypatch.setattr(rank_stores, "urlopen", open_fake)
    assert rank_stores.main([*args, "--top30"]) == 0
    summary = read_report(output / "summary.json")
    assert summary["remapped_count"] == summary["run_api_calls"] == 1
    report = read_report(output / summary["items"][0]["stores_path"])
    assert report["rank_item"]["remap_method"] == "manual"
    assert report["rank_item"]["store_stdgCds"] == targets
    assert [row["bizesId"] for row in report["items"]] == targets


@pytest.mark.parametrize("separate_district", [False, True])
def test_remap_matches_legacy_eupmyeon_prefix_from_collected_cache(
    tmp_path, monkeypatch, separate_district,
):
    old = "2771038000"
    new = "2771026800"
    item = dict(RANK_ITEM, stdgCd=old, stdgNm="구지면", kind="eupmyeon")
    args, output = batch_args(tmp_path, monkeypatch, [item])
    legacy_rows = [
        {"bizesId": "legacy", "ldongCd": "2771038025"},
        {"bizesId": "shared", "ldongCd": "2771038026"},
        {"bizesId": "neighbor", "ldongCd": "2771038125"},
    ]
    if separate_district:
        new = "2772026800"
        mapping = {"method": "split", "new_stdgCds": [new, "2772026900"]}
        cache = output / "_sgg"
        cache.mkdir(parents=True)
        (cache / "27710.json").write_text(json.dumps({
            "signguCd": "27710", "items": legacy_rows, "stdr_ym": "202609",
            "api_calls": 1, "district_total": len(legacy_rows),
        }), encoding="utf-8")
    else:
        mapping = {"method": "name", "new_stdgCd": new}
    (tmp_path / "code_remap.json").write_text(json.dumps({old: mapping}), encoding="utf-8")
    requests = []

    def open_fake(url, *, timeout):
        requests.append(url)
        assert f"&key={new[:5]}&" in url
        rows = [
            {"bizesId": "current", "ldongCd": new[:8] + "25"},
            {"bizesId": "shared", "ldongCd": new},
        ]
        return respond(rows if separate_district else rows + legacy_rows)

    monkeypatch.setattr(rank_stores, "urlopen", open_fake)
    assert rank_stores.main([*args, "--ranks", "4-4"]) == 0
    assert len(requests) == 1
    report = read_report(output / f"0004-{old}/stores.json")
    assert [row["bizesId"] for row in report["items"]] == ["current", "shared", "legacy"]
