import json
from concurrent.futures import ThreadPoolExecutor

import geopandas as gpd
import pandas as pd
import pytest
import requests
import shapely
import shapely.affinity
from PIL import Image

from pipeline import cache, diff_old, export, poster
from pipeline.config import CRS


@pytest.fixture
def scratch_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(cache, "RAW", tmp_path / "raw")
    monkeypatch.setattr(cache, "FETCH_LOG", tmp_path / "log.json")
    return tmp_path


def fetch(produce, **kw):
    return cache.cached("tiger", "roads", "bin", "https://example.org/x", "q", produce, **kw)


def down():
    raise requests.ConnectionError("no route")


def test_cache_records_time_and_checksum_and_is_reused(scratch_cache):
    first = fetch(lambda: b"abc")
    assert first.meta["sha256"] == cache.sha256(b"abc") and first.retrieved_at.endswith("Z")
    assert fetch(down).path == first.path  # not called


def test_json_downloads_are_not_overwritten_by_their_record(scratch_cache):
    got = cache.cached("overpass", "bike", "json", "https://example.org", "q", lambda: b'{"elements": []}')
    assert got.path.read_bytes() == b'{"elements": []}'
    assert cache.newest("overpass", "bike").meta["sha256"] == got.meta["sha256"]


def test_parallel_fetches_do_not_corrupt_the_log(scratch_cache):
    def one(i):
        cache.cached("tiger", f"part{i}", "bin", "https://example.org", "q", lambda: b"x" * i)
        return len(cache.read_log())

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(one, range(40)))
    assert len(cache.read_log()) == 40


def test_failed_refresh_keeps_the_old_copy_and_says_so(scratch_cache):
    first = fetch(lambda: b"abc")
    assert fetch(down, refresh=True).path == first.path
    assert cache.read_log()["tiger/roads"]["status"] == "stale"


def test_missing_source_is_logged_not_hidden(scratch_cache):
    with pytest.raises(cache.SourceUnavailable):
        fetch(down)
    assert cache.read_log()["tiger/roads"]["status"] == "unavailable"


def test_damaged_cache_is_noticed(scratch_cache):
    fetch(lambda: b"abc").path.write_bytes(b"xyz")
    with pytest.raises(RuntimeError, match="checksum"):
        fetch(down)


def test_old_map_diff(monkeypatch, tmp_path):
    monkeypatch.setattr(diff_old, "OLD_MAP", tmp_path / "old.geojson")
    monkeypatch.setattr(diff_old, "OLD_POIS", tmp_path / "none.csv")
    monkeypatch.setattr(diff_old, "OLD_PARKS", tmp_path / "parks.csv")
    monkeypatch.setattr(diff_old, "OLD_ROUTES", tmp_path / "none.csv")
    at = shapely.Point(-74.30, 40.65)
    old = gpd.GeoDataFrame(
        {
            "name": ["Orange Avenue School", "Moved Shop", "Gone Shop", "Jo Example"],
            "category": ["school", "shop", "shop", "cyclist fatality"],
        },
        geometry=[at, at, at, at],
        crs=CRS,
    )
    old.to_file(diff_old.OLD_MAP, driver="GeoJSON")
    pd.DataFrame({"name": ["Big Park", "Lost Park"]}).to_csv(diff_old.OLD_PARKS, index=False)
    new = gpd.GeoDataFrame(
        {
            "name": ["Orange Avenue School", "Moved Shop", "Big Park"],
            "layer": ["poi_schools", "poi_food", "parks"],
        },
        geometry=[at, shapely.Point(-74.302, 40.65), at.buffer(0.001)],
        crs=CRS,
    )
    table = diff_old.compare(diff_old.load_old(), new).set_index("old_name")
    assert table["result"].to_dict() == {
        "Orange Avenue School": "matches",
        "Moved Shop": "moved",
        "Gone Shop": "not in new data",
        "(crash record, name withheld)": "not in new data",
        "Big Park": "matches",
        "Lost Park": "not in new data",
    }
    assert 160 < table.loc["Moved Shop", "distance_m"] < 180


