"""Points of interest, placed from Overture places and checked against National Address Database points."""

import re

import geopandas as gpd
import shapely

from pipeline.config import CORE_TOWNS, CRS, METRIC, load
from pipeline.layers.streets import normalise, similar, with_town
from pipeline.provenance import clip, stamp
from pipeline.sources import overture

FAR_M = 50  # the brief's threshold for "these two sources disagree"
SHARED = 4  # this many listings at one address means a mall or campus, where the listing's own spot is better
DUPLICATE_M = 150


def load_places(town_layer, **opts):
    places, got = overture.read("place", **opts)
    places = clip(places[places["operating_status"].fillna("open") == "open"])
    places["taxonomy"] = [t["primary"] if t else "" for t in places["taxonomy"]]
    places["basic_category"] = places["basic_category"].fillna("")
    places["name"] = places["name"].fillna("").str.strip()
    places["address"] = [_address(a) for a in places["addresses"]]
    places["provider"] = [s[0]["dataset"] for s in places["sources"]]
    places["town"] = with_town(places, town_layer)
    # Keyed on the town the listing states, since a listing placed in the wrong town is one of the errors to catch.
    stated = [
        (a[0].get("locality") or "").lower() if a is not None and len(a) else "" for a in places["addresses"]
    ]
    places["address_key"] = [
        f"{normalise(a)}|{s or t.lower()}" if a else ""
        for a, s, t in zip(places["address"], stated, places["town"], strict=True)
    ]
    shared = places["address_key"].value_counts()
    places["shared_address"] = places["address_key"].map(shared).ge(SHARED) & places["address_key"].ne("")
    keep = [
        "name",
        "taxonomy",
        "basic_category",
        "address",
        "address_key",
        "shared_address",
        "provider",
        "confidence",
        "town",
        "geometry",
    ]
    return places[keep], got


def _address(value) -> str:
    if value is None or not len(value) or not value[0].get("freeform"):
        return ""
    text = value[0]["freeform"].strip()
    # Some providers repeat the street line: "182 Westfield Ave 182 Westfield Ave".
    half = len(text) // 2
    return text[:half] if text[:half].strip() == text[half:].strip() else text


class AddressBook:
    """Local geocoder over National Address Database points."""

    def __init__(self, **opts):
        points, self.got = overture.read("address", **opts)
        points = points[points["number"].notna() & points["street"].notna()].to_crs(METRIC)
        points["town"] = [
            (lv[1]["value"] if len(lv) > 1 else "").split(", ")[-1] for lv in points["address_levels"]
        ]
        points["town"] = points["town"].str.replace(r"\s+(?:Township|Borough|City|Town)$", "", regex=True)
        points["key"] = points["number"].str.strip().str.upper() + "|" + points["street"].map(normalise)
        self.points = points[["key", "town", "postcode", "geometry"]]
        self.by_key = self.points.groupby("key").indices

    def nearest(self, address: str, near: shapely.Point, town: str) -> shapely.Point | None:
        """Address point (metric CRS) for a street address in `town`, or None.

        The same number and street often exists in the next town, so another town only counts when it is
        within the disagreement threshold (a listing sitting right on a border).
        """
        match = re.match(r"\s*(\d+)[\w-]*\s+(.+?)(?:,|\s+(?:ste|suite|unit|fl|apt|#)\b.*|$)", address, re.I)
        if not match:
            return None
        rows = self.by_key.get(f"{match[1]}|{normalise(match[2])}")
        if rows is None:
            return None
        candidates = self.points.iloc[rows]
        gaps = candidates.distance(near)
        candidates = candidates[(candidates["town"] == town) | (gaps <= FAR_M)]
        return None if candidates.empty else candidates.geometry.loc[candidates.distance(near).idxmin()]

    def lookup(self, number: str, street: str, postcode: str) -> shapely.Point | None:
        rows = self.by_key.get(f"{number}|{normalise(street)}")
        if rows is None:
            return None
        hits = self.points.iloc[rows]
        hits = hits[hits["postcode"] == postcode]
        return shapely.centroid(shapely.union_all(hits.geometry.values)) if len(hits) else None


def select(places: gpd.GeoDataFrame, rule: dict, floor: float) -> gpd.GeoDataFrame:
    keep = places["confidence"] >= rule.get("min_confidence", floor)
    if "taxonomy" in rule:
        keep &= places["taxonomy"].isin(rule["taxonomy"])
    if "taxonomy_regex" in rule:
        keep &= places["taxonomy"].str.contains(rule["taxonomy_regex"])
    if "basic_category" in rule:
        keep &= places["basic_category"].isin(rule["basic_category"])
    if "include" in rule:
        keep &= places["name"].str.contains(rule["include"], case=False, regex=True)
    if "exclude" in rule:
        keep &= ~places["name"].str.contains(rule["exclude"], case=False, regex=True)
    if rule.get("require_address"):
        keep &= places["address"].str.match(r"\d")
    if rule.get("core_towns_only"):
        keep &= places["town"].isin(CORE_TOWNS)
    return places[keep].copy()


