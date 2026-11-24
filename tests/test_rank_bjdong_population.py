import io
import json
from datetime import date
from http.client import BadStatusLine, IncompleteRead
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit

import pytest

from scripts import rank_bjdong_population as ranker


YM = "202510"
KEY = "sample%2Bkey%3D"
UIJEONGBU = "4115000000"
DONG = "4115010100"


def dong(code=DONG, population=63923):
    return {"stdgCd": code, "ctpvNm": "경기도", "sggNm": "의정부시",
            "stdgNm": "의정부동", "statsYm": YM, "totNmprCnt": str(population),
            "hhCnt": "36797"}


def envelope(items="", *, code="0", total=0):
    return {"Response": {"head": {"resultCode": code, "totalCount": str(total)},
                         "items": items}}


def fake_api(monkeypatch, respond):
    calls = []

    def open_url(url, timeout):
        assert timeout == 60
        assert url.endswith("&serviceKey=" + KEY)
        params = parse_qs(urlsplit(url).query)
        calls.append((url, params))
        return io.StringIO(json.dumps(respond(url, params)))

    monkeypatch.setattr(ranker, "urlopen", open_url)
    return ranker.PopulationAPI(KEY, YM), calls


def test_nodata_is_empty_without_retry(monkeypatch):
    api, calls = fake_api(monkeypatch, lambda *_: envelope(code="3"))
    assert api.population(UIJEONGBU, 3) == []
    assert api.calls == len(calls) == 1


def test_single_item_and_pagination(monkeypatch):
    rows = [dong(), dong("4115010200"), dong("4115010300")]

    def respond(_url, params):
        assert params["stdgCd"] == [UIJEONGBU]
        assert params["lv"] == ["3"]
        assert params["srchFrYm"] == params["srchToYm"] == [YM]
        assert params["regSeCd"] == ["1"]
        assert params["type"] == ["JSON"]
        assert params["numOfRows"] == ["1000"]
        items = rows[:2] if params["pageNo"] == ["1"] else rows[2]
        return envelope({"item": items}, total=3)

    api, calls = fake_api(monkeypatch, respond)
    assert api.population(UIJEONGBU, 3) == rows
    assert [params["pageNo"] for _, params in calls] == [["1"], ["2"]]


def test_rank_deduplicates_sorts_and_calculates_ratios():
    rows = [dong(DONG, 30), dong("4115010200", 50), dong("4115010300", 15),
            dong("4115010400", 5), dong(DONG, 30)]
    result = ranker.rank_rows([ranker.normalize_dong(row, UIJEONGBU, YM) for row in rows])
    assert (result["count"], result["total_population"], result["top30_count"]) == (4, 100, 2)
    items = result["items"]
    assert [item["rank"] for item in items] == [1, 2, 3, 4]
    assert [item["population"] for item in items] == [50, 30, 15, 5]
    assert [item["cum_ratio"] for item in items] == pytest.approx([.5, .8, .95, 1])
    assert [item["top30"] for item in items] == [True, True, False, False]
    assert items[0]["households"] == 36797


def test_district_fallback_uses_registered_dong(monkeypatch):
    registered = "4115010900"

    def respond(url, params):
        if url.startswith(ranker.CODE_URL):
            assert params["locatadd_nm"] == ["경기도 의정부시"]
            return {"StanReginCd": [
                {"head": [{"totalCount": 3}, {"RESULT": {"resultCode": "INFO-0"}}]},
                {"row": [{"region_cd": unrelated} for unrelated in
                         ("4111010100", registered, UIJEONGBU)]},
            ]}
        if params["stdgCd"] == [UIJEONGBU]:
            return envelope(code="3")
        assert params["stdgCd"] == [registered]
        return envelope({"item": [dong(), dong(registered)]}, total=2)

    api, calls = fake_api(monkeypatch, respond)
    rows = ranker.fetch_district(api, UIJEONGBU, "경기도 의정부시", [])
    assert [item["stdgCd"] for item in rows] == [DONG, registered]
    assert len(calls) == 3


def test_district_targets_use_chungbuk_district_names(monkeypatch):
    districts = [
        ("4311000000", "청주시"),
        ("4311100000", "청주시 상당구"),
        ("4374000000", "영동군"),
        ("4374500000", "증평군"),
    ]
    rows = [{"stdgCd": code, "sggNm": name} for code, name in districts]
    api, _ = fake_api(monkeypatch, lambda *_: envelope(rows, total=len(rows)))

    targets = ranker.district_targets(api, "4300000000", "충청북도")
    assert targets == {code: (f"충청북도 {name}", []) for code, name in districts[1:]}

    rows[0].pop("sggNm")
    rows[0]["stdgNm"] = "청주시"
    assert ranker.district_targets(api, "4300000000", "충청북도") == {
        districts[0][0]: ("충청북도 청주시", []), **targets
    }


