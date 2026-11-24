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
