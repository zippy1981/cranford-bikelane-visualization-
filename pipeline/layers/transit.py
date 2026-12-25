"""Bus routes and train stations from NJ Transit GTFS."""

import geopandas as gpd
import shapely

from pipeline.config import CORE_TOWNS, CRS, METRIC
from pipeline.provenance import clip, share_near, stamp
from pipeline.sources import gtfs, overture

MIN_STOPS = 3  # express buses that only pass through on the Parkway have none


def _freshness(feed: gtfs.Feed) -> tuple[str, bool]:
    first, last = feed.service_dates()
    pretty = [f"{d[:4]}-{d[4:6]}-{d[6:]}" for d in (first, last)]
    expired = pretty[1] < feed.got.retrieved_at[:10]
    text = f"Schedule covers {pretty[0]} to {pretty[1]}"
    return (text + "; it has expired, so check for route changes" if expired else text), expired


def bus_routes(town_layer, street_layer, **opts) -> gpd.GeoDataFrame:
    feed = gtfs.Feed(gtfs.fetch("bus", **opts))
    core = town_layer[town_layer["name"].isin(CORE_TOWNS)].union_all()
    stops = feed.stops()
    local_stops = set(stops[stops.within(core)]["stop_id"])
    times = feed.table("stop_times")[["trip_id", "stop_id"]]
    trips = feed.table("trips").merge(feed.table("routes"), on="route_id")
    times = times[times["stop_id"].isin(local_stops)].merge(
        trips[["trip_id", "route_short_name"]], on="trip_id"
    )
    counts = times.groupby("route_short_name")["stop_id"].nunique()
    serving = counts[counts >= MIN_STOPS]
    trips = trips[trips["route_short_name"].isin(serving.index)]
    shapes = feed.shapes(set(trips["shape_id"].dropna()))
    shapes = clip(shapes).to_crs(METRIC)
    network = shapely.STRtree(shapely.get_parts(street_layer.to_crs(METRIC).geometry.values))

    note, expired = _freshness(feed)
    rows = []
    for route, group in trips.groupby("route_short_name"):
        lines = shapes[shapes["shape_id"].isin(group["shape_id"])].geometry
        if lines.empty:
            continue
        # Snap near-identical variants together so one street is not drawn thirty times.
        merged = shapely.line_merge(
            shapely.union_all([shapely.set_precision(g.simplify(3), 5) for g in lines])
        )
        on_street = share_near(merged, network, 25)
        rows.append(
            {
                "name": f"Route {route}",
                "route": route,
                "local_stops": int(serving[route]),
                "on_street_share": round(on_street, 3),
                "geometry": merged,
                "confidence": "high" if on_street > 0.95 and not expired else "medium",
                "notes": f"{note}. {on_street:.0%} of the line lies on mapped streets.",
            }
        )
    gdf = gpd.GeoDataFrame(rows, crs=METRIC).to_crs(CRS)
    gdf["order"] = gdf["route"].str.extract(r"(\d+)")[0].astype(int)
    # Snapping can push a point a metre past the frame, so clip again.
    gdf = clip(gdf.sort_values("order").drop(columns="order"))
    return stamp(
        gdf,
        "bus_routes",
        source="NJ Transit bus GTFS",
        source_url=feed.got.meta["url"],
        retrieved_at=feed.got.retrieved_at,
    )


def badges(
    routes: gpd.GeoDataFrame, town_layer: gpd.GeoDataFrame, every: float = 1400, cell: float = 700
) -> gpd.GeoDataFrame:
    """Route number labels along the lines. Routes sharing a street share one label."""
    core = town_layer[town_layer["name"].isin(CORE_TOWNS)].to_crs(METRIC).union_all()
    spots: dict[tuple[int, int], tuple[shapely.Point, set[str]]] = {}
    lines = routes.to_crs(METRIC)
    for row in lines.itertuples():
        for part in shapely.get_parts(row.geometry):
            for at in range(int(every / 3), int(part.length), int(every)):
                point = part.interpolate(at)
                if point.within(core):
                    spots.setdefault((int(point.x // cell), int(point.y // cell)), (point, set()))
    for point, names in spots.values():
        names |= set(lines.loc[lines.distance(point) < 20, "route"])
    rows = [
        {"layer": "bus_badges", "routes": " ".join(sorted(names, key=int)), "geometry": point}
        for point, names in spots.values()
    ]
    return gpd.GeoDataFrame(rows, crs=METRIC).to_crs(CRS)


def train_stations(**opts) -> gpd.GeoDataFrame:
    """Stations from GTFS, confirmed by the OSM station within 300 m (platforms are long)."""
    feed = gtfs.Feed(gtfs.fetch("rail", **opts))
    stations = clip(feed.stops())[["stop_name", "geometry"]]
    stations["name"] = stations.pop("stop_name").str.title() + " Station"
    osm, _ = overture.read("infrastructure", **opts)
    osm = osm[osm["class"] == "railway_station"].to_crs(METRIC)
    gaps = [round(osm.distance(p).min()) for p in stations.geometry.to_crs(METRIC)]
    stations["confidence"] = ["high" if g <= 300 else "medium" for g in gaps]
    stations["notes"] = [f"OpenStreetMap station is {g} m away" for g in gaps]
    return stamp(
        stations,
        "train_stations",
        source="NJ Transit rail GTFS",
        source_url=feed.got.meta["url"],
        retrieved_at=feed.got.retrieved_at,
    )
