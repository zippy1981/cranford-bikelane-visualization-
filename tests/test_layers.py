"""Checks on the built data in data/processed. Run `uv run data` first if it is missing."""

import json

import geopandas as gpd
import pandas as pd
import pytest
import shapely

from pipeline import cache, validate
from pipeline.config import BOUNDS, CRS, METRIC, PROCESSED, load
from pipeline.layers import bike, places
from pipeline.provenance import LAYER_INFO, read
from pipeline.sources import remote

# From the project brief: requests out of 32 responses.
BRIEF = {
    "springfield": 28,
    "walnut": 24,
    "centennial": 23,
    "orange": 23,
    "bloomingdale": 18,
    "south_ave": 3,
    "n_union": 2,
    "s_union": 1,
    "union_unspecified": 1,
    "elizabeth": 1,
    "lexington": 1,
    "eastman": 1,
    "rail_trail": 2,
}


@pytest.mark.parametrize("check", validate.CHECKS, ids=lambda c: c.__name__)
def test_built_layers(check):
    assert check() == []


def test_config_matches_the_brief():
    spec = load("survey_roads")
    assert {k: r["requests"] for k, r in spec["roads"].items()} == BRIEF
    assert (spec["respondents"], spec["wants_protected"], spec["prefers_non_major"]) == (32, 18, 4)


def test_unspecified_union_is_counted_but_not_drawn():
    assert "union_unspecified" not in set(read("survey_routes")["road_key"])


def test_springfield_and_centennial_are_county_and_unproven_roads_are_flagged():
    routes = read("survey_routes").set_index("road_key")
    assert set(routes.loc[["springfield", "walnut", "centennial", "south_ave"], "owner"]) == {"county"}
    for key in ("lexington", "eastman"):
        row = routes.loc[key]
        assert row["owner_status"] == "confirmed" or row["confidence"] == "low"


def test_every_layer_is_listed_with_source_date_and_confidence():
    index = {x["id"]: x for x in json.loads((PROCESSED / "layers.json").read_text())["layers"]}
    # edge_arrows is part of the rail trail layer and has no row of its own.
    assert set(LAYER_INFO) - set(index) <= {"edge_arrows"}
    for layer in index.values():
        if layer["features"]:
            assert layer["sources"] and layer["retrieved_at"] and layer["confidence"], layer["id"]
        else:
            assert layer["empty_reason"], layer["id"]


def test_named_places_and_symbols():
    named = " ".join(read("poi_named")["name"])
    assert all(n in named for n in ("Son Rise", "Town Hardware", "Card$mart"))
    worship = read("poi_worship").set_index("name")
    temple = worship[worship.index.str.contains("Beth-El Mekor|Mekor Cha", regex=True)]
    assert len(temple) == 1 and temple["symbol"].iloc[0] == "star_of_david"


def test_fatalities_never_name_anyone_and_need_a_second_source():
    layer = read("cyclist_fatalities")
    assert set(layer["name"]) <= {"Cyclist killed"}
    if len(layer):
        assert (layer["second_source"].fillna("") != "").all()
        # News pages give names, so none are linked.
        assert not layer["second_source"].str.contains("http").any()


def test_newer_deaths_sit_where_the_police_put_them():
    deaths = read("cyclist_fatalities").set_index("date").to_crs(METRIC)
    streets = read("streets").to_crs(METRIC)
    spots = {
        "2025-08-04": ("Westfield", "North Avenue West", "Edgewood Avenue"),
        "2026-08-06": ("Mountainside", "New Providence Road", ""),
    }
    for date, (town, *names) in spots.items():
        for name in filter(None, names):
            street = streets[(streets["name"] == name) & (streets["town"] == town)]
            assert street.distance(deaths.loc[date, "geometry"]).min() < 20, name


def test_state_police_list_is_read_without_losing_or_adding_deaths(tmp_path):
    crash = (
        "<ACCIDENT DATE='08/04/2025'><LOCATION>County 610  MP 2</LOCATION><FATAL_B>{}</FATAL_B></ACCIDENT>"
    )
    towns = f"<MUNICIPALITY MNAME='ROSELLE PARK BORO'>{crash.format(1)}{crash.format(0)}</MUNICIPALITY>"
    path = tmp_path / "list.xml"
    path.write_text(f"<S><COUNTY CNAME='Union'>{towns}</COUNTY><COUNTY CNAME='Salem'/></S>")
    found = remote.njsp_cyclist_deaths(cache.Cached(path, {}))
    assert found.to_dict("records") == [
        {"date": "2025-08-04", "county": "Union", "town": "Roselle Park", "road": "County 610 MP 2"}
    ]


