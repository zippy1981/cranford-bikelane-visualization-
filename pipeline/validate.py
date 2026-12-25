"""Automatic checks on the built layers. Each returns a list of problems; the tests assert they are empty."""

import re

import pandas as pd
import shapely

from pipeline.config import AREA, BOUNDS, DOCS, HOME, METRIC, PROCESSED, SURVEY_PUBLIC, load
from pipeline.layers.places import similar
from pipeline.provenance import CONFIDENCE, LAYER_INFO, REQUIRED, read

ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T")
MIXED = {"wadsworth_path"}  # a path and its bollard points
PII = {
    "email": re.compile(r"[\w.+-]+@[\w-]+\.\w{2,}"),
    "phone": re.compile(r"(?<!\d)(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}(?!\d)"),
    "strava": re.compile(r"strava\.(com|app)", re.I),
}


def geometry() -> list[str]:
    west, south, east, north = BOUNDS
    frame = shapely.box(west, south, east, north).buffer(1e-6)
    out = []
    for name in LAYER_INFO:
        gdf = read(name)
        if gdf.empty:
            continue
        kinds = set(gdf.geom_type.str.removeprefix("Multi"))
        if len(kinds) > 1 and name not in MIXED or name.startswith("poi_") and kinds != {"Point"}:
            out.append(f"{name}: unexpected geometry types {sorted(kinds)}")
        for label, bad in (
            ("empty", gdf.geometry.is_empty | gdf.geometry.isna()),
            ("invalid", ~gdf.geometry.is_valid),
            ("outside the map", ~gdf.within(frame)),
        ):
            if bad.any():
                out.append(
                    f"{name}: {int(bad.sum())} {label} geometries, e.g. {gdf.loc[bad, 'name'].iloc[0]!r}"
                )
    return out


def provenance() -> list[str]:
    out = []
    for name, info in LAYER_INFO.items():
        gdf = read(name)
        if gdf.empty:
            if not info.get("placeholder"):
                out.append(f"{name}: layer is empty")
            continue
        for col in REQUIRED:
            if col not in gdf:
                out.append(f"{name}: no {col} column")
            elif col not in ("name", "notes") and (gdf[col].isna() | (gdf[col] == "")).any():
                out.append(f"{name}: blank {col}")
        if not gdf["confidence"].isin(CONFIDENCE).all():
            out.append(f"{name}: unknown confidence value")
        if not gdf["retrieved_at"].astype(str).str.match(ISO).all():
            out.append(f"{name}: bad retrieved_at")
        if not gdf["feature_id"].is_unique:
            out.append(f"{name}: duplicate feature ids")
    return out


def duplicate_pois(radius: float = 60) -> list[str]:
    out = []
    for name in (n for n in LAYER_INFO if n.startswith("poi_")):
        gdf = read(name).to_crs(METRIC)
        tree = shapely.STRtree(gdf.geometry.values)
        for i, point in enumerate(gdf.geometry):
            for j in tree.query(point.buffer(radius)):
                if j > i and similar(gdf["name"].iloc[i], gdf["name"].iloc[j]) >= 90:
                    out.append(
                        f"{name}: {gdf['name'].iloc[i]!r} and {gdf['name'].iloc[j]!r} look like one place"
                    )
    return out


def survey_roads() -> list[str]:
    spec, routes = load("survey_roads"), read("survey_routes").set_index("road_key")
    out = []
    for key, road in spec["roads"].items():
        if road["osm_names"]:
            if key not in routes.index or routes.loc[key].geometry.length == 0:
                out.append(f"{road['label']}: no street segment in {HOME}")
            elif routes.loc[key, "requests"] != road["requests"]:
                out.append(
                    f"{road['label']}: map shows {routes.loc[key, 'requests']}, expected {road['requests']}"
                )
        elif "resolves_to_layer" in road and read(road["resolves_to_layer"]).empty:
            out.append(f"{road['label']}: layer {road['resolves_to_layer']} is empty")
    return out


def survey_file() -> list[str]:
    """Checks on the public survey file. Skipped (empty list) until the survey CSV has been supplied."""
    if not SURVEY_PUBLIC.exists():
        return []
    spec, table, out = load("survey_roads"), pd.read_csv(SURVEY_PUBLIC), []
    allowed = {*spec["roads"], "wants_protected", "prefers_non_major"}
    if set(table.columns) - allowed:
        out.append(f"survey_public.csv has unexpected columns: {sorted(set(table.columns) - allowed)}")
    if not table.isin([0, 1]).all().all():
        out.append("survey_public.csv holds values other than 0 and 1")
    if len(table) != spec["respondents"]:
        out.append(f"{len(table)} survey rows, expected {spec['respondents']}")
    expected = {k: r["requests"] for k, r in spec["roads"].items()}
    expected |= {k: spec[k] for k in ("wants_protected", "prefers_non_major")}
    for key, count in expected.items():
        if key not in table:
            out.append(f"survey_public.csv lacks {key}")
        elif int(table[key].sum()) != count:
            out.append(f"{key}: {int(table[key].sum())} in the file, expected {count}")
    return out


def transit() -> list[str]:
    routes = read("bus_routes")
    out = [f"bus route {r} is missing" for r in AREA["required_bus_routes"] if r not in set(routes["route"])]
    # A line that cuts across blocks shows up as length away from any street.
    stray = routes[routes["on_street_share"] < 0.9]
    return out + [
        f"bus route {r.route}: only {r.on_street_share:.0%} lies on streets" for r in stray.itertuples()
    ]


def privacy() -> list[str]:
    """No contact details anywhere in the processed data that ships with the app."""
    out = []
    files = [p for kind in ("geojson", "csv", "json") for p in PROCESSED.rglob(f"*.{kind}")]
    for path in [*files, *DOCS.glob("old_map_diff.md")]:
        text = path.read_text()
        out += [
            f"{path.name}: contains something like a {kind}: {m.group()[:4]}..."
            for kind, rx in PII.items()
            if (m := rx.search(text))
        ]
    return out


CHECKS = [geometry, provenance, duplicate_pois, survey_roads, survey_file, transit, privacy]


def run_all() -> list[str]:
    return [problem for check in CHECKS for problem in check()]
