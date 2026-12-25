"""Build every layer from cached sources, then write the layer index the app reads."""

import json

import pandas as pd

from pipeline.cache import now
from pipeline.config import AREA, BOUNDS, CHECKS, PROCESSED, WEB
from pipeline.layers import bike, places, streets, transit
from pipeline.provenance import LAYER_INFO, empty, to_geojson, write

EMPTY_REASONS = {
    "cyclist_fatalities": "No death is shown until a second source confirms it.",
    "road_condition": "No public pavement data found for the east end of Bloomingdale Ave. Placeholder.",
}


def build(**opts) -> dict:
    CHECKS.mkdir(parents=True, exist_ok=True)
    layers: dict = {}
    issues: list[dict] = []

    towns, town_check = streets.check_towns_against_tiger(streets.towns(**opts), **opts)
    layers["towns"] = towns
    seg, got = streets.segments(**opts)
    roads = layers["streets"] = streets.streets(seg, got, towns, streets.tiger_road_names(**opts))
    layers["parks"], park_check, park_issues = streets.check_parks_against_openspace(
        streets.parks(**opts), **opts
    )
    issues += [{"check": "parks", **i} for i in park_issues]
    layers["rail"] = streets.rail(seg, got, **opts)

    state = bike.njdot_roads(**opts)
    state_roads, state_date = (state[0], state[1].retrieved_at) if state else (None, "")
    layers["survey_routes"] = bike.survey_routes(roads, bike.njdot_ownership(roads, state_roads))
    layers["bike_facilities"] = bike.facilities(seg, got, roads, towns, **opts)
    layers["walnut_extension"] = bike.walnut_extension(roads)
    trails, gaps = bike.rail_trails(seg, got)
    issues += [{"check": "rail trails", **g} for g in gaps]
    layers["edge_arrows"] = bike.edge_arrows(trails)
    layers["rail_trails_proposed"] = bike.clip(trails)
    layers["wadsworth_path"] = bike.wadsworth(seg, got)
    layers["ss4a_corridors"], corridor_issues = bike.ss4a(state_roads, state_date, towns)
    issues += [{"check": "county corridors", **i} for i in corridor_issues]
    layers["survey_routes"] = bike.mark_focus_corridors(layers["survey_routes"], layers["ss4a_corridors"])
    layers["cyclist_fatalities"], fatal_list, fatal_issues = bike.fatalities(
        roads, towns, state_roads, **opts
    )
    issues += [{"check": "cyclist deaths", **i} for i in fatal_issues]
    layers["road_condition"] = bike.road_condition()

    layers["bus_routes"] = transit.bus_routes(towns, roads, **opts)
    layers["train_stations"] = transit.train_stations(**opts)
    pois, osm_only = places.poi_layers(towns, **opts)
    layers.update(pois)

    for name in LAYER_INFO:
        write(name, layers.get(name, empty(name)))
    (WEB / "bus_badges.geojson").write_text(to_geojson(transit.badges(layers["bus_routes"], towns)))
    _write_checks(
        layers,
        issues,
        {
            "parks_vs_njdep": park_check,
            "towns_vs_tiger": town_check,
            "cyclist_deaths": fatal_list,
            "osm_only_places": osm_only,
        },
    )
    index = layer_index(layers)
    (PROCESSED / "layers.json").write_text(json.dumps(index, indent=1) + "\n")
    return layers


def _write_checks(layers, issues, tables: dict) -> None:
    pd.DataFrame(issues, columns=["check", "corridor", "issue", "detail"]).to_csv(
        CHECKS / "issues.csv", index=False
    )
    pois = [g for n, g in layers.items() if n.startswith("poi_") and "address_offset_m" in g]
    table = pd.concat(
        [
            g[["layer", "name", "address", "town", "address_offset_m", "census_offset_m", "confidence"]]
            for g in pois
        ]
    )
    table.sort_values("address_offset_m", ascending=False).to_csv(
        CHECKS / "poi_address_offsets.csv", index=False
    )
    layers["bus_routes"][["route", "local_stops", "on_street_share", "confidence"]].to_csv(
        CHECKS / "bus_on_street.csv", index=False
    )
    for name, frame in tables.items():
        path = CHECKS / f"{name}.csv"
        if frame is not None and len(frame):
            frame.to_csv(path, index=False)
        else:
            path.unlink(missing_ok=True)


def layer_index(layers: dict) -> dict:
    entries = []
    for name, info in LAYER_INFO.items():
        gdf = layers[name]
        entry = {"id": name, "title": info["title"], "group": info["group"], "features": len(gdf)}
        if len(gdf):
            entry["sources"] = sorted(set(gdf["source"]))
            urls = gdf["source_url"].value_counts()
            entry["source_url"] = urls.index[0]
            entry["retrieved_at"] = max(gdf["retrieved_at"])
            entry["confidence"] = {k: int(v) for k, v in gdf["confidence"].value_counts().items()}
        else:
            entry["empty_reason"] = EMPTY_REASONS.get(
                name, "The source could not be reached on the last run."
            )
        entries.append(entry)
    return {"built_at": now(), "bounds": BOUNDS, "center": AREA["center"], "layers": entries}
