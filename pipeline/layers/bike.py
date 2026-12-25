"""Survey routes, existing facilities, proposals, county corridors and safety layers."""

import math

import geopandas as gpd
import pandas as pd
import shapely
import yaml

from pipeline.cache import SourceUnavailable
from pipeline.config import AREA, BOUNDS, CONFIG, CRS, HOME, METRIC, SURVEY_PUBLIC, load
from pipeline.provenance import clip, empty, stamp
from pipeline.sources import overture, remote

OSM = "OpenStreetMap via Overture segments"


def survey_counts() -> tuple[dict[str, int], int, str]:
    """Requests per road, respondents and where the numbers came from."""
    roads = load("survey_roads")
    if SURVEY_PUBLIC.exists():
        table = pd.read_csv(SURVEY_PUBLIC)
        return {k: int(table[k].sum()) for k in roads["roads"] if k in table}, len(table), "survey file"
    return {k: r["requests"] for k, r in roads["roads"].items()}, roads["respondents"], "project brief"


def survey_routes(streets: gpd.GeoDataFrame, njdot: pd.DataFrame | None) -> gpd.GeoDataFrame:
    spec = load("survey_roads")
    counts, respondents, origin = survey_counts()
    local = streets[(streets["town"] == HOME) & (streets["class"] != "service")]
    rows = []
    for key, road in spec["roads"].items():
        if not road["osm_names"]:
            continue
        parts = local[local["name"].isin(road["osm_names"])]
        if parts.empty:
            raise ValueError(f"Survey road {road['label']} matches no street in {HOME}")
        owner = ownership(key, road, parts, njdot)
        note = owner.pop("note")
        rows.append(
            {
                "name": road["label"],
                "road_key": key,
                "requests": counts.get(key, 0),
                "respondents": respondents,
                "town": HOME,
                "osm_names": "; ".join(road["osm_names"]),
                **owner,
                "notes": f"Counts from the {origin}. {note}",
                "geometry": shapely.line_merge(shapely.union_all(parts.geometry.values)),
            }
        )
    return stamp(
        gpd.GeoDataFrame(rows, crs=CRS),
        "survey_routes",
        source=f"Resident survey; street line from {OSM}",
        source_url="https://www.openstreetmap.org/copyright",
        retrieved_at=streets["retrieved_at"].iloc[0],
    )


def ownership(key: str, road: dict, parts: gpd.GeoDataFrame, njdot: pd.DataFrame | None) -> dict:
    """Owner and route number, with `owner_status` saying how well it is supported.

    confirmed: NJDOT road network. supported: OSM's county route number matches the brief.
    unconfirmed: no route number in OSM, so this is still the old map's assumption.
    """
    refs = sorted({r for r in parts["route"] if r and r.startswith("CR")})
    brief = road.get("brief_route")
    if njdot is not None and key in njdot.index:
        row = njdot.loc[key]
        agree = not refs or row["owner"] == "county"
        return {
            "owner": row["owner"],
            "route": row["route"],
            "owner_status": "confirmed",
            "confidence": "high" if agree else "medium",
            "note": "Owner from the NJDOT road network.",
        }
    if refs:
        agree = brief is None or brief in " / ".join(refs)
        covered = parts[parts["route"] != ""].to_crs(METRIC).length.sum() / parts.to_crs(METRIC).length.sum()
        note = f"County route per OpenStreetMap ({', '.join(refs)}, tagged on {covered:.0%} of its length in {HOME})"
        note += " and the brief." if brief and agree else f"; the brief says {brief}." if brief else "."
        return {
            "owner": "county",
            "route": brief if agree and brief else refs[0],
            "owner_status": "supported" if agree and brief else "unconfirmed",
            "confidence": "medium",
            "note": note + " NJDOT check pending.",
        }
    return {
        "owner": road["assumed_owner"],
        "route": brief or "",
        "owner_status": "unconfirmed",
        "confidence": "low",
        "note": f"Unconfirmed: assumed to be a {road['assumed_owner']} road; no route number in OpenStreetMap.",
    }