def test_discovery_skips_parent_and_resumes_only_matching_month(monkeypatch, tmp_path):
    province = "4100000000"
    city, ward = "4111000000", "4111100000"

    def respond(_url, params):
        level = params["lv"]
        if level == ["1"]:
            assert "stdgCd" not in params
            return envelope({"item": [{"stdgCd": province}, {"stdgCd": "5300000000"}]}, total=2)
        if level == ["2"]:
            assert params["stdgCd"] == [province]
            rows = [{"stdgCd": code, "ctpvNm": "경기도", "sggNm": name} for code, name in
                    [(city, "수원시"), (ward, "수원시 장안구"), (UIJEONGBU, "의정부시")]]
            return envelope({"item": rows}, total=len(rows))
        code, = params["stdgCd"]
        assert code in {ward, UIJEONGBU}
        row = dong("4111110100" if code == ward else DONG)
        row["statsYm"] = params["srchFrYm"][0]
        return envelope({"item": row}, total=1)

    api, calls = fake_api(monkeypatch, respond)
    assert "5300000000" in ranker.discover_sidos(api, [])[0]
    api, calls = fake_api(monkeypatch, respond)
    limit = ranker.parse_sido(["41"])
    first = ranker.collect(api, tmp_path, limit)
    assert first["errors"] == []
    assert first["source"] == "api_lv1"
    assert first["api_calls"] == 4
    assert first["count"] == 2
    assert {path.name for path in tmp_path.iterdir()} == {f"{ward}.json", f"{UIJEONGBU}.json"}
    assert all(KEY not in path.read_text() for path in tmp_path.iterdir())

    api, calls = fake_api(monkeypatch, respond)
    resumed = ranker.collect(api, tmp_path, limit)
    assert resumed["api_calls"] == 2
    assert resumed["items"] == first["items"]
    assert all(params["lv"] != ["3"] for _, params in calls)

    api, calls = fake_api(monkeypatch, respond)
    api.ym = "202511"
    assert ranker.collect(api, tmp_path, limit)["api_calls"] == 4


def test_national_discovery_uses_fixed_list_after_both_queries(monkeypatch):
    api, calls = fake_api(monkeypatch, lambda *_: envelope(code="3"))
    errors = []
    sidos, source = ranker.discover_sidos(api, errors)
    assert source == "fallback_codes"
    assert set(sidos) == {prefix + "00000000" for prefix in ranker.SIDO_PREFIXES}
    assert [params.get("stdgCd") for _, params in calls] == [None, ["0000000000"]]
    assert not errors


def test_retry_counts_and_masks_key(monkeypatch):
    delays = []

    def fail(url, timeout):
        raise URLError(f"error includes original URL {url} and decoded key sample+key=")

    monkeypatch.setattr(ranker, "urlopen", fail)
    monkeypatch.setattr(ranker, "sleep", delays.append)
    api = ranker.PopulationAPI(KEY, YM)
    with pytest.raises(ranker.ApiError) as error:
        api.population(UIJEONGBU, 3)
    assert api.calls == 3
    assert delays == [1, 2]
    message = str(error.value)
    assert "serviceKey=***" in message
    assert KEY not in message and "sample+key=" not in message


def test_http_exceptions_retry_and_collection_continues(monkeypatch, tmp_path):
    province = "4100000000"
    failed_district = "4113000000"
    delays = []
    recovered = False

    def respond(_url, params):
        nonlocal recovered
        if params["lv"] == ["1"]:
            return envelope([{"stdgCd": province}], total=1)
        if params["lv"] == ["2"]:
            return envelope([{"stdgCd": code} for code in (failed_district, UIJEONGBU)],
                            total=2)
        if params["stdgCd"] == [failed_district]:
            raise BadStatusLine("invalid status line")
        if not recovered:
            recovered = True
            raise IncompleteRead(b"partial response")
        return envelope([dong()], total=1)

    api, calls = fake_api(monkeypatch, respond)
    monkeypatch.setattr(ranker, "sleep", delays.append)

    result = ranker.collect(api, tmp_path, workers=1)

    assert [item["stdgCd"] for item in result["items"]] == [DONG]
    assert [params["stdgCd"][0] for _, params in calls if params["lv"] == ["3"]] == [
        failed_district, failed_district, failed_district, UIJEONGBU, UIJEONGBU
    ]
    assert delays == [1, 2, 1]
    error, = result["errors"]
    assert (error["lv"], error["stdgCd"]) == (3, failed_district)
    assert "네트워크 요청 실패" in error["reason"]
    assert "serviceKey=***" in error["reason"]
    assert KEY not in error["reason"]


@pytest.mark.parametrize(("today", "expected"), [
    (date(2026, 11, 24), "202609"), (date(2026, 1, 1), "202511"),
    (date(2026, 2, 1), "202512"),
])
def test_default_month(today, expected):
    assert ranker.default_ym(today) == expected
