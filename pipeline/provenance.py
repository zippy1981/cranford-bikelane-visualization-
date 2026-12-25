"""Layer schema and storage. Every feature carries its source, retrieval date, confidence and notes."""

import json

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely

from pipeline.config import BOUNDS, CRS, LAYERS, METRIC, WEB

REQUIRED = ["feature_id", "layer", "name", "source", "source_url", "retrieved_at", "confidence", "notes"]
CONFIDENCE = ["low", "medium", "high"]

# Layer registry: title and drawing order. Layers with `placeholder` may be empty; the reason is shown in the app.
LAYER_INFO = {
    "parks": {"title": "Parks", "group": "base"},
    "towns": {"title": "Town borders", "group": "base"},
    "streets": {"title": "Streets", "group": "base"},
    "rail": {"title": "Rail lines", "group": "base"},
    "survey_routes": {"title": "Roads requested in the survey", "group": "bike"},
    "bike_facilities": {"title": "Existing bike paths and lanes", "group": "bike"},
    "walnut_extension": {"title": "Proposed Walnut Ave extension", "group": "bike"},
    "rail_trails_proposed": {"title": "Proposed rail trails (approximate)", "group": "bike"},
    "edge_arrows": {"title": "Continues past the map edge", "group": "bike"},
    "wadsworth_path": {"title": "Wadsworth Terrace path and bollards", "group": "bike"},
    "ss4a_corridors": {"title": "County Safe Streets corridors", "group": "bike"},
    "cyclist_fatalities": {"title": "Cyclist fatalities", "group": "safety", "placeholder": True},
    "road_condition": {"title": "Road surface condition", "group": "safety", "placeholder": True},
    "bus_routes": {"title": "Bus routes", "group": "transit"},
    "train_stations": {"title": "Train stations", "group": "transit"},
    "poi_schools": {"title": "Schools", "group": "places"},
    "poi_worship": {"title": "Churches and temples", "group": "places"},
    "poi_municipal": {"title": "Municipal buildings", "group": "places"},
    "poi_pools": {"title": "Pools", "group": "places"},
    "poi_gas": {"title": "Gas stations", "group": "places"},
    "poi_food": {"title": "Food and coffee", "group": "places"},
    "poi_shopping": {"title": "Shopping centers", "group": "places"},
    "poi_bike_shops": {"title": "Bike shops", "group": "places"},
    "poi_dairy_queen": {"title": "Dairy Queen", "group": "places"},
    "poi_named": {"title": "Son Rise, Town Hardware, Card$mart", "group": "places"},
    "poi_local": {"title": "Other local places", "group": "places"},
}

# Metres of simplification for the web copy. The stored layer keeps full detail.
WEB_TOLERANCE = {"streets": 1.5, "towns": 4, "parks": 2, "bus_routes": 4}


def empty(layer: str) -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame({c: pd.Series(dtype="object") for c in REQUIRED}, geometry=[], crs=CRS)


def stamp(
    gdf: gpd.GeoDataFrame,
    layer: str,
    *,
    source: str,
    source_url: str,
    retrieved_at: str,
    confidence="medium",
    notes="",
) -> gpd.GeoDataFrame:
    """Fill provenance columns, keeping any value a row already has."""
    gdf = gdf.copy()
    defaults = {
        "source": source,
        "source_url": source_url,
        "retrieved_at": retrieved_at,
        "confidence": confidence,
        "notes": notes,
        "name": "",
    }
    for col, value in defaults.items():
        gdf[col] = gdf[col].where(gdf[col].notna(), value) if col in gdf else value
    gdf["layer"] = layer
    gdf = gdf.reset_index(drop=True)
    gdf["feature_id"] = [f"{layer}-{i:05d}" for i in range(len(gdf))]
    rest = [c for c in gdf.columns if c not in REQUIRED and c != "geometry"]
    return gdf[REQUIRED + rest + ["geometry"]]


def clip(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Clip to the map bounds, dropping slivers of the wrong geometry type."""
    box = shapely.box(*BOUNDS)
    out = gdf[gdf.intersects(box)].copy()
    out["geometry"] = [_same_dim(g.intersection(box), shapely.get_dimensions(g)) for g in out.geometry]
    return out[~out.geometry.is_empty]


def _same_dim(geom, dim: int):
    if geom.geom_type != "GeometryCollection":
        return geom if shapely.get_dimensions(geom) == dim else shapely.Point()
    return shapely.union_all([g for g in geom.geoms if shapely.get_dimensions(g) == dim])


def write(layer: str, gdf: gpd.GeoDataFrame) -> None:
    LAYERS.mkdir(parents=True, exist_ok=True)
    WEB.mkdir(parents=True, exist_ok=True)
    gdf.to_parquet(LAYERS / f"{layer}.parquet")
    web = gdf
    if len(gdf) and layer in WEB_TOLERANCE:
        web = gdf.copy()
        web["geometry"] = gdf.to_crs(METRIC).simplify(WEB_TOLERANCE[layer]).to_crs(CRS)
    (WEB / f"{layer}.geojson").write_text(to_geojson(web))


def to_geojson(gdf: gpd.GeoDataFrame, digits: int = 6) -> str:
    """GeoJSON with rounded coordinates and real nulls, so files diff cleanly."""
    if gdf.empty:
        return '{"type":"FeatureCollection","features":[]}\n'
    gdf = gdf.copy()
    gdf["geometry"] = shapely.set_precision(gdf.geometry.values, 10**-digits, mode="pointwise")
    data = json.loads(gdf.to_json(drop_id=True))
    data.pop("crs", None)
    for feature in data["features"]:
        feature["properties"] = {k: v for k, v in feature["properties"].items() if v not in (None, "")}
        feature["geometry"]["coordinates"] = _round(feature["geometry"]["coordinates"], digits)
    return json.dumps(data, separators=(",", ":")) + "\n"


def _round(coords, digits):
    if isinstance(coords, float | int):
        return round(coords, digits)
    return [_round(c, digits) for c in coords]


def read(layer: str) -> gpd.GeoDataFrame:
    return gpd.read_parquet(LAYERS / f"{layer}.parquet")


def share_near(line, tree: shapely.STRtree, metres: float, step: float = 20) -> float:
    """Share of a line (metric CRS) lying within `metres` of the geometries in `tree`, sampled every `step` metres."""
    parts = [p for p in shapely.get_parts(line) if p.length > 0]
    points = [
        p
        for part in parts
        for p in shapely.line_interpolate_point(part, np.arange(step / 2, part.length, step))
    ]
    points = points or [part.interpolate(0.5, normalized=True) for part in parts]
    near = tree.query(points, predicate="dwithin", distance=metres)[0]
    return len(set(near.tolist())) / len(points)
