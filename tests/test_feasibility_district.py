import json
from math import degrees

import pytest

from feasibility import district


LAT, LON = 37.5, 127.0


def _write(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _store(name, distance_m, large="숙박", medium="호텔", **fields):
    return {
        "bizesId": name, "bizesNm": name, "lat": str(LAT + degrees(distance_m / district.EARTH_M)),
        "lon": str(LON), "indsLclsNm": large, "indsMclsNm": medium, "indsSclsNm": medium, **fields,
    }


def test_radius_shares_nearest_lodging_and_duplicate_reports(tmp_path):
    lodging = [_store(f"호텔 {distance}", distance) for distance in [450, 40, 70, 110, 180, 230]]
    food = _store("식당", 300 - .01, "음식", "한식")
    retail = _store("상점", 300 + .01, "소매", "종합 소매")
    _write(tmp_path / "vacancy/runs/rank/1111010100/stores.json",
           {"rank_item": {"stdgCd": "1111010100"}, "items": [*lodging, food, retail]})
    _write(tmp_path / "vacancy/another-run/stores.json",
           [food, _store("반경 밖", 500.01), {"bizesNm": "좌표 없음"}, {"lat": "nan", "lon": LON}])

    result = district.DistrictData(tmp_path).summarize(LAT, LON)
    assert result["status"] == "available"
    inner, outer = result["radii"]
    assert (inner["radius_m"], inner["total"], inner["lodging_count"]) == (300, 6, 5)
    assert (outer["radius_m"], outer["total"], outer["lodging_count"]) == (500, 8, 6)
    assert inner["food_share_pct"] == 16.7 and inner["retail_share_pct"] == 0
    assert outer["food_share_pct"] == outer["retail_share_pct"] == 12.5
    assert inner["large"][0] == {"name": "숙박", "count": 5, "share_pct": 83.3}
    assert outer["medium"][0] == {"name": "호텔", "count": 6, "share_pct": 75}
    assert [row["name"] for row in outer["nearest_lodging"]] == [f"호텔 {m}" for m in [40, 70, 110, 180, 230]]
    assert [row["distance_m"] for row in outer["nearest_lodging"]] == pytest.approx([40, 70, 110, 180, 230])


def test_persisted_index_only_loads_nearby_files_and_refreshes_changed_entries(tmp_path, monkeypatch):
    near = tmp_path / "vacancy/runs/1111010100/stores.json"
    far = tmp_path / "other-stores/2611010100/stores.json"
    _write(near, [_store("근처", 100)])
    _write(far, [_store("멀리", 100, lon=129)])
    sources = district.DistrictData(tmp_path)
    expected = sources.summarize(LAT, LON)
    saved = json.loads(sources.cache.read_text(encoding="utf-8"))
    assert set(saved["files"]) == {near.relative_to(tmp_path).as_posix(), far.relative_to(tmp_path).as_posix()}
    reads = []
    read_json = district._json

    def record(path):
        reads.append(path)
        return read_json(path)

    monkeypatch.setattr(district, "_json", record)
    district._load_stores.cache_clear()
    restarted = district.DistrictData(tmp_path)
    assert restarted.summarize(LAT, LON) == expected
    assert restarted.summarize(LAT, LON) == expected
    assert reads == [sources.cache, near]

    _write(far, [_store("새로 수집한 근처 숙박 시설", 200)])
    assert district.DistrictData(tmp_path).summarize(LAT, LON)["radii"][0]["total"] == 2


def test_missing_store_data_suggests_legal_dong_from_pnu_or_address(tmp_path):
    _write(tmp_path / "vacancy/priority/bjdong_population_rank.json", {"items": [
        {"stdgCd": "1111010100", "sggNm": "종로구", "stdgNm": "청운동"},
        {"stdgCd": "1111010200", "sggNm": "종로구", "stdgNm": "신교동"},
    ]})
    sources = district.DistrictData(tmp_path)
    assert sources.summarize(None, None)["status"] == "no_coordinates"
    result = sources.summarize(LAT, LON, pnu="1111010100100020003")
    assert result == {"status": "uncollected", "message": "이 지역 상가 자료 미수집",
                      "collection_codes": ["1111010100"], "radii": []}
    assert sources.summarize(LAT, LON, address="서울특별시 종로구 청운동 2-3") == result


def test_lodging_uses_only_corrected_large_and_medium_categories(tmp_path):
    misclassified = _store("농심코코이찌방야역삼GFC점", 50, "숙박", "일반 숙박")
    misclassified["bizesId"] = "MA0106202504A0132374"
    lodging_name_only = _store("호텔 구내식당", 60, "", "한식", **{"bldNm": "호텔", "indsSclsNm": "숙박"})
    restaurant = _store("농심코코이찌방야역삼GFC점", 70, "음식", "일식")
    lodging = _store("시설", 100, "", "기타 숙박")
    _write(tmp_path / "stores.json", [misclassified, lodging_name_only, restaurant, lodging])
    nearby = district.DistrictData(tmp_path).summarize(LAT, LON)["radii"][0]
    assert nearby["lodging_count"] == 1
    assert nearby["nearest_lodging"] == [{"name": "시설", "distance_m": 100}]
    assert nearby["food_share_pct"] == 50
