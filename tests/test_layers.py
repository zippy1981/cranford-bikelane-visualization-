"""Checks on the built data in data/processed. Run `uv run data` first if it is missing."""

import json

import pytest

from pipeline import validate
from pipeline.config import PROCESSED, load
from pipeline.provenance import LAYER_INFO, read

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
