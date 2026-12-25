"""Streets, town borders, parks and rail lines."""

import re

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely
from rapidfuzz import fuzz

from pipeline.cache import SourceUnavailable
from pipeline.config import AREA, CRS, METRIC, load
from pipeline.provenance import clip, share_near, stamp
from pipeline.sources import gtfs, overture, remote

DRIVABLE = [
    "motorway",
    "trunk",
    "primary",
    "secondary",
    "tertiary",
    "residential",
    "living_street",
    "unclassified",
]

ABBREVIATIONS = {
    "STREET": "ST",
    "AVENUE": "AVE",
    "ROAD": "RD",
    "DRIVE": "DR",
    "PLACE": "PL",
    "COURT": "CT",
    "LANE": "LN",
    "BOULEVARD": "BLVD",
    "TERRACE": "TER",
    "PARKWAY": "PKWY",
    "CIRCLE": "CIR",
    "HIGHWAY": "HWY",
    "SQUARE": "SQ",
    "NORTH": "N",
    "SOUTH": "S",
    "EAST": "E",
    "WEST": "W",
    "TURNPIKE": "TPKE",
    "PLAZA": "PLZ",
    "TRAIL": "TRL",
    "SAINT": "ST",
}


def normalise(name: str | None) -> str:
    """Name form shared by OSM and TIGER, so 'North Union Avenue' equals 'Union Ave N'."""
    words = (name or "").upper().replace(".", "").replace("'", "").split()
    return " ".join(sorted(ABBREVIATIONS.get(w, w) for w in words))


def routes_of(value) -> list[tuple[str, str]]:
    if value is None:
        return []
    return sorted({(r["network"] or "", str(r["ref"])) for r in value if r["ref"]})


def owner_from_routes(routes: list[tuple[str, str]]) -> tuple[str | None, str | None]:
    """(owner, route label) implied by OSM route networks. A county route is a county road."""
    counties = [ref for net, ref in routes if net in ("US:NJ:Union", "US:NJ:CR")]
    states = [ref for net, ref in routes if net == "US:NJ"]
    us = [ref for net, ref in routes if net == "US:US"]
    if us or states:
        return "state", " / ".join([f"US {r}" for r in us] + [f"NJ {r}" for r in states])
    if counties:
        return "county", " / ".join(f"CR {r}" for r in counties)
    return None, None


def towns(**opts) -> gpd.GeoDataFrame:
    areas, got = overture.read("division_area", **opts)
    areas = areas[(areas["subtype"] == "locality") & areas["is_land"]]
    out = clip(areas[["name", "sources", "geometry"]])
    out["core"] = out["name"].isin(AREA["core_towns"])
    out["source_url"] = [overture.osm_url(overture.osm_id(s)) for s in out["sources"]]
    return stamp(
        out.drop(columns="sources"),
        "towns",
        source="OpenStreetMap via Overture divisions",
        source_url=got.meta["url"],
        retrieved_at=got.retrieved_at,
    )


def with_town(gdf: gpd.GeoDataFrame, town_layer: gpd.GeoDataFrame) -> pd.Series:
    """Town holding each feature's midpoint."""
    points = gpd.GeoDataFrame(geometry=gdf.geometry.representative_point(), index=gdf.index, crs=gdf.crs)
    joined = points.sjoin(town_layer[["name", "geometry"]], how="left", predicate="within")
    return joined[~joined.index.duplicated()]["name"].fillna("")