def dedupe(gdf: gpd.GeoDataFrame, radius: float = DUPLICATE_M) -> gpd.GeoDataFrame:
    """Keep the most confident record among neighbours with matching names, or like names at one address."""
    gdf = gdf.sort_values(["confidence", "name"], ascending=[False, True]).reset_index(drop=True)
    names, keys = gdf["name"].tolist(), gdf["address_key"]
    points = gdf.geometry.to_crs(METRIC).values
    tree = shapely.STRtree(points)
    at_address = keys[keys != ""].groupby(keys).indices
    positions = {k: keys[keys != ""].index[v] for k, v in at_address.items()}
    dropped: set[int] = set()
    for i in range(len(gdf)):
        if i in dropped:
            continue
        near = {int(j) for j in tree.query(points[i].buffer(radius)) if similar(names[i], names[j]) >= 85}
        same = {int(j) for j in positions.get(keys[i], []) if similar(names[i], names[j]) >= 55}
        dropped |= {j for j in near | same if j > i}
    return gdf.drop(index=sorted(dropped)).reset_index(drop=True)


def thin(gdf: gpd.GeoDataFrame, metres: float) -> gpd.GeoDataFrame:
    """Keep one point, the most confident, per cluster of points closer than `metres`."""
    order = {"high": 0, "medium": 1, "low": 2}
    gdf = gdf.sort_values("confidence", key=lambda c: c.map(order), kind="stable").reset_index(drop=True)
    points = gdf.geometry.to_crs(METRIC).values
    kept: list[int] = []
    for i, point in enumerate(points):
        if all(point.distance(points[k]) > metres for k in kept):
            kept.append(i)
    return gdf.loc[kept].reset_index(drop=True)


def check_addresses(gdf: gpd.GeoDataFrame, book: AddressBook) -> gpd.GeoDataFrame:
    """Compare each POI with its address point: agree within 50 m, or move to the address point and say so."""
    metric = gdf.geometry.to_crs(METRIC)
    level, notes, offset, geoms = [], [], [], []
    for point, address, town, shared in zip(
        metric, gdf["address"], gdf["town"], gdf["shared_address"], strict=True
    ):
        found = book.nearest(address, point, town) if address else None
        gap = round(point.distance(found)) if found is not None else None
        offset.append(gap)
        geoms.append(point)
        level.append("high" if gap is not None and gap <= FAR_M else "medium")
        if found is None:
            notes.append("No matching address point to check against")
        elif gap <= FAR_M:
            notes.append(f"Within {gap} m of its address point")
        elif shared:
            notes.append(
                f"{gap} m from its address point; kept, because the address covers a whole mall or campus"
            )
        else:
            # Listings are often placed at a street or lot centre. Address points are surveyed.
            notes.append(f"Listing was {gap} m from its address point; shown at the address point")
            geoms[-1] = found
    out = gdf.copy()
    out["confidence"], out["notes"], out["address_offset_m"] = level, notes, offset
    out["geometry"] = gpd.GeoSeries(geoms, crs=METRIC).to_crs(CRS).values
    return out


def symbol(taxonomy: str) -> str:
    """Map symbol from the listing's own category; names mislead ("I Am Temple" is a church)."""
    if taxonomy.startswith("jewish"):
        return "star_of_david"
    return "other" if taxonomy.split("_")[0] in ("buddhist", "muslim", "hindu", "sikh", "place") else "cross"


def poi_layers(town_layer, **opts) -> dict[str, gpd.GeoDataFrame]:
    rules = load("pois")
    places, got = load_places(town_layer, **opts)
    book = AddressBook(**opts)
    layers = {}
    for layer, rule in rules["layers"].items():
        found = dedupe(select(places, rule, rules["defaults"]["min_confidence"]))
        found = check_addresses(found, book)
        # Moving to address points can stack two listings of one place, so dedupe again, tightly.
        found = dedupe(found, radius=30)
        if "one_per_m" in rule:
            found = thin(found, rule["one_per_m"])
        if layer == "poi_worship":
            found["symbol"] = found["taxonomy"].map(symbol)
        layers[layer] = stamp(
            found.drop(columns=["basic_category", "address_key", "shared_address"]),
            layer,
            source="Overture Maps places",
            source_url="https://docs.overturemaps.org/guides/places/",
            retrieved_at=got.retrieved_at,
        )
    layers["poi_named"] = named(places, book)
    return layers


def named(places: gpd.GeoDataFrame, book: AddressBook) -> gpd.GeoDataFrame:
    """Businesses the brief names by address. A missing address is left out, never guessed."""
    metric = places.to_crs(METRIC)
    rows = []
    for spec in load("pois")["named_places"]:
        point = book.lookup(spec["number"], spec["street"], spec["postcode"])
        if point is None:
            continue
        hits = (
            metric[metric["name"].str.contains(spec["place_regex"], case=False)]
            if "place_regex" in spec
            else metric[:0]
        )
        gap = round(hits.distance(point).min()) if len(hits) else None
        agrees = gap is not None and gap <= FAR_M
        rows.append(
            {
                "name": spec["name"],
                "address": spec["address"],
                "town": spec["town"],
                "geometry": point,
                "confidence": "high" if agrees else "medium",
                "address_offset_m": gap,
                "notes": f"Address point, and a business listing {gap} m away agrees"
                if agrees
                else "Address point is confirmed. That this business is there comes from the project brief only.",
            }
        )
    gdf = gpd.GeoDataFrame(rows, crs=METRIC).to_crs(CRS)
    return stamp(
        gdf,
        "poi_named",
        source="National Address Database (US DOT) via Overture addresses",
        source_url="https://www.transportation.gov/gis/national-address-database",
        retrieved_at=book.got.retrieved_at,
    )
