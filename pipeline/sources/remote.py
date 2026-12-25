"""Fetchers for the remaining authoritative sources: Overpass, TIGER, geocoders, ArcGIS services and FARS.

Each returns cached bytes or raises SourceUnavailable; the build carries on without a blocked source and
records the gap, it never fills one in.
"""

import io
import json
import zipfile

import geopandas as gpd
import pandas as pd
import requests
import shapely

from pipeline.cache import USER_AGENT, Cached, SourceUnavailable, cached, http_get
from pipeline.config import AREA, BOUNDS, CRS

WEST, SOUTH, EAST, NORTH = BOUNDS
OVERPASS = ["https://overpass-api.de/api/interpreter", "https://overpass.private.coffee/api/interpreter"]

# Tags that Overture does not carry: on-street lanes and railway status.
OVERPASS_QUERIES = {
    "bike": """
      way["highway"="cycleway"]({b}); way["highway"]["cycleway"]({b}); way["highway"]["cycleway:left"]({b});
      way["highway"]["cycleway:right"]({b}); way["highway"]["cycleway:both"]({b});
      way["highway"~"path|footway"]["bicycle"="designated"]({b});""",
    "rail": 'way["railway"]({b});',
    "surface": 'way["highway"]["smoothness"]({b}); way["highway"]["surface:condition"]({b});',
    "amenities": """
      nwr["amenity"~"^(school|place_of_worship|townhall|fuel|cafe|restaurant|fast_food|library|police|fire_station)$"]({b});
      nwr["leisure"="swimming_pool"]["name"]({b}); nwr["leisure"="water_park"]({b});
      nwr["shop"~"^(bicycle|mall)$"]({b});""",
    "barriers": 'node["barrier"~"bollard|cycle_barrier"]({b});',
}


def overpass(name: str, **opts) -> Cached:
    box = f"{SOUTH},{WEST},{NORTH},{EAST}"
    query = f"[out:json][timeout:180];({OVERPASS_QUERIES[name].format(b=box)});out tags geom;"

    def produce() -> bytes:
        errors = []
        for url in OVERPASS:
            try:
                r = requests.post(url, data={"data": query}, timeout=240, headers={"User-Agent": USER_AGENT})
                r.raise_for_status()
                if "elements" in r.json():
                    return r.content
            except (requests.RequestException, ValueError) as exc:
                errors.append(exc)
        raise errors[0] if errors else SourceUnavailable("no Overpass server answered")

    return cached("overpass", name, "json", OVERPASS[0], " ".join(query.split()), produce, **opts)


def overpass_frame(got: Cached) -> gpd.GeoDataFrame:
    rows, geoms = [], []
    for el in json.loads(got.path.read_text())["elements"]:
        if el["type"] == "node":
            geom = shapely.Point(el["lon"], el["lat"])
        elif el["type"] == "way" and len(el.get("geometry", [])) > 1:
            geom = shapely.LineString([(p["lon"], p["lat"]) for p in el["geometry"]])
        elif "bounds" in el:
            b = el["bounds"]
            geom = shapely.Point((b["minlon"] + b["maxlon"]) / 2, (b["minlat"] + b["maxlat"]) / 2)
        else:
            continue
        rows.append({"osm": f"{el['type'][0]}{el['id']}", "tags": el.get("tags", {})})
        geoms.append(geom)
    return gpd.GeoDataFrame(rows, geometry=geoms, crs=CRS)


def tiger(kind: str, **opts) -> Cached:
    year = AREA["tiger_year"]
    file = {"roads": f"ROADS/tl_{year}_34039_roads.zip", "cousub": f"COUSUB/tl_{year}_34_cousub.zip"}[kind]
    url = f"https://www2.census.gov/geo/tiger/TIGER{year}/{file}"
    return cached("tiger", kind, "zip", url, f"TIGER/Line {year}", lambda: http_get(url), **opts)


def tiger_frame(got: Cached) -> gpd.GeoDataFrame:
    return gpd.read_file(f"zip://{got.path}").to_crs(CRS)


def census_geocode(address: str, slug: str, **opts) -> Cached:
    url = "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress"
    params = {"address": address, "benchmark": "Public_AR_Current", "format": "json"}
    return cached("census_geocoder", slug, "json", url, address, lambda: http_get(url, params, 60), **opts)


def census_point(got: Cached) -> shapely.Point | None:
    matches = json.loads(got.path.read_text())["result"]["addressMatches"]
    return shapely.Point(matches[0]["coordinates"]["x"], matches[0]["coordinates"]["y"]) if matches else None


def arcgis(source: str, name: str, layer_url: str, where: str = "1=1", **opts) -> Cached:
    """Page through an ArcGIS REST layer inside the map bounds and return one GeoJSON file."""

    def produce() -> bytes:
        features, offset = [], 0
        while True:
            page = json.loads(
                http_get(
                    f"{layer_url}/query",
                    {
                        "where": where,
                        "geometry": f"{WEST},{SOUTH},{EAST},{NORTH}",
                        "geometryType": "esriGeometryEnvelope",
                        "inSR": 4326,
                        "outSR": 4326,
                        "spatialRel": "esriSpatialRelIntersects",
                        "outFields": "*",
                        "f": "geojson",
                        "resultOffset": offset,
                        "resultRecordCount": 1000,
                    },
                )
            )
            if "features" not in page:
                raise ValueError(f"unexpected reply: {json.dumps(page)[:150]}")
            features += page["features"]
            more = page.get("exceededTransferLimit") or page.get("properties", {}).get(
                "exceededTransferLimit"
            )
            if not page["features"] or not (more or len(page["features"]) == 1000):
                break
            offset += len(page["features"])
        return json.dumps({"type": "FeatureCollection", "features": features}).encode()

    return cached(source, name, "geojson", layer_url, f"{where}; bbox {BOUNDS}", produce, **opts)


def fars(year: int, **opts) -> Cached:
    url = f"https://static.nhtsa.gov/nhtsa/downloads/FARS/{year}/National/FARS{year}NationalCSV.zip"
    return cached(
        "fars", str(year), "zip", url, f"FARS {year} national CSV", lambda: http_get(url, timeout=600), **opts
    )


def fars_cyclist_deaths(got: Cached) -> gpd.GeoDataFrame:
    """Fatally injured cyclists (PER_TYP 6 or 7, INJ_SEV 4) in New Jersey, one row per crash."""
    archive = zipfile.ZipFile(got.path)

    def table(stem: str) -> pd.DataFrame:
        member = next(n for n in archive.namelist() if n.lower().split("/")[-1] == f"{stem}.csv")
        df = pd.read_csv(io.BytesIO(archive.read(member)), encoding="latin-1", low_memory=False)
        df.columns = [c.upper() for c in df.columns]
        return df[df["STATE"] == 34]

    people = table("person")
    cases = people.loc[people["PER_TYP"].isin([6, 7]) & (people["INJ_SEV"] == 4), "ST_CASE"].unique()
    crashes = table("accident")
    crashes = crashes[crashes["ST_CASE"].isin(cases) & crashes["LATITUDE"].between(38, 42)]
    points = gpd.points_from_xy(crashes["LONGITUD"], crashes["LATITUDE"])
    return gpd.GeoDataFrame(
        crashes[["ST_CASE", "YEAR", "MONTH", "DAY", "TWAY_ID", "TWAY_ID2"]], geometry=points, crs=CRS
    )
