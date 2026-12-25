"""Fetchers for the remaining authoritative sources: Overpass, TIGER, geocoders, ArcGIS services and FARS.

Each returns cached bytes or raises SourceUnavailable; the build carries on without a blocked source and
records the gap, it never fills one in.
"""

import csv
import io
import json
import time
import zipfile
from xml.etree import ElementTree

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
    "amenities": """
      nwr["amenity"~"^(school|place_of_worship|townhall|fuel|cafe|restaurant|fast_food|library|police|fire_station)$"]({b});
      nwr["leisure"="swimming_pool"]["name"]({b}); nwr["leisure"="water_park"]({b});
      nwr["shop"~"^(bicycle|mall)$"]({b});""",
}


_overpass_down = False


def overpass(name: str, **opts) -> Cached:
    box = f"{SOUTH},{WEST},{NORTH},{EAST}"
    query = f"[out:json][timeout:180];({OVERPASS_QUERIES[name].format(b=box)});out tags geom;"

    def produce() -> tuple[bytes, dict]:
        # The free public servers are often busy, so take turns with growing pauses instead of giving up at once.
        # Once every server has failed a full round for one query, later queries get a single try each.
        global _overpass_down
        errors = []
        for wait in (0,) if _overpass_down else (0, 20, 60, 120):
            time.sleep(wait)
            for url in OVERPASS:
                try:
                    r = requests.post(
                        url, data={"data": query}, timeout=240, headers={"User-Agent": USER_AGENT}
                    )
                    r.raise_for_status()
                    if "elements" in r.json() and "remark" not in r.json():
                        return r.content, {"url": url}
                    errors.append(ValueError(r.json().get("remark", "no elements in the reply")))
                except (requests.RequestException, ValueError) as exc:
                    errors.append(exc)
        _overpass_down = True
        raise SourceUnavailable(f"all Overpass servers failed, last error {type(errors[-1]).__name__}")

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


UNION_COUNTY = "039"


def tiger(kind: str, **opts) -> Cached:
    year = AREA["tiger_year"]
    file = {
        "roads": f"ROADS/tl_{year}_34{UNION_COUNTY}_roads.zip",
        "cousub": f"COUSUB/tl_{year}_34_cousub.zip",
    }[kind]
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


def census_batch(rows: list[tuple[str, str, str, str]], **opts) -> Cached:
    """Geocode (id, street, town, zip) rows in one request. Business addresses only, never survey data."""
    url = "https://geocoding.geo.census.gov/geocoder/locations/addressbatch"
    text = io.StringIO()
    csv.writer(text).writerows((i, street, town, "NJ", postcode) for i, street, town, postcode in rows)

    def produce() -> bytes:
        response = requests.post(
            url,
            files={"addressFile": ("addresses.csv", text.getvalue(), "text/csv")},
            data={"benchmark": "Public_AR_Current"},
            timeout=600,
            headers={"User-Agent": USER_AGENT},
        )
        response.raise_for_status()
        if len(response.text.splitlines()) < len(rows) / 2:
            raise ValueError("the batch geocoder returned too few rows")
        return response.content

    return cached("census_geocoder", "batch", "csv", url, f"{len(rows)} business addresses", produce, **opts)


def census_batch_points(got: Cached) -> dict[str, shapely.Point]:
    """Input address text -> point, for the rows that matched."""
    found = {}
    for row in csv.reader(io.StringIO(got.path.read_text())):
        if len(row) > 5 and row[2] == "Match":
            lon, lat = row[5].split(",")
            found[row[0]] = shapely.Point(float(lon), float(lat))
    return found


def document(source: str, name: str, url: str, **opts) -> Cached:
    """A plan or map document we quote from, kept with its checksum so a changed edition is noticed."""
    return cached(source, name, "pdf", url, "document", lambda: http_get(url), **opts)


NJDOT_CYCLIST_DEATHS = "Severity='Fatality' AND Crash_Type='Pedalcyclist'"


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


def njsp(year: int, **opts) -> Cached:
    url = f"https://www.nj.gov/njsp/info/fatalacc/FAUQStats{year}.xml"
    return cached("njsp_crashes", str(year), "xml", url, f"{year} list", lambda: http_get(url), **opts)


def njsp_cyclist_deaths(got: Cached) -> pd.DataFrame:
    """Date, county, town and road of each crash that killed a cyclist. The list gives nothing about the person."""
    rows = []
    for county in ElementTree.parse(got.path).getroot().iter("COUNTY"):
        for town in county.iter("MUNICIPALITY"):
            for crash in town.iter("ACCIDENT"):
                if int(crash.findtext("FATAL_B") or 0):
                    month, day, year = crash.get("DATE").split("/")
                    rows.append(
                        {
                            "date": f"{year}-{month}-{day}",
                            "county": county.get("CNAME"),
                            "town": town.get("MNAME").rsplit(" ", 1)[0].title(),
                            "road": " ".join((crash.findtext("LOCATION") or "").split()),
                        }
                    )
    return pd.DataFrame(rows, columns=["date", "county", "town", "road"])


def fars_cyclist_deaths(got: Cached) -> gpd.GeoDataFrame:
    """Fatally injured cyclists (PER_TYP 6 or 7, INJ_SEV 4) in New Jersey, one row per crash."""
    archive = zipfile.ZipFile(got.path)

    def table(stem: str) -> pd.DataFrame:
        member = next(n for n in archive.namelist() if n.lower().split("/")[-1] == f"{stem}.csv")
        raw = archive.read(member).removeprefix(b"\xef\xbb\xbf")  # some years start with a byte-order mark
        df = pd.read_csv(io.BytesIO(raw), encoding="latin-1", low_memory=False)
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