def njdot_ownership(streets: gpd.GeoDataFrame, **opts) -> pd.DataFrame | None:
    """Owner per survey road from NJDOT route subtypes, matched by overlap with the street line."""
    try:
        got = remote.arcgis("njdot_roads", "roadway", load("sources")["njdot_roads"]["url"], **opts)
    except SourceUnavailable:
        return None
    state = gpd.read_file(got.path)
    state.columns = [c.upper() if c != "geometry" else c for c in state.columns]
    state = state.to_crs(METRIC)
    # NJDOT ROUTE_SUBTYPE: 1 interstate, 2 US, 3 NJ, 4 toll, 5 county 500 series, 6 county 600 series, 7 local.
    owner = {1: "state", 2: "state", 3: "state", 4: "authority", 5: "county", 6: "county", 7: "town"}
    subtype = pd.to_numeric(state["ROUTE_SUBTYPE"], errors="coerce")
    local = streets[streets["town"] == HOME].to_crs(METRIC)
    rows = {}
    for key, road in load("survey_roads")["roads"].items():
        if not road["osm_names"]:
            continue
        zone = local[local["name"].isin(road["osm_names"])].union_all().buffer(12)
        near = state[state.intersects(zone)]
        length = near.geometry.intersection(zone).length
        by_type = length[length > 40].groupby(subtype[near.index]).sum()
        if by_type.empty or int(by_type.idxmax()) not in owner:
            continue
        top = int(by_type.idxmax())
        numbers = near.loc[(subtype[near.index] == top) & (length > 40), "ROAD_NUM"].dropna().astype(str)
        number = numbers.mode().iloc[0].split(".")[0] if len(numbers) and top != 7 else ""
        prefix = {5: "CR ", 6: "CR ", 3: "NJ ", 2: "US "}.get(top, "")
        rows[key] = {
            "owner": owner[top],
            "route": f"{prefix}{number}" if number else "",
            "share": round(by_type.max() / by_type.sum(), 2),
        }
    return pd.DataFrame.from_dict(rows, orient="index") if rows else None


def facilities(seg, got, streets, town_layer, **opts) -> gpd.GeoDataFrame:
    """Existing bike paths and lanes. On-street lanes need OSM cycleway tags, which only Overpass carries."""
    paths = clip(seg[(seg["class"] == "cycleway")][["name", "osm", "geometry"]])
    paths["kind"] = "Off-street path"
    paths["source"], paths["confidence"] = OSM, "medium"
    paths["source_url"] = [overture.osm_url(o) for o in paths["osm"]]
    paths["name"] = paths["name"].fillna("Bike path")
    paths["notes"] = ""
    frames = [paths]

    spec = load("proposals")["second_ave_lane"]
    if spec["confirmed"]:
        second = streets[(streets["town"] == spec["town"]) & streets["name"].isin(spec["osm_names"])]
        frames.append(
            gpd.GeoDataFrame(
                [
                    {
                        "name": f"{spec['name']}, {spec['town']}",
                        "kind": "On-street lane",
                        "confidence": "low",
                        "source": f"Project brief; street line from {OSM}",
                        "notes": spec["notes"],
                        "source_url": "https://www.openstreetmap.org/copyright",
                        "geometry": shapely.line_merge(second.union_all()),
                    }
                ],
                crs=CRS,
            )
        )
    try:
        tagged = remote.overpass("bike", **opts)
    except SourceUnavailable:
        pass
    else:
        frames.append(on_street_lanes(clip(remote.overpass_frame(tagged)), tagged))
    out = gpd.GeoDataFrame(pd.concat(frames, ignore_index=True), crs=CRS)
    return stamp(out, "bike_facilities", source=OSM, source_url="", retrieved_at=got.retrieved_at)


