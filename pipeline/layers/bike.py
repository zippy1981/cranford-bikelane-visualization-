"""Survey routes, existing facilities, proposals, county corridors and safety layers."""

import math

import geopandas as gpd
import pandas as pd
import shapely
import shapely.ops

from pipeline.cache import SourceUnavailable
from pipeline.config import AREA, BOUNDS, CORE_TOWNS, CRS, HOME, METRIC, ROOT, SURVEY_PUBLIC, load
from pipeline.layers.streets import with_town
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


def recount(routes: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Put the current survey counts on routes that are already built, so a new survey file needs no downloads."""
    counts, respondents, origin = survey_counts()
    out = routes.assign(requests=[counts.get(k, 0) for k in routes["road_key"]], respondents=respondents)
    out["notes"] = out["notes"].str.replace(
        r"^Counts from the [^.]+", f"Counts from the {origin}", regex=True
    )
    return out


def ownership(key: str, road: dict, parts: gpd.GeoDataFrame, njdot: pd.DataFrame | None) -> dict:
    """Owner and route number, with `owner_status` saying how well it is supported.

    confirmed: NJDOT road network. supported: OSM's county route number matches the brief.
    unconfirmed: no route number in OSM, so this is still the old map's assumption.
    """
    refs = sorted({r for r in parts["route"] if r and r.startswith("CR")})
    brief = road.get("brief_route")
    if njdot is not None and key in njdot.index:
        row = njdot.loc[key]
        # OpenStreetMap is the second source: it tags county roads with a route number and local roads with none.
        agree = bool(refs) == (row["owner"] == "county") and (not brief or brief == row["route"])
        what = f"{row['route']}, a county route" if row["owner"] == "county" else "a local road"
        note = f"NJDOT's road network lists it as {what} for {row['share']:.0%} of its length."
        if row["also"]:
            note += f" Part of it is {row['also']}."
        note += (
            " OpenStreetMap agrees."
            if agree
            else f" OpenStreetMap differs ({', '.join(refs) or 'no route number'})."
        )
        return {
            "owner": row["owner"],
            "route": row["route"],
            "owner_status": "confirmed",
            "confidence": "high" if agree else "medium",
            "note": note,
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


# NJDOT ROUTE_SUBTYPE, checked against the route names in the data. 8 is ramps, which say nothing about the road.
SUBTYPE = {
    1: ("state", "I-"),
    2: ("state", "US "),
    3: ("state", "NJ "),
    4: ("authority", "Toll road "),
    5: ("county", "CR "),
    6: ("county", "CR "),
    7: ("town", ""),
}


def njdot_roads(**opts) -> tuple[gpd.GeoDataFrame, object] | None:
    try:
        got = remote.arcgis("njdot_roads", "roadway", load("sources")["njdot_roads"]["url"], **opts)
    except SourceUnavailable:
        return None
    roads = gpd.read_file(got.path).to_crs(METRIC)
    roads["ROUTE_SUBTYPE"] = pd.to_numeric(roads["ROUTE_SUBTYPE"], errors="coerce")
    return roads[roads["ACTIVE"] == "Y"], got


def njdot_ownership(streets: gpd.GeoDataFrame, state: gpd.GeoDataFrame | None) -> pd.DataFrame | None:
    """Owner per survey road from NJDOT route subtypes, matched by overlap with the street line."""
    if state is None:
        return None
    state = state[state["ROUTE_SUBTYPE"].isin(SUBTYPE)]
    local = streets[streets["town"] == HOME].to_crs(METRIC)
    rows = {}
    for key, road in load("survey_roads")["roads"].items():
        if not road["osm_names"]:
            continue
        zone = local[local["name"].isin(road["osm_names"])].union_all().buffer(15)
        near = state[state.intersects(zone)]
        length = near.geometry.intersection(zone).length
        near, length = near[length > 60], length[length > 60]  # drops side streets clipped at the corner
        if near.empty:
            continue
        owner = near["ROUTE_SUBTYPE"].map(lambda s: SUBTYPE[int(s)][0])
        label = near["ROUTE_SUBTYPE"].map(lambda s: SUBTYPE[int(s)][1])
        label = (label + near["ROAD_NUM"].fillna("").astype(str)).where(owner != "town", "").str.strip()
        by_owner, by_route = length.groupby(owner).sum(), length.groupby(label).sum()
        top = by_owner.idxmax()
        route = by_route[[r for r in by_route.index if r in set(label[owner == top])]].idxmax()
        also = [r for r, m in by_route.items() if r and r != route and m > 150]
        rows[key] = {
            "owner": top,
            "route": route,
            "share": by_owner.max() / by_owner.sum(),
            "also": " and ".join(also),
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
    for way, known in load("proposals")["known_paths"].items():
        paths.loc[paths["osm"] == way, list(known)] = list(known.values())
    frames = [paths]

    for loop in load("proposals")["park_loops"]:
        line = shapely.line_merge(streets[streets["name"].isin(loop["osm_names"])].union_all())
        row = {"name": loop["name"], "kind": loop["kind"], "notes": loop["notes"], "geometry": line}
        row |= {"source": f"Project brief; street line from {OSM}", "confidence": "low"}
        row["source_url"] = "https://www.openstreetmap.org/copyright"
        frames.append(gpd.GeoDataFrame([row], crs=CRS))

    spec = load("proposals")["second_ave_lane"]
    row = {"name": f"{spec['name']}, {spec['town']}", "kind": "On-street lane", "notes": spec["notes"]}
    row |= {"source": f"Project owner; street line from {OSM}"}
    row |= {"confidence": "medium"} if spec["reviewed"] else {"confidence": "low", "status": "needs review"}
    row |= {"source_url": "https://www.openstreetmap.org/copyright", "geometry": second_ave(spec, streets)}
    frames.append(gpd.GeoDataFrame([row], crs=CRS))
    frames.append(township_map(load("proposals")["township_map"]))
    try:
        tagged = remote.overpass("bike", **opts)
    except SourceUnavailable:
        pass
    else:
        frames.append(on_street_lanes(clip(remote.overpass_frame(tagged)), tagged))
    out = gpd.GeoDataFrame(pd.concat(frames, ignore_index=True), crs=CRS)
    return stamp(out, "bike_facilities", source=OSM, source_url="", retrieved_at=got.retrieved_at)


def second_ave(spec: dict, streets: gpd.GeoDataFrame):
    """The street from its crossing with `from_street` to its east end."""
    town = streets[streets["town"] == spec["town"]].to_crs(METRIC)
    cross = town[town["name"] == spec["from_street"]].union_all()
    line = shapely.line_merge(town[town["name"].isin(spec["osm_names"])].union_all())
    line = next(g for g in shapely.get_parts(line) if g.distance(cross) < 5)
    if line.coords[0][0] > line.coords[-1][0]:
        line = line.reverse()  # run west to east
    start = line.project(line.intersection(cross.buffer(5)).centroid)
    return gpd.GeoSeries([shapely.ops.substring(line, start, line.length)], crs=METRIC).to_crs(CRS).iloc[0]


def township_map(spec: dict, root=ROOT) -> gpd.GeoDataFrame:
    """Lines from Cranford's own bike map, once someone has exported it by hand. Empty until then."""
    path = root / spec["file"]
    if not path.exists():
        return gpd.GeoDataFrame({"name": []}, geometry=[], crs=CRS)
    if not spec["exported_on"]:
        raise ValueError(f"{spec['file']} is there, but township_map.exported_on in proposals.yaml is empty")
    drawn = gpd.read_file(path).to_crs(CRS)
    lines = clip(drawn[drawn.geom_type.isin(["LineString", "MultiLineString"])])
    names = lines[next((c for c in ("name", "title", "label") if c in lines), "geometry")]
    return gpd.GeoDataFrame(
        {
            "name": [n if isinstance(n, str) and n.strip() else "Cranford bike route" for n in names],
            "kind": "Township bike map",
            "source": spec["source"],
            "source_url": spec["source_url"],
            "retrieved_at": str(spec["exported_on"]),
            "confidence": "medium",
            "notes": "Drawn on the township's map; exported by hand",
        },
        geometry=list(lines.geometry),
        crs=CRS,
    )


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


def ss4a(
    state: gpd.GeoDataFrame | None, retrieved_at: str, town_layer
) -> tuple[gpd.GeoDataFrame, list[dict]]:
    """County focus corridors, cut from NJDOT route lines at the mileposts Appendix H lists."""
    spec, rows, issues = load("proposals")["ss4a"], [], []
    if state is None:
        return empty("ss4a_corridors"), issues
    borders = town_layer.to_crs(METRIC).set_index("name").geometry
    frame = gpd.GeoSeries([shapely.box(*BOUNDS)], crs=CRS).to_crs(METRIC).iloc[0]
    for c in spec["corridors"]:
        line = between_mileposts(state[state["SRI"] == c["sri"]], c["from_mp"], c["to_mp"])
        if line is None or not line.intersects(frame):
            continue  # off this map
        crossed = borders.distance(line) < 40  # some corridors run along a town border
        listed = [t for t in c["towns"] if t in borders.index]
        # Town areas stop at the map edge, so a corridor that runs past it cannot be fully checked.
        whole = frame.contains(line)
        off = [t for t in listed if not crossed[t]] if whole else []
        if off:
            issues.append(
                {
                    "corridor": c["name"],
                    "issue": "town mismatch",
                    "detail": f"does not reach {', '.join(off)}",
                }
            )
        rows.append(
            {
                "name": f"{c['name']} ({c['route']})",
                "route": c["route"],
                "rank": c["rank"],
                "mileposts": f"{c['from_mp']} to {c['to_mp']}",
                "cost_estimate": c["cost"],
                "towns": ", ".join(c["towns"]),
                "geometry": line,
                "confidence": "high" if whole and not off else "medium",
                "notes": ("" if whole else "Runs past the edge of this map. ")
                + "Limits are the mileposts in Appendix H, measured along NJDOT's route line. "
                "Cost is the county's planning-level estimate in 2025 dollars.",
            }
        )
    layer = clip(gpd.GeoDataFrame(rows, crs=METRIC).to_crs(CRS))
    return stamp(
        layer,
        "ss4a_corridors",
        source=spec["source"],
        source_url=spec["source_url"],
        retrieved_at=retrieved_at,
    ), issues


def mark_focus_corridors(routes: gpd.GeoDataFrame, corridors: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Note on each survey road which county focus corridor covers it, if any."""
    out, zones = routes.copy(), corridors.to_crs(METRIC)
    out["focus_corridor"] = ""
    for i, line in routes.geometry.to_crs(METRIC).items():
        for c in zones.itertuples():
            share = line.intersection(c.geometry.buffer(20)).length / line.length
            if share > 0.1:
                out.loc[i, "focus_corridor"] = f"No. {c.rank} of 20, along {share:.0%} of this road"
    return out


def between_mileposts(route: gpd.GeoDataFrame, start: float, end: float):
    """Part of a route between two mileposts. NJDOT digitises lines from low to high milepost."""
    pieces = []
    for r in route.itertuples():
        low, high = float(r.MP_START), float(r.MP_END)
        a, b = max(start, low), min(end, high)
        line = shapely.line_merge(r.geometry)
        if a >= b or line.geom_type != "LineString":
            continue
        per_mile = line.length / (high - low)
        pieces.append(shapely.ops.substring(line, (a - low) * per_mile, (b - low) * per_mile))
    return shapely.line_merge(shapely.union_all(pieces)) if pieces else None


CRASH_MATCH_M = 500  # FARS and NJDOT place the same crash up to a few hundred metres apart


def fatalities(roads, towns, state_roads, **opts) -> tuple[gpd.GeoDataFrame, pd.DataFrame, list[dict]]:
    """Cyclist deaths, drawn only when a second source has them.

    FARS gives the position. NJDOT's and the State Police's own lists are checked for the same death. For years FARS has
    not published, the State Police list comes first; see `newer_fatalities`.
    """
    police = njsp_cyclist_deaths(**opts)
    recent, recent_listing, recent_issues = newer_fatalities(police, roads, towns, state_roads)
    layer, listing, issues = fars_fatalities(police, towns, **opts)
    drawn = [g.drop(columns="feature_id") for g in (layer, recent) if len(g)]
    if drawn:
        both = gpd.GeoDataFrame(pd.concat(drawn, ignore_index=True), crs=CRS)
        layer = stamp(both, "cyclist_fatalities", source="", source_url="", retrieved_at="")
    return layer, pd.concat([listing, recent_listing], ignore_index=True), issues + recent_issues


def njsp_cyclist_deaths(**opts) -> pd.DataFrame:
    frames = [pd.DataFrame(columns=["date", "county", "town", "road", "source_url", "retrieved_at"])]
    for year in AREA["fars_years"] + AREA["newer_years"]:
        try:
            got = remote.njsp(year, **opts)
        except SourceUnavailable:
            continue
        found = remote.njsp_cyclist_deaths(got)
        if len(found):
            frames.append(found.assign(source_url=got.meta["url"], retrieved_at=got.retrieved_at))
    return pd.concat(frames, ignore_index=True)


def newer_fatalities(police: pd.DataFrame, roads, towns, state_roads):
    """Deaths FARS has not published yet. Each needs a hand-checked entry that says where on the road it was."""
    counties = {"Union", "Essex", "Middlesex"}  # another county has a Union too
    police = police[police["date"].str[:4].astype(int).isin(AREA["newer_years"])]
    police = police[police["county"].isin(counties) & police["town"].isin(towns["name"])]
    placed = {(str(e["date"]), e["town"]): e for e in load("fatality_checks")["recent"]}
    rows, listing, issues = [], [], []
    for p in police.itertuples():
        entry = placed.get((p.date, p.town))
        point = place_crash(entry, roads, state_roads) if entry else None
        listing.append(
            {
                "case_id": "",
                "date": p.date,
                "location": f"{p.town}, {entry['location'] if entry else p.road}",
                "second_source": entry["second_source"] if point else "",
                "source": "New Jersey State Police",
            }
        )
        if point is None:
            detail = (
                "not drawn; add its place and a second source to config/fatality_checks.yaml"
                if p.town in CORE_TOWNS
                else "not drawn; only part of the town is on this map"
            )
            issues.append(
                {
                    "corridor": f"{p.town}, {p.road}",
                    "issue": f"cyclist death on {p.date} only in the State Police list",
                    "detail": detail,
                }
            )
            continue
        rows.append(
            listing[-1]
            | {
                "name": "Cyclist killed",
                "source_url": p.source_url,
                "retrieved_at": p.retrieved_at,
                "confidence": entry["confidence"],
                "notes": entry["notes"],
                "geometry": point,
            }
        )
    listing = pd.DataFrame(listing, columns=["case_id", "date", "location", "second_source", "source"])
    if not rows:
        return empty("cyclist_fatalities"), listing, issues
    layer = gpd.GeoDataFrame(rows, crs=METRIC).to_crs(CRS)
    return (
        stamp(layer, "cyclist_fatalities", source="", source_url="", retrieved_at=""),
        listing,
        issues,
    )


def place_crash(entry: dict, roads, state_roads) -> shapely.Point | None:
    """Metric point from a milepost on a state route line, or from the corner of a route and a street."""
    if "milepost" in entry:
        if state_roads is None:
            return None
        route = state_roads[state_roads["SRI"] == entry["sri"]]
        spot = between_mileposts(route, entry["milepost"] - 0.005, entry["milepost"] + 0.005)
        return None if spot is None else spot.centroid
    town = roads[roads["town"] == entry["town"]].to_crs(METRIC)
    route = town[town["route"] == entry["corner"]["route"]].union_all()
    corner = route.intersection(town[town["name"] == entry["corner"]["street"]].union_all())
    return None if corner.is_empty else corner.centroid


def fars_fatalities(police: pd.DataFrame, towns, **opts):
    """FARS cyclist deaths that NJDOT, the State Police or a hand-checked report also has."""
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
        return empty("cyclist_fatalities"), pd.DataFrame(), []
    crashes = gpd.GeoDataFrame(pd.concat(found, ignore_index=True), crs=CRS)
    crashes["case_id"] = crashes["YEAR"].astype(str) + "-" + crashes["ST_CASE"].astype(str)
    crashes["date"] = [f"{r.YEAR}-{r.MONTH:02d}-{r.DAY:02d}" for r in crashes.itertuples()]
    crashes["location"] = [
        " and ".join(str(x).title() for x in (r.TWAY_ID, r.TWAY_ID2) if isinstance(x, str) and x.strip())
        for r in crashes.itertuples()
    ]
    state, by_hand = njdot_cyclist_deaths(**opts), load("fatality_checks")["confirmed"] or {}
    crashes["second_source"], crashes["notes"], used = "", "", set()
    for i, point in crashes.geometry.to_crs(METRIC).items():
        case, year = crashes.loc[i, "case_id"], crashes.loc[i, "YEAR"]
        near = state[(state["Year"] == year) & (state.distance(point) < CRASH_MATCH_M)]
        if len(near):
            gap = round(near.distance(point).min())
            used |= set(near.index)
            crashes.loc[i, "second_source"] = "NJDOT crash records"
            crashes.loc[i, "notes"] = (
                f"FARS location. NJDOT also records a cyclist killed that year, {gap} m away."
            )
        elif case in by_hand:
            crashes.loc[i, "second_source"] = by_hand[case]
            crashes.loc[i, "notes"] = "FARS location. Second source checked by hand."
    for i, town in zip(crashes.index, with_town(crashes, towns), strict=True):
        if ((police["date"] == crashes.loc[i, "date"]) & (police["town"] == town)).any():
            others = crashes.loc[i, "second_source"]
            crashes.loc[i, "second_source"] = f"{others}, State Police" if others else "State Police"
            note = crashes.loc[i, "notes"] or "FARS location."
            crashes.loc[i, "notes"] = f"{note} The State Police list has the same date and town."
    keep = ["case_id", "date", "location", "second_source"]
    listing = pd.DataFrame(crashes[keep]).assign(source="NHTSA FARS")
    other = state[~state.index.isin(used)].to_crs(CRS)
    other = pd.DataFrame(
        {
            "case_id": "",
            "date": other["Year"].astype(str),
            "location": other["Municipali"].str.title() + ", route " + other["Standard_R"].str.strip("0_ "),
            "second_source": "",
            "source": "NJDOT crash records",
        }
    )
    issues = [
        {
            "corridor": r.location,
            "issue": f"cyclist death in {r.date} only in {r.source}",
            "detail": "not drawn",
        }
        for r in pd.concat([listing[listing["second_source"] == ""], other]).itertuples()
    ]
    listing = pd.concat([listing, other], ignore_index=True)
    shown = crashes[crashes["second_source"] != ""].assign(name="Cyclist killed")
    if shown.empty:
        return empty("cyclist_fatalities"), listing, issues
    layer = stamp(
        shown[["name", *keep, "notes", "source_url", "retrieved_at", "geometry"]],
        "cyclist_fatalities",
        source="NHTSA FARS",
        source_url="",
        retrieved_at="",
        confidence="high",
    )
    return layer, listing, issues


def njdot_cyclist_deaths(**opts) -> gpd.GeoDataFrame:
    """Cyclist deaths in NJDOT's crash data: place and year only, nothing about the person."""
    url, where = load("sources")["njdot_crashes"]["url"], remote.NJDOT_CYCLIST_DEATHS
    try:
        got = remote.arcgis("njdot_crashes", "cyclist_deaths", url, where, **opts)
        deaths = gpd.read_file(got.path)
    except SourceUnavailable:
        deaths = gpd.GeoDataFrame()
    if deaths.empty:
        columns = ["Year", "Municipali", "Standard_R"]
        return gpd.GeoDataFrame({c: [] for c in columns}, geometry=[], crs=METRIC)
    return deaths[["Year", "Municipali", "Standard_R", "geometry"]].to_crs(METRIC)


def road_condition(**opts) -> gpd.GeoDataFrame:
    """Placeholder. No public pavement data was found for Bloomingdale Ave; see docs/data_sources.md."""
    return empty("road_condition")
