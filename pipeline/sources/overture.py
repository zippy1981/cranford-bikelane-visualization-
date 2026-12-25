"""Overture Maps on S3: OSM-derived roads, rail, land use and boundaries, plus places and US address points."""

import io
import os

import geopandas as gpd
import pyarrow.compute as pc
import pyarrow.dataset as ds
import pyarrow.fs as pafs
import pyarrow.parquet as pq
import shapely

from pipeline.cache import Cached, cached
from pipeline.config import AREA, BOUNDS, CRS

RELEASE = AREA["overture_release"]
TYPES = {
    "segment": "transportation",
    "land_use": "base",
    "infrastructure": "base",
    "place": "places",
    "division_area": "divisions",
    "building": "buildings",
    "address": "addresses",
}
# Contact details of businesses and people are never stored, not even in the raw cache.
DROP = ["phones", "emails", "socials"]


def _s3() -> pafs.S3FileSystem:
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    ca = os.environ.get("AWS_CA_BUNDLE") or os.environ.get("SSL_CERT_FILE")
    return pafs.S3FileSystem(
        anonymous=True,
        region="us-west-2",
        proxy_options=proxy or None,
        **({"tls_ca_file_path": ca} if ca else {}),
    )


def fetch(kind: str, **opts) -> Cached:
    path = f"overturemaps-us-west-2/release/{RELEASE}/theme={TYPES[kind]}/type={kind}"
    west, south, east, north = BOUNDS

    def produce() -> bytes:
        near = (
            (pc.field("bbox", "xmin") < east)
            & (pc.field("bbox", "xmax") > west)
            & (pc.field("bbox", "ymin") < north)
            & (pc.field("bbox", "ymax") > south)
        )
        dataset = ds.dataset(path, filesystem=_s3(), format="parquet")
        table = dataset.to_table(filter=near, columns=[c for c in dataset.schema.names if c not in DROP])
        out = io.BytesIO()
        pq.write_table(table.sort_by("id"), out, compression="zstd")
        return out.getvalue()

    source = "nad" if kind == "address" else "overture"
    return cached(source, kind, "parquet", f"s3://{path}", f"bbox intersects {BOUNDS}", produce, **opts)


def read(kind: str, **opts) -> tuple[gpd.GeoDataFrame, Cached]:
    got = fetch(kind, **opts)
    df = pq.read_table(got.path).to_pandas()
    gdf = gpd.GeoDataFrame(df, geometry=shapely.from_wkb(df["geometry"]), crs=CRS)
    if "names" in gdf:
        gdf["name"] = [n["primary"] if n else None for n in gdf["names"]]
    return gdf, got


def osm_id(sources) -> str | None:
    """'w12345' for OSM-sourced rows (version suffix removed), else None."""
    for s in sources:
        if s["dataset"] == "OpenStreetMap" and s.get("record_id"):
            return s["record_id"].split("@")[0]
    return None


def osm_ids(sources) -> list[str]:
    return sorted(
        {
            s["record_id"].split("@")[0]
            for s in sources
            if s["dataset"] == "OpenStreetMap" and s.get("record_id")
        }
    )


def osm_url(record) -> str:
    # pandas turns a missing id into NaN, hence the type check
    kind = (
        {"w": "way", "n": "node", "r": "relation"}.get(record[0])
        if isinstance(record, str) and record
        else None
    )
    return f"https://www.openstreetmap.org/{kind}/{record[1:]}" if kind else "https://docs.overturemaps.org/"