LANE_WORDS = {
    "lane": "Bike lane",
    "track": "Protected bike lane",
    "shared_lane": "Shared lane markings",
    "opposite_lane": "Contraflow bike lane",
    "buffered_lane": "Buffered bike lane",
}


def on_street_lanes(ways: gpd.GeoDataFrame, got) -> gpd.GeoDataFrame:
    rows = []
    for way in ways.itertuples():
        tags = way.tags
        values = {tags.get(k) for k in ("cycleway", "cycleway:left", "cycleway:right", "cycleway:both")}
        kinds = [LANE_WORDS[v] for v in LANE_WORDS if v in values]
        if tags.get("highway") == "cycleway" or not kinds:
            continue  # off-street paths already come from Overture
        rows.append(
            {
                "name": tags.get("name", "Bike lane"),
                "kind": kinds[0],
                "osm": way.osm,
                "geometry": way.geometry,
                "source": "OpenStreetMap via Overpass",
                "source_url": overture.osm_url(way.osm),
                "retrieved_at": got.retrieved_at,
                "confidence": "medium",
                "notes": "",
            }
        )
    return gpd.GeoDataFrame(rows, geometry="geometry" if rows else [], crs=CRS)


def walnut_extension(streets: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Broadway between Walnut Ave and Westfield Ave, cut from the street network."""
    spec = load("proposals")["walnut_broadway"]
    named = {
        k: shapely.union_all(streets[streets["name"] == spec[k]].to_crs(METRIC).geometry.values)
        for k in ("from_street", "to_street")
    }
    metric = streets[streets["name"] == spec["street"]].to_crs(METRIC)
    line = shapely.line_merge(shapely.union_all(metric.geometry.values))
    parts = [line] if line.geom_type == "LineString" else list(line.geoms)
    reach = [p for p in parts if p.distance(named["from_street"]) < 5 and p.distance(named["to_street"]) < 30]
    if len(reach) != 1:
        raise ValueError(
            f"Expected one stretch of {spec['street']} from {spec['from_street']} to {spec['to_street']}, "
            f"found {len(reach)}"
        )
    gdf = gpd.GeoDataFrame(
        [
            {
                "name": spec["name"],
                "status": "proposed, approximate",
                "notes": spec["notes"],
                "description": spec["description"],
                "length_km": round(reach[0].length / 1000, 2),
                "geometry": reach[0],
            }
        ],
        crs=METRIC,
    ).to_crs(CRS)
    return stamp(
        gdf,
        "walnut_extension",
        source=f"Project brief; street line from {OSM}",
        source_url="https://www.openstreetmap.org/copyright",
        retrieved_at=streets["retrieved_at"].iloc[0],
        confidence="low",
    )


def rail_trails(seg: gpd.GeoDataFrame, got) -> tuple[gpd.GeoDataFrame, list[dict]]:
    """Corridors assembled from named OSM ways. Returns the layer and a list of gaps or missing ways."""
    rows, issues = [], []
    for key, spec in load("proposals")["rail_trails"].items():
        hits = seg[seg["osm_all"].map(lambda ids, want=set(spec["osm_ways"]): bool(want & set(ids)))]
        hits = hits[hits["subtype"] == "rail"]
        found = {i for ids in hits["osm_all"] for i in ids}
        missing = [w for w in spec["osm_ways"] if w not in found]
        if missing:
            issues.append({"corridor": key, "issue": "OSM ways missing", "detail": ", ".join(missing)})
        whole = shapely.line_merge(shapely.union_all(hits.to_crs(METRIC).geometry.values))
        parts = [whole] if whole.geom_type == "LineString" else list(whole.geoms)
        for gap in _gaps(parts):
            issues.append(
                {
                    "corridor": key,
                    "issue": "gap in corridor",
                    "detail": f"{gap:.0f} m not covered by OSM rail ways",
                }
            )
        rows.append(
            {
                "name": spec["name"],
                "corridor": key,
                "status": "proposed, approximate",
                "notes": spec["notes"],
                "description": spec["description"],
                "continues": spec.get("continues", ""),
                "reference": spec["source_ref"],
                "length_km": round(whole.length / 1000, 1),
                "geometry": gpd.GeoSeries([whole], crs=METRIC).to_crs(CRS).iloc[0],
            }
        )
    layer = gpd.GeoDataFrame(rows, crs=CRS)
    return stamp(
        layer,
        "rail_trails_proposed",
        source=f"{OSM} (abandoned and disused rail)",
        source_url="https://www.openstreetmap.org/copyright",
        retrieved_at=got.retrieved_at,
        confidence="low",
    ), issues


def _gaps(parts: list, minimum: float = 40) -> list[float]:
    """Distances bridging disconnected pieces, via a minimum spanning tree."""
    import networkx as nx

    graph = nx.Graph()
    graph.add_nodes_from(range(len(parts)))
    for i, a in enumerate(parts):
        for j in range(i + 1, len(parts)):
            graph.add_edge(i, j, weight=a.distance(parts[j]))
    return sorted(
        (d["weight"] for *_, d in nx.minimum_spanning_edges(graph, data=True) if d["weight"] > minimum),
        reverse=True,
    )


def edge_arrows(trails: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """An arrow with a label wherever a proposed trail leaves the map."""
    west, south, east, north = BOUNDS
    frame = shapely.box(*BOUNDS).exterior
    rows = []
    for trail in trails.itertuples():
        crossing = trail.geometry.intersection(frame)
        for point in getattr(crossing, "geoms", [crossing]):
            if point.is_empty:
                continue
            inside = (
                point.buffer(0.004).intersection(trail.geometry).intersection(shapely.box(*BOUNDS)).centroid
            )
            squash = math.cos(math.radians(point.y))
            bearing = math.degrees(math.atan2((point.x - inside.x) * squash, point.y - inside.y)) % 360
            rows.append(
                {
                    "name": f"{trail.name.split(' (')[0]} continues {trail.continues or 'past the map edge'}",
                    "bearing": round(bearing),
                    "geometry": shapely.Point(inside.x, inside.y),
                }
            )
    if not rows:
        return empty("edge_arrows")
    return stamp(
        gpd.GeoDataFrame(rows, crs=CRS),
        "edge_arrows",
        source=trails["source"].iloc[0],
        source_url=trails["source_url"].iloc[0],
        retrieved_at=trails["retrieved_at"].iloc[0],
        confidence="low",
    )


def wadsworth(seg: gpd.GeoDataFrame, got) -> gpd.GeoDataFrame:
    spec = load("proposals")["wadsworth_path"]
    path = seg[seg["osm"] == spec["osm_way"]]
    if path.empty:
        return empty("wadsworth_path")
    line = shapely.line_merge(shapely.union_all(path.geometry.values))
    union = seg[seg["name"].isin(["North Union Avenue", "Union Avenue North"])].union_all()
    ends = sorted(
        (shapely.Point(line.coords[0]), shapely.Point(line.coords[-1])), key=lambda p: p.distance(union)
    )
    rows = [
        {
            "name": spec["name"],
            "kind": "path",
            "notes": spec["notes"],
            "geometry": line,
            "confidence": "medium",
        }
    ]
    for label, end in zip(("North Union Ave end", "Wadsworth Terrace end"), ends, strict=True):
        rows.append(
            {
                "name": f"Candidate bollard location: {label}",
                "kind": "bollard",
                "geometry": end,
                "confidence": "low",
                "notes": spec["description"] + " " + spec["notes"],
            }
        )
    gdf = gpd.GeoDataFrame(rows, crs=CRS)
    gdf["description"] = spec["description"]
    return stamp(
        gdf,
        "wadsworth_path",
        source=OSM,
        source_url=overture.osm_url(spec["osm_way"]),
        retrieved_at=got.retrieved_at,
    )


def ss4a(streets: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    spec = load("proposals")["ss4a"]
    rows = []
    for road in spec["corridors"]:
        parts = streets[
            streets["name"].isin(road["osm_names"])
            & streets["town"].isin(AREA["core_towns"])
            & (streets["class"] != "service")
        ]
        if "town" in road:
            parts = parts[parts["town"] == road["town"]]
        refs = {r for r in parts["route"] if road["route"] in r}
        # Same-named streets in other towns are not the corridor: keep pieces carrying the route number, if any do.
        if refs:
            tagged = parts[parts["route"].isin(refs)]
            parts = parts[parts["town"].isin(tagged["town"])]
        note = (
            "Named in the brief and in press coverage of the plan."
            if road["corroborated"]
            else "Named in the brief only; not found in press coverage of the plan."
        )
        rows.append(
            {
                "name": f"{road['name']} ({road['route']})",
                "route": road["route"],
                "geometry": shapely.line_merge(parts.union_all()),
                "confidence": "medium" if road["corroborated"] else "low",
                "notes": f"{note} Appendix H itself is not checked yet, so corridor limits are approximate.",
            }
        )
    return stamp(
        gpd.GeoDataFrame(rows, crs=CRS),
        "ss4a_corridors",
        source=spec["source"],
        source_url=spec["source_url"],
        retrieved_at=streets["retrieved_at"].iloc[0],
    )


def fatalities(**opts) -> tuple[gpd.GeoDataFrame, pd.DataFrame]:
    """FARS cyclist deaths. A point is shown only once config/fatality_checks.yaml names a second source."""
    found = []
    for year in AREA["fars_years"]:
        try:
            got = remote.fars(year, **opts)
        except SourceUnavailable:
            continue
        points = clip(remote.fars_cyclist_deaths(got))
        points["source_url"], points["retrieved_at"] = got.meta["url"], got.retrieved_at
        found.append(points)
    if not found:
        return empty("cyclist_fatalities"), pd.DataFrame()
    crashes = gpd.GeoDataFrame(pd.concat(found, ignore_index=True), crs=CRS)
    crashes["case_id"] = crashes["YEAR"].astype(str) + "-" + crashes["ST_CASE"].astype(str)
    checks_file = CONFIG / "fatality_checks.yaml"
    checks = (yaml.safe_load(checks_file.read_text()) or {}) if checks_file.exists() else {}
    crashes["verified"] = crashes["case_id"].isin(checks)
    listing = pd.DataFrame(
        {
            "case_id": crashes["case_id"],
            "date": [f"{r.YEAR}-{r.MONTH:02d}-{r.DAY:02d}" for r in crashes.itertuples()],
            "location": [
                " and ".join(
                    str(x).title() for x in (r.TWAY_ID, r.TWAY_ID2) if isinstance(x, str) and x.strip()
                )
                for r in crashes.itertuples()
            ],
            "lon": crashes.geometry.x.round(5),
            "lat": crashes.geometry.y.round(5),
            "second_source": crashes["verified"],
        }
    )
    shown = crashes[crashes["verified"]].copy()
    if shown.empty:
        return empty("cyclist_fatalities"), listing
    shown = shown.assign(
        name="Cyclist killed",
        date=listing["date"],
        location=listing["location"],
        second_source=[checks[c] for c in shown["case_id"]],
    )
    keep = ["name", "date", "location", "case_id", "second_source", "source_url", "retrieved_at", "geometry"]
    return stamp(
        shown[keep],
        "cyclist_fatalities",
        source="NHTSA FARS",
        source_url="",
        retrieved_at="",
        confidence="high",
        notes="Confirmed by a second source",
    ), listing


def road_condition(**opts) -> gpd.GeoDataFrame:
    """Placeholder. No public pavement data was found for Bloomingdale Ave; see docs/data_sources.md."""
    return empty("road_condition")