def test_a_death_without_a_second_source_is_listed_but_not_drawn():
    police = pd.DataFrame(
        [
            ["2025-01-02", "Union", "Cranford", "Elm St", "", ""],
            ["2025-01-02", "Hunterdon", "Union", "", "", ""],
        ],
        columns=["date", "county", "town", "road", "source_url", "retrieved_at"],
    )
    layer, listing, issues = bike.newer_fatalities(police, None, read("towns"), None)
    assert layer.empty and len(listing) == len(issues) == 1


def test_neighbouring_services_are_not_duplicates():
    names = set(read("poi_municipal")["name"])
    assert {"Cranford Fire Department", "Cranford Police Department"} <= names
    at = gpd.GeoSeries([shapely.Point(-74.30, 40.65)] * 3, crs=CRS)
    twins = gpd.GeoDataFrame(
        {
            "name": ["Elm Police Department", "Elm Fire Department", "Elm Fire Department HQ"],
            "confidence": [0.9, 0.9, 0.8],
            "address_key": "",
        },
        geometry=at,
    )
    assert sorted(places.dedupe(twins)["name"]) == ["Elm Fire Department", "Elm Police Department"]


def test_listing_backed_by_osm_is_not_moved_to_a_far_address_point():
    food = read("poi_food").to_crs(METRIC)
    osm = gpd.GeoSeries([shapely.Point(-74.3078482, 40.6542226)], crs=CRS).to_crs(METRIC).iloc[0]
    assert food[food["name"] == "Dunkin'"].distance(osm).min() < 20


def test_places_of_the_old_map_are_back():
    for layer, name in {
        "poi_schools": "Union College",
        "poi_municipal": "Cranford Community Center",
        "poi_local": "Children's Specialized Hospital",
        "poi_shopping": "Clark Commons",
        "poi_worship": "St Michael's Church",
    }.items():
        assert name in set(read(layer)["name"]), name


def test_road_checklist_offers_the_locust_of_the_old_map():
    offered = load("survey_roads")["highlight_shortlist"]
    streets = read("streets")
    towns = {n: set(streets.loc[streets["name"] == n, "town"]) for n in offered}
    assert {"Roselle", "Roselle Park"} <= towns["Locust Street"] and "Locust Avenue" not in offered


def test_county_corridors_match_their_mileposts():
    """Length on the map should equal the milepost span, except where the map edge cuts a corridor."""
    layer = read("ss4a_corridors").to_crs(METRIC)
    frame = gpd.GeoSeries([shapely.box(*BOUNDS)], crs=CRS).to_crs(METRIC).iloc[0].buffer(-50)
    whole = layer[layer.within(frame)]
    assert len(layer) >= 15 and len(whole) >= 10
    for r in whole.itertuples():
        start, end = (float(x) for x in r.mileposts.split(" to "))
        assert abs(r.geometry.length / 1609.344 - (end - start)) < 0.05, r.name


def test_road_owners_and_focus_corridors():
    routes = read("survey_routes").set_index("name")
    county = {
        "Springfield Ave": "CR 615",
        "Walnut Ave": "CR 632",
        "Centennial Ave": "CR 615",
        "South Ave": "CR 610",
    }
    assert dict(routes.loc[routes["owner"] == "county", "route"]) == county
    assert (routes["owner_status"] == "confirmed").all()
    assert list(routes.index[routes["focus_corridor"] != ""]) == ["South Ave"]


def test_warinanco_park_is_listed_as_an_existing_facility():
    existing = read("bike_facilities").set_index("name")
    assert existing.loc["Warinanco Park roadway", "confidence"] == "low"
    assert existing.loc["Roselle Park Bike Path", "confidence"] == "high"


def test_second_ave_lane_runs_from_locust_to_almost_warinanco():
    layer = read("bike_facilities").to_crs(METRIC).set_index("name")
    streets, parks = read("streets").to_crs(METRIC), read("parks").to_crs(METRIC)
    lane = layer.loc["2nd Ave bike lane, Roselle", "geometry"]
    ends = [shapely.Point(lane.coords[0]), shapely.Point(lane.coords[-1])]
    locust = streets[(streets["name"] == "Locust Street") & (streets["town"] == "Roselle")].union_all()
    park = parks[parks["name"] == "Warinanco Park"].union_all()
    assert ends[0].distance(locust) < 10 and 50 < ends[1].distance(park) < 250
    assert 1900 < lane.length < 2100
    if not load("proposals")["second_ave_lane"]["reviewed"]:
        row = layer.loc["2nd Ave bike lane, Roselle"]
        assert (row["confidence"], row["status"]) == ("low", "needs review")
