"""Processed layers as the web app needs them."""

import gzip
import json
from functools import lru_cache

import geopandas as gpd
import shapely

from pipeline.config import CRS, PROCESSED, WEB
from pipeline.provenance import read


@lru_cache
def index() -> dict:
    path = PROCESSED / "layers.json"
    if not path.exists():
        raise SystemExit("No processed data found. Run `uv run data` first.")
    return json.loads(path.read_text())


def layer_info(layer: str) -> dict:
    return next(x for x in index()["layers"] if x["id"] == layer)


def web_path(layer: str) -> str:
    """The build time in the address lets browsers cache a layer until the data changes."""
    return f"/layers/{layer}.geojson?v={index()['built_at']}"


@lru_cache(maxsize=64)
def gzipped(layer: str) -> bytes | None:
    known = {x["id"] for x in index()["layers"]} | {"bus_badges"}
    path = WEB / f"{layer}.geojson"
    return gzip.compress(path.read_bytes(), 6) if layer in known and path.exists() else None


@lru_cache
def _streets() -> gpd.GeoDataFrame:
    return read("streets")


@lru_cache
def street_options() -> list[dict]:
    streets = _streets()
    streets = streets[streets["core"] & (streets["name"] != "")]
    towns = streets.groupby("name")["town"].unique()
    return [
        {"value": name, "label": f"{name} ({', '.join(sorted(t)[:3])}{', ...' if len(t) > 3 else ''})"}
        for name, t in sorted(towns.items())
    ]


def same_road(names: list[str]) -> list[str]:
    """Add the halves of a road that carry a compass word: Michigan Avenue brings North Michigan Avenue along."""
    known = {o["value"] for o in street_options()}
    halves = {f"{side} {n}" for n in names for side in ("North", "South", "East", "West")}
    halves |= {f"{n} {side}" for n in names for side in ("North", "South", "East", "West")}
    return sorted({*names, *(halves & known)})


def road_bounds(names: list[str]) -> list | None:
    streets = _streets()
    return _bounds(streets[streets["name"].isin(names) & streets["core"]])


def proposal_bounds(proposal: dict) -> list | None:
    layer = read(proposal["layer"])
    if "match" in proposal:
        layer = layer[layer["name"].str.contains(proposal["match"], regex=False)]
    return _bounds(layer)


def _bounds(gdf: gpd.GeoDataFrame) -> list | None:
    if gdf.empty:
        return None
    west, south, east, north = shapely.total_bounds(gdf.to_crs(CRS).geometry.values)
    pad = 0.002
    return [[south - pad, west - pad], [north + pad, east + pad]]