def test_old_map_diff_compares_roads_by_course_and_parks_by_ground():
    line = shapely.LineString([(-74.31, 40.65), (-74.29, 40.65)])
    halves = [
        shapely.LineString([(-74.31, 40.65), (-74.30, 40.65)]),
        shapely.LineString([(-74.30, 40.65), (-74.29, 40.65)]),
    ]
    far, park = shapely.affinity.translate(line, yoff=0.01), shapely.Point(-74.32, 40.66).buffer(0.002)
    old = gpd.GeoDataFrame(
        {
            "old_name": ["Elm Ave", "Oak Ave", "Memorial Park", "Exxon"],
            "old_kind": ["highlight_road", "highlight_road", "park", "poi"],
            "gas": [False, False, False, True],
        },
        geometry=[line, far, park, shapely.Point(-74.33, 40.65)],
        crs=CRS,
    )
    new = gpd.GeoDataFrame(
        {
            "layer": ["streets", "streets", "streets", "parks", "poi_gas"],
            "name": ["West Elm Avenue", "Elm Boulevard", "Oak Avenue", "", "Shell"],
            "route": "",
        },
        geometry=[*halves, line, park, shapely.Point(-74.3301, 40.65)],
        crs=CRS,
    )
    table = diff_old.compare(old, new).set_index("old_name")
    results = {
        "Elm Ave": "matches",
        "Oak Ave": "not in new data",
        "Memorial Park": "matches",
        "Exxon": "matches",
    }
    assert table["result"].to_dict() == results
    assert "Elm Boulevard" in table.loc["Elm Ave", "detail"] and table.loc["Exxon", "detail"] == "now Shell"


def test_a_memorial_park_is_not_taken_for_a_crash_record():
    park = pd.Series({"name": "Memorial Park", "layer": "park"})
    crash = pd.Series({"name": "Jo Example", "layer": "poi", "category_code": "fatal"})
    assert not diff_old._is_crash(park) and diff_old._is_crash(crash)


def test_poster_is_24_by_36_at_300_dpi_without_transit(tmp_path, monkeypatch):
    used, real = set(), poster.read
    monkeypatch.setattr(poster, "read", lambda n: used.add(n) or real(n))
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", None)
    with Image.open(poster.render(tmp_path / "p.png")) as image:
        assert image.size == (24 * 300, 36 * 300)
        assert image.info["dpi"] == pytest.approx((300, 300), abs=0.1)
    assert {"survey_routes", "streets", "parks", "walnut_extension"} <= used
    assert not used & {"bus_routes", "train_stations"}


def test_data_export_carries_provenance(tmp_path, monkeypatch):
    monkeypatch.setattr(export, "EXPORTS", tmp_path)
    monkeypatch.setattr(
        export, "LAYER_INFO", {n: {} for n in ("survey_routes", "poi_schools", "road_condition")}
    )
    export.data()
    wanted = {"source", "source_url", "retrieved_at", "confidence", "notes"}
    for name in ("survey_routes", "poi_schools"):
        assert wanted <= set(pd.read_csv(tmp_path / "layers" / f"{name}.csv").columns)
        features = json.loads((tmp_path / "layers" / f"{name}.geojson").read_text())["features"]
        assert features and wanted <= set(features[0]["properties"])
    assert {"lon", "lat"} <= set(pd.read_csv(tmp_path / "layers" / "poi_schools.csv").columns)
    assert (tmp_path / "cranford-bike-map-data.zip").exists()


def test_township_map_is_used_once_exported(tmp_path):
    from pipeline.layers.bike import township_map

    spec = {
        "file": "map.geojson",
        "exported_on": "2027-01-02",
        "source": "Township",
        "source_url": "https://x",
    }
    assert township_map(spec, tmp_path).empty
    line = gpd.GeoDataFrame(
        {"title": ["River loop"]}, geometry=[shapely.LineString([(-74.3, 40.65), (-74.31, 40.66)])]
    )
    line.set_crs("EPSG:4326").to_file(tmp_path / "map.geojson")
    got = township_map(spec, tmp_path)
    assert list(got["name"]) == ["River loop"] and got["retrieved_at"].iloc[0] == "2027-01-02"
    with pytest.raises(ValueError, match="exported_on"):
        township_map({**spec, "exported_on": ""}, tmp_path)


def test_new_survey_counts_need_no_downloads(tmp_path, monkeypatch):
    from pipeline.layers import bike
    from pipeline.provenance import read

    table = pd.DataFrame({k: [1, 0, 1] for k in read("survey_routes")["road_key"]})
    table.to_csv(tmp_path / "survey_public.csv", index=False)
    monkeypatch.setattr(bike, "SURVEY_PUBLIC", tmp_path / "survey_public.csv")
    got = bike.recount(read("survey_routes"))
    assert set(got["requests"]) == {2} and set(got["respondents"]) == {3}
    assert got["notes"].str.startswith("Counts from the survey file. ").all()


def test_offline_miss_leaves_the_log_alone(scratch_cache):
    with pytest.raises(cache.SourceUnavailable, match="not been downloaded"):
        fetch(lambda: b"", offline=True)
    assert cache.read_log() == {}
