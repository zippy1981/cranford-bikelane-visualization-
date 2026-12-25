"""NJ Transit GTFS. Primary: njtransit.com. Fallback: MobilityData's hosted copy of the same feed."""

import io
import zipfile

import geopandas as gpd
import pandas as pd
import requests
import shapely

from pipeline.cache import Cached, SourceUnavailable, cached, http_get
from pipeline.config import CRS

MIRROR = (
    "https://storage.googleapis.com/storage/v1/b/mdb-latest/o/"
    "us-new-jersey-new-jersey-transit-nj-transit-gtfs-{}.zip?alt=media"
)
FEEDS = {
    "bus": ("gtfs_bus", "https://www.njtransit.com/bus_data.zip", MIRROR.format(508)),
    "rail": ("gtfs_rail", "https://www.njtransit.com/rail_data.zip", MIRROR.format(509)),
}


def fetch(mode: str, **opts) -> Cached:
    source, primary, mirror = FEEDS[mode]

    def produce() -> tuple[bytes, dict]:
        for url in (primary, mirror):
            try:
                data = http_get(url)
            except requests.RequestException:
                continue
            if zipfile.is_zipfile(io.BytesIO(data)):
                extra = {
                    "substitution": "njtransit.com was unreachable; used MobilityData's hosted copy of the feed"
                }
                return data, {"url": url, **(extra if url == mirror else {})}
        raise SourceUnavailable("neither njtransit.com nor the MobilityData mirror answered")

    return cached(source, mode, "zip", primary, "full static feed", produce, **opts)


class Feed:
    def __init__(self, got: Cached):
        self.got = got
        self.zip = zipfile.ZipFile(got.path)

    def table(self, name: str) -> pd.DataFrame:
        return pd.read_csv(self.zip.open(f"{name}.txt"), dtype=str, skipinitialspace=True)

    def service_dates(self) -> tuple[str, str]:
        dates = self.table("calendar_dates")["date"]
        return dates.min(), dates.max()

    def stops(self) -> gpd.GeoDataFrame:
        stops = self.table("stops")
        lon, lat = stops["stop_lon"].astype(float), stops["stop_lat"].astype(float)
        return gpd.GeoDataFrame(stops, geometry=gpd.points_from_xy(lon, lat), crs=CRS)

    def shapes(self, shape_ids: set[str] | None = None) -> gpd.GeoDataFrame:
        pts = self.table("shapes")
        if shape_ids is not None:
            pts = pts[pts["shape_id"].isin(shape_ids)]
        pts = pts.assign(
            seq=pts["shape_pt_sequence"].astype(int),
            x=pts["shape_pt_lon"].astype(float),
            y=pts["shape_pt_lat"].astype(float),
        ).sort_values(["shape_id", "seq"])
        lines = {
            k: shapely.LineString(g[["x", "y"]].to_numpy()) for k, g in pts.groupby("shape_id") if len(g) > 1
        }
        return gpd.GeoDataFrame({"shape_id": list(lines)}, geometry=list(lines.values()), crs=CRS)