def split_by_town(gdf: gpd.GeoDataFrame, town_layer: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Cut lines at town borders so each piece belongs to exactly one town."""
    pieces = gpd.overlay(
        gdf,
        town_layer[["name", "geometry"]].rename(columns={"name": "town"}),
        how="intersection",
        keep_geom_type=True,
    )
    return pieces[pieces.to_crs(METRIC).length > 1].reset_index(drop=True)


def segments(**opts):
    """Raw road and rail segments with OSM ids and route refs."""
    seg, got = overture.read("segment", **opts)
    seg["osm"] = [overture.osm_id(s) for s in seg["sources"]]
    seg["osm_all"] = [overture.osm_ids(s) for s in seg["sources"]]
    seg["routes"] = [routes_of(r) for r in seg["routes"]]
    seg["flags_all"] = [
        sorted({v for f in (fl if fl is not None else []) for v in f["values"]}) for fl in seg["rail_flags"]
    ]
    return seg, got


def streets(
    seg: gpd.GeoDataFrame, got, town_layer: gpd.GeoDataFrame, tiger: tuple[set, set] | None
) -> gpd.GeoDataFrame:
    """Every public street, merged to one feature per name, town, class and route."""
    road = seg[
        (seg["subtype"] == "road")
        & (seg["class"].isin(DRIVABLE) | (seg["class"].isin(["service", "unknown"]) & seg["name"].notna()))
    ]
    road = split_by_town(clip(road[["name", "class", "routes", "osm", "geometry"]]), town_layer)
    owners = [owner_from_routes(r) for r in road["routes"]]
    road["owner"] = [o for o, _ in owners]
    road["route"] = [r for _, r in owners]
    road = road.drop(columns="routes")
    keys = ["name", "class", "town", "owner", "route"]
    road[keys] = road[keys].astype(object).where(road[keys].notna(), "")
    merged = road.dissolve(
        by=keys, as_index=False, aggfunc={"osm": lambda s: ";".join(sorted(set(s.dropna()))[:12])}
    )
    merged["geometry"] = [
        shapely.line_merge(g) if g.geom_type == "MultiLineString" else g for g in merged.geometry
    ]
    merged["core"] = merged["town"].isin(AREA["core_towns"])
    if tiger is not None:
        names, towns = tiger
        merged["in_tiger"] = [
            None if not n or t not in towns else normalise(n) in names
            for n, t in zip(merged["name"], merged["town"], strict=True)
        ]
        merged["confidence"] = ["high" if found else "medium" for found in merged["in_tiger"]]
        merged["notes"] = [
            "Name not found in Census TIGER roads" if found is False else None for found in merged["in_tiger"]
        ]
    return stamp(
        merged,
        "streets",
        source="OpenStreetMap via Overture segments",
        source_url=got.meta["url"],
        retrieved_at=got.retrieved_at,
    )


def tiger_road_names(**opts) -> tuple[set[str], set[str]] | None:
    """Street names in Census TIGER, and the towns they cover: the roads file is for one county only."""
    try:
        roads = remote.tiger_frame(remote.tiger("roads", **opts))
        towns = remote.tiger_frame(remote.tiger("cousub", **opts))
    except SourceUnavailable:
        return None
    in_county = set(towns.loc[towns["COUNTYFP"] == remote.UNION_COUNTY, "NAME"])
    return {normalise(n) for n in roads["FULLNAME"].dropna()}, in_county


def parks(**opts) -> gpd.GeoDataFrame:
    land, got = overture.read("land_use", **opts)
    rules = load("pois")["county_parks"]
    keep = land["class"].isin(["park", "nature_reserve"]) | (
        land["class"].isin(["recreation_ground"]) & land["name"].notna()
    )
    land = land[keep & land.geometry.geom_type.isin(["Polygon", "MultiPolygon"])]
    tags = [dict(t) if t is not None else {} for t in land["source_tags"]]
    by_tag = pd.Series(
        [
            "ounty of Union" in t.get("operator", "")
            or "Union County" in t.get("operator", "")
            or t.get("ownership") == "county"
            for t in tags
        ],
        index=land.index,
    )
    names = land["name"].fillna("")
    listed = names.str.replace(r"\s*\(.*\)$", "", regex=True).isin(rules["confirmed"])
    maybe = names.isin(rules["unconfirmed"])
    out = land[["name", "class", "sources", "geometry"]].copy()
    out["county_park"] = by_tag | listed
    out["confidence"] = "medium"
    out["notes"] = ""
    out.loc[listed, "notes"] = f"Listed as a county park: {rules['source']}"
    out.loc[by_tag, "notes"] = "Tagged as county-run in OpenStreetMap"
    out.loc[maybe, "notes"] = "Possibly county-run; not confirmed"
    out["source_url"] = [overture.osm_url(overture.osm_id(s)) for s in out["sources"]]
    out["geometry"] = shapely.make_valid(out.geometry.values)
    return stamp(
        clip(out.drop(columns="sources")),
        "parks",
        source="OpenStreetMap via Overture land use",
        source_url=got.meta["url"],
        retrieved_at=got.retrieved_at,
    )


def town_parks(parcels: gpd.GeoDataFrame, got) -> gpd.GeoDataFrame:
    """Town parks listed in pois.yaml that OSM has no outline for, drawn from the state's parcels."""
    rows = []
    for spec in load("pois")["town_parks_from_state"]:
        own = parcels[
            (parcels["FEE_SIMPLE_NAME"] == spec["state_name"])
            & (parcels["MUNICIPALITY"] == spec["municipality"])
        ]
        if len(own):
            rows.append({"name": spec["name"], "class": "park", "geometry": own.union_all()})
    if not rows:
        return parcels[:0][["geometry"]].to_crs(CRS)
    return stamp(
        gpd.GeoDataFrame(rows, crs=METRIC).to_crs(CRS),
        "parks",
        source="NJDEP State, Local and Nonprofit Open Space",
        source_url=got.meta["url"],
        retrieved_at=got.retrieved_at,
        notes="Municipal parkland parcels. OpenStreetMap marks the park with a point only",
    ).assign(county_park=False)


def check_parks_against_openspace(
    park_layer: gpd.GeoDataFrame, **opts
) -> tuple[gpd.GeoDataFrame, pd.DataFrame | None, list[dict]]:
    """Use NJDEP's parkland parcels to confirm parks, decide which are county-run, and add county parks OSM lacks."""
    try:
        got = remote.arcgis("njdep_openspace", "openspace", load("sources")["njdep_openspace"]["url"], **opts)
    except SourceUnavailable:
        return park_layer, None, []
    parcels = gpd.read_file(got.path).to_crs(METRIC)
    parcels["geometry"] = shapely.make_valid(parcels.geometry.values)
    county = parcels[(parcels["MANAGETYPE"] == "County") & parcels["FEE_SIMPLE_NAME"].notna()]
    county = county[~county["FEE_SIMPLE_NAME"].str.contains("Cemetery|Golf|Open Space")]
    county = county.dissolve("FEE_SIMPLE_NAME")
    cover, county_cover = parcels.union_all(), county.union_all()

    out, metric = park_layer.copy(), park_layer.to_crs(METRIC).geometry
    share = metric.intersection(cover).area / metric.area
    county_share = metric.intersection(county_cover).area / metric.area
    out.loc[share > 0.6, "confidence"] = "high"
    by_state = county_share > 0.5
    # The state's parcel records outrank a name on a list.
    conflict = out["county_park"] & (share > 0.6) & ~by_state
    issues = [
        {
            "corridor": name,
            "issue": "listed as a county park",
            "detail": "but NJDEP records another manager, so it is drawn as a local park",
        }
        for name in out.loc[conflict, "name"]
    ]
    out.loc[conflict, "county_park"] = False
    out.loc[conflict, "notes"] = "Listed as a county park, but NJDEP records another manager"
    out.loc[by_state & ~out["county_park"], "notes"] = "County-run according to NJDEP"
    out["county_park"] |= by_state
    for i in out.index[by_state & (out["name"] == "")]:
        out.loc[i, "name"] = county.geometry.intersection(metric[i]).area.idxmax()
        out.loc[i, "notes"] = "County-run according to NJDEP, which also supplies the name"

    # What is left of each county park after OSM's polygons, without parcel-edge slivers.
    left = county.geometry.difference(metric.union_all().buffer(5)).buffer(-12).buffer(12)
    left = left[left.area > 10_000]
    extra = gpd.GeoDataFrame({"name": left.index}, geometry=left.values, crs=METRIC).to_crs(CRS)
    extra = stamp(
        clip(extra),
        "parks",
        source="NJDEP State, Local and Nonprofit Open Space",
        source_url=got.meta["url"],
        retrieved_at=got.retrieved_at,
        notes="County parkland parcels that OpenStreetMap does not map as a park",
    )
    extra["county_park"] = True
    town = town_parks(parcels, got)
    joined = pd.concat([out, extra, town], ignore_index=True)
    joined["feature_id"] = [f"parks-{i:05d}" for i in range(len(joined))]
    table = pd.DataFrame(
        {"name": out["name"], "share_in_njdep": share.round(2), "share_county_run": county_share.round(2)}
    )
    return joined, table, issues


def check_towns_against_tiger(
    town_layer: gpd.GeoDataFrame, **opts
) -> tuple[gpd.GeoDataFrame, pd.DataFrame | None]:
    """Compare OSM town areas with Census county subdivisions."""
    try:
        census = remote.tiger_frame(remote.tiger("cousub", **opts))
    except SourceUnavailable:
        return town_layer, None
    census = clip(census[["NAMELSAD", "NAME", "geometry"]]).to_crs(METRIC)
    out, rows = town_layer.copy(), []
    for i, town in town_layer.to_crs(METRIC).iterrows():
        same = census[census["NAME"] == town["name"]]
        overlap = 0.0
        if len(same):
            other = same.union_all()
            overlap = town.geometry.intersection(other).area / town.geometry.union(other).area
        rows.append({"name": town["name"], "overlap": round(overlap, 3)})
        if overlap > 0.95:
            out.loc[i, "confidence"] = "high"
        else:
            out.loc[i, "notes"] = f"Overlap with the Census boundary is only {overlap:.0%}"
    return out, pd.DataFrame(rows)


def rail(seg: gpd.GeoDataFrame, got, **opts) -> gpd.GeoDataFrame:
    """Rail split into passenger, freight or other active, disused and abandoned."""
    tracks = clip(seg[seg["subtype"] == "rail"][["name", "class", "osm", "flags_all", "geometry"]])
    # A line can be tagged both for one way; the more final status wins.
    tracks["status"] = [
        "abandoned" if "is_abandoned" in f else "disused" if "is_disused" in f else "active"
        for f in tracks["flags_all"]
    ]
    tracks = tracks.drop(columns="flags_all")
    tracks["source_url"] = [overture.osm_url(o) for o in tracks["osm"]]
    tracks["service"] = ["freight or yard" if s == "active" else "none" for s in tracks["status"]]
    try:
        feed = gtfs.Feed(gtfs.fetch("rail", **opts))
    except SourceUnavailable:
        feed = None
    if feed:
        lines = shapely.STRtree(shapely.get_parts(clip(feed.shapes()).to_crs(METRIC).geometry.values))
        on_line = np.array([share_near(g, lines, 40) > 0.8 for g in tracks.to_crs(METRIC).geometry])
        passenger = on_line & (tracks["status"] == "active")
        tracks.loc[passenger, "service"] = "passenger"
        tracks["confidence"] = ["high" if p else "medium" for p in passenger]
        tracks.loc[passenger, "notes"] = "Track lies on an NJ Transit GTFS rail shape"
    return stamp(
        tracks,
        "rail",
        source="OpenStreetMap via Overture segments",
        source_url=got.meta["url"],
        retrieved_at=got.retrieved_at,
    )


def similar(a: str, b: str) -> float:
    a, b = (re.sub(r"[^\w\s]", "", s.lower()) for s in (a, b))
    return fuzz.token_set_ratio(a, b)
