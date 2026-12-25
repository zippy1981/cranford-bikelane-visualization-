"""Points of interest, placed from Overture places and checked against National Address Database points."""

import hashlib
import re

import geopandas as gpd
import pandas as pd
import shapely

from pipeline.cache import SourceUnavailable
from pipeline.config import CORE_TOWNS, CRS, METRIC, load
from pipeline.layers.streets import normalise, similar, with_town
from pipeline.provenance import clip, stamp
from pipeline.sources import overture, remote

FAR_M = 50  # the brief's threshold for "these two sources disagree"
SHARED = 4  # this many listings at one address means a mall or campus, where the listing's own spot is better
DUPLICATE_M = 150
OSM_NEAR_M = 150
CAMPUS_M = 250  # a hospital or college listing can sit well inside its grounds
CENSUS_FAR_M = 150  # the Census geocoder interpolates along a block, so allow it about one block


def load_places(town_layer, **opts):
    places, got = overture.read("place", **opts)
    places = clip(places[places["operating_status"].fillna("open") == "open"])
    places["taxonomy"] = [t["primary"] if t else "" for t in places["taxonomy"]]
    places["basic_category"] = places["basic_category"].fillna("")
    places["name"] = places["name"].fillna("").str.strip()
    places["address"] = [_address(a) for a in places["addresses"]]
    places["provider"] = [s[0]["dataset"] for s in places["sources"]]
    places["town"] = with_town(places, town_layer)
    places["postcode"] = [
        (a[0].get("postcode") or "")[:5] if a is not None and len(a) else "" for a in places["addresses"]
    ]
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
        "postcode",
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


SERVICES = re.compile(r"\b(?:police|fire|library|elementary|middle|high)\b", re.I)


def _different_service(a: str, b: str) -> bool:
    """A police and a fire department share a street and most of a name, but they are two places."""
    kinds = [{w.lower() for w in SERVICES.findall(n)} for n in (a, b)]
    return bool(kinds[0] and kinds[1]) and not kinds[0] & kinds[1]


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
        dropped |= {j for j in near | same if j > i and not _different_service(names[i], names[j])}
    return gdf.drop(index=sorted(dropped)).reset_index(drop=True)


def thin(gdf: gpd.GeoDataFrame, metres: float) -> gpd.GeoDataFrame:
    """Keep one point per cluster closer than `metres`: the one OSM also names, else the most confident."""
    rank = gdf["confidence"].map({"high": 0, "medium": 1, "low": 2})
    if "osm_agrees" in gdf:
        rank = rank - 3 * gdf["osm_agrees"]
    gdf = gdf.loc[rank.sort_values(kind="stable").index].reset_index(drop=True)
    points = gdf.geometry.to_crs(METRIC).values
    kept: list[int] = []
    for i, point in enumerate(points):
        if all(point.distance(points[k]) > metres for k in kept):
            kept.append(i)
    return gdf.loc[kept].reset_index(drop=True)


def census_key(address: str, postcode: str) -> str:
    return hashlib.sha256(f"{address}|{postcode}".lower().encode()).hexdigest()[:12]


def fetch_census_batch(town_layer, **opts):
    """Geocode the address of every place that any layer uses, in one request."""
    rules = load("pois")
    places, _ = load_places(town_layer, **opts)
    used = pd.concat(
        [select(places, r, rules["defaults"]["min_confidence"]) for r in rules["layers"].values()]
    )
    used = used[used["address"].str.match(r"\d") & (used["town"] != "")]
    rows = {
        census_key(a, p): (a, t, p)
        for a, t, p in zip(used["address"], used["town"], used["postcode"], strict=True)
    }
    return remote.census_batch([(k, *v) for k, v in sorted(rows.items())], **opts)


def census_points(**opts) -> dict[str, shapely.Point]:
    """Census geocoder results by address key, in the metric CRS. Empty when the batch was never fetched."""
    try:
        found = remote.census_batch_points(remote.census_batch([], **opts))
    except SourceUnavailable:
        return {}
    metric = gpd.GeoSeries(found, crs=CRS).to_crs(METRIC)
    return dict(zip(metric.index, metric, strict=True))


def check_addresses(
    gdf: gpd.GeoDataFrame, book: AddressBook, census: dict, mapped: gpd.GeoDataFrame | None = None
) -> gpd.GeoDataFrame:
    """Compare each POI with its address point: agree within 50 m, or move to the address point and say so.

    A like-named place in `mapped` (OpenStreetMap, metric CRS) that sits by the listing, and not by the address point,
    keeps the listing where it is: address points for ranges such as "6-20 South Ave" can be a block away.

    Without an address point, the Census geocoder can confirm a listing. It estimates positions along the street, so
    a mismatch there only lowers confidence and never moves a point.
    """
    metric = gdf.geometry.to_crs(METRIC)
    level, notes, offset, census_offset, geoms = [], [], [], [], []
    for point, name, address, town, shared, postcode in zip(
        metric,
        gdf["name"],
        gdf["address"],
        gdf["town"],
        gdf["shared_address"],
        gdf["postcode"],
        strict=True,
    ):
        found = book.nearest(address, point, town) if address else None
        estimate = census.get(census_key(address, postcode))
        apart = round((found or point).distance(estimate)) if estimate is not None else None
        census_offset.append(apart)
        if found is None and apart is not None:
            offset.append(None)
            geoms.append(point)
            level.append("high" if apart <= FAR_M else "medium" if apart <= CENSUS_FAR_M else "low")
            notes.append(
                f"No address point. The Census geocoder puts the address {apart} m away"
                + ("" if apart <= CENSUS_FAR_M else ", so the position needs checking")
            )
            continue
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
        elif _mapped_at(point, found, name, mapped):
            notes.append(f"Listing is {gap} m from its address point, but kept in place")
        else:
            # Listings are often placed at a street or lot centre. Address points are surveyed.
            notes.append(f"Listing was {gap} m from its address point; shown at the address point")
            geoms[-1] = found
    out = gdf.copy()
    out["confidence"], out["notes"], out["address_offset_m"] = level, notes, offset
    out["census_offset_m"] = census_offset
    out["geometry"] = gpd.GeoSeries(geoms, crs=METRIC).to_crs(CRS).values
    return out


def _mapped_at(listing: shapely.Point, address: shapely.Point, name: str, mapped) -> bool:
    """Whether OSM places it within 50 m of the listing and closer to that than to the address point."""
    if mapped is None:
        return False
    near = mapped[mapped.distance(listing) <= FAR_M]
    return any(
        similar(name, n) >= 85 and p.distance(listing) < p.distance(address)
        for n, p in zip(near["name"], near.geometry, strict=True)
    )


def of_kind(osm: gpd.GeoDataFrame | None, layer: str) -> gpd.GeoDataFrame | None:
    if osm is None:
        return None
    return osm[[any(t.get(k) in v for k, v in OSM_KINDS[layer].items()) for t in osm["tags"]]]


OSM_KINDS = {
    "poi_schools": {"amenity": {"school"}},
    "poi_worship": {"amenity": {"place_of_worship"}},
    "poi_municipal": {"amenity": {"townhall", "library", "police", "fire_station"}},
    "poi_pools": {"leisure": {"swimming_pool", "water_park"}},
    "poi_gas": {"amenity": {"fuel"}},
    "poi_food": {"amenity": {"cafe", "restaurant", "fast_food"}},
    "poi_shopping": {"shop": {"mall"}},
    "poi_bike_shops": {"shop": {"bicycle"}},
    "poi_dairy_queen": {"amenity": {"fast_food"}},
}


def osm_amenities(town_layer, **opts) -> gpd.GeoDataFrame | None:
    """Named amenities mapped by OpenStreetMap volunteers: independent of the business listings in Overture."""
    try:
        got = remote.overpass("amenities", **opts)
    except SourceUnavailable:
        return None
    found = remote.overpass_frame(got)
    # Buildings and grounds arrive as outlines; a place needs one point inside it.
    found["geometry"] = [
        shapely.Polygon(g).representative_point() if g.geom_type == "LineString" and g.is_ring else g.centroid
        for g in found.geometry
    ]
    found = clip(found)
    found["name"] = [t.get("name", "") for t in found["tags"]]
    found = found[found["name"] != ""].reset_index(drop=True)
    found["town"] = with_town(found, town_layer)
    return found.to_crs(METRIC)


def confirm_with_osm(gdf: gpd.GeoDataFrame, layer: str, osm: gpd.GeoDataFrame | None) -> gpd.GeoDataFrame:
    """A like-named OSM amenity of the same kind close by is a second source, so the place scores high."""
    if osm is None:
        return gdf
    same = of_kind(osm, layer)
    tree, out = shapely.STRtree(same.geometry.values), gdf.assign(osm_agrees=False)
    for i, point in zip(gdf.index, gdf.geometry.to_crs(METRIC), strict=True):
        near = [same.iloc[j] for j in tree.query(point.buffer(OSM_NEAR_M))]
        near = [n for n in near if similar(gdf.loc[i, "name"], n["name"]) >= 85]
        if near:
            gap = round(min(n.geometry.distance(point) for n in near))
            out.loc[i, "confidence"], out.loc[i, "osm_agrees"] = "high", True
            out.loc[i, "notes"] = f"{gdf.loc[i, 'notes']}. OpenStreetMap has it {gap} m away"
    return out


def flag_brands(gdf: gpd.GeoDataFrame, osm: gpd.GeoDataFrame | None) -> gpd.GeoDataFrame:
    """Lower a gas station's confidence when OSM has the same forecourt under another brand."""
    pumps, out = of_kind(osm, "poi_gas"), gdf.copy()
    if pumps is None:
        return out
    for i, point in gdf.geometry.to_crs(METRIC).items():
        here = set(pumps.loc[pumps.distance(point) <= 40, "name"])
        if here and not any(similar(gdf.loc[i, "name"], n) >= 80 for n in here):
            out.loc[i, "confidence"] = "low"
            out.loc[i, "notes"] = f"{gdf.loc[i, 'notes']}. OpenStreetMap calls it {' / '.join(sorted(here))}"
    return out


OSM_SKIP = re.compile(r"free library|tiny library|sharing library|kitchen", re.I)


def add_from_osm(
    gdf: gpd.GeoDataFrame, layer: str, osm: gpd.GeoDataFrame | None
) -> tuple[gpd.GeoDataFrame, list]:
    """Add amenities in the core towns that the listings miss. Returns the layer and a review list.

    Points imported from the GNIS gazetteer are listed but not drawn: many mark places that closed long ago.
    """
    if osm is None or layer in ("poi_food", "poi_dairy_queen", "poi_shopping"):
        return gdf, []
    shown, added, review = gdf.to_crs(METRIC), [], []
    for o in osm[osm["town"].isin(CORE_TOWNS)].itertuples():
        if not any(o.tags.get(k) in v for k, v in OSM_KINDS[layer].items()) or OSM_SKIP.search(o.name):
            continue
        gaps = shown.distance(o.geometry)
        if any(similar(o.name, n) >= 70 for n in shown.loc[gaps < 200, "name"]):
            continue
        if any(k.startswith("gnis") for k in o.tags):
            reason = "left out: imported from an old gazetteer"
        elif (gaps < 60).any() or any(o.geometry.distance(x["geometry"]) < 60 for x in added):
            reason = f"left out: probably the same as {shown.loc[gaps.idxmin(), 'name']}"
        else:
            reason = "added from OpenStreetMap"
            street = f"{o.tags.get('addr:housenumber', '')} {o.tags.get('addr:street', '')}".strip()
            faith = o.tags.get("religion", "")
            added.append(
                {
                    "name": o.name,
                    "address": street,
                    "town": o.town,
                    "geometry": o.geometry,
                    "source": "OpenStreetMap via Overpass",
                    "source_url": overture.osm_url(o.osm),
                    "confidence": "medium",
                    "notes": "Mapped in OpenStreetMap only; not in the business listings",
                    "taxonomy": {"jewish": "jewish", "christian": "christian"}.get(faith, "place_of_worship"),
                }
            )
        review.append({"layer": layer, "name": o.name, "town": o.town, "osm": o.osm, "result": reason})
    if added:
        extra = gpd.GeoDataFrame(added, crs=METRIC).to_crs(CRS)
        gdf = gpd.GeoDataFrame(pd.concat([gdf, extra], ignore_index=True), crs=CRS)
    return gdf, review


def symbol(taxonomy: str) -> str:
    """Map symbol from the listing's own category; names mislead ("I Am Temple" is a church)."""
    if taxonomy.startswith("jewish"):
        return "star_of_david"
    return "other" if taxonomy.split("_")[0] in ("buddhist", "muslim", "hindu", "sikh", "place") else "cross"


def poi_layers(town_layer, **opts) -> tuple[dict[str, gpd.GeoDataFrame], pd.DataFrame | None]:
    rules = load("pois")
    places, got = load_places(town_layer, **opts)
    book, census = AddressBook(**opts), census_points(**opts)
    osm, review = osm_amenities(town_layer, **opts), []
    layers = {}
    for layer, rule in rules["layers"].items():
        found = dedupe(select(places, rule, rules["defaults"]["min_confidence"]))
        found = confirm_with_osm(check_addresses(found, book, census, of_kind(osm, layer)), layer, osm)
        # Moving to address points can stack two listings of one place, so dedupe again, tightly.
        found = dedupe(found, radius=30)
        if "one_per_m" in rule:
            found = thin(found, rule["one_per_m"])
        found, listed = add_from_osm(found, layer, osm)
        review += listed
        if layer == "poi_gas":
            found = flag_brands(found, osm)
        if layer == "poi_worship":
            found["symbol"] = found["taxonomy"].map(symbol)
        layers[layer] = stamp(
            found.drop(
                columns=["basic_category", "address_key", "shared_address", "postcode", "osm_agrees"],
                errors="ignore",
            ),
            layer,
            source="Overture Maps places",
            source_url="https://docs.overturemaps.org/guides/places/",
            retrieved_at=got.retrieved_at,
        )
    for layer, extra in named(places, book, **opts).items():
        both = [layers[layer], extra] if layer in layers else [extra]
        layers[layer] = stamp(
            gpd.GeoDataFrame(pd.concat(both, ignore_index=True), crs=CRS).drop(columns="feature_id"),
            layer,
            source="",
            source_url="",
            retrieved_at="",
        )
    return layers, pd.DataFrame(review)


def census_gap(spec: dict, point: shapely.Point, **opts) -> int | None:
    """Metres between our address point (metric CRS) and the Census geocoder's, which interpolates along the street."""
    address = f"{spec['address']}, {spec['town']}, NJ {spec['postcode']}"
    try:
        found = remote.census_point(remote.census_geocode(address, slug(spec["name"]), **opts))
    except SourceUnavailable:
        return None
    return (
        None
        if found is None
        else round(gpd.GeoSeries([found], crs=CRS).to_crs(METRIC).iloc[0].distance(point))
    )


def slug(name: str) -> str:
    return name.lower().replace(" ", "_").replace("$", "s")


def named(places: gpd.GeoDataFrame, book: AddressBook, **opts) -> dict[str, gpd.GeoDataFrame]:
    """Places listed one by one in pois.yaml, by layer. A missing address is left out, never guessed."""
    metric = places.to_crs(METRIC)
    rows = []
    for spec in load("pois")["named_places"]:
        point = book.lookup(spec["number"], spec["street"], spec["postcode"])
        if point is None:
            continue
        said = spec.get("said_by", "the project brief")
        hits = (
            metric[metric["name"].str.contains(spec["place_regex"], case=False)]
            if "place_regex" in spec
            else metric[:0]
        )
        gap = round(hits.distance(point).min()) if len(hits) else None
        agrees = gap is not None and gap <= (CAMPUS_M if spec.get("campus") else FAR_M)
        census = census_gap(spec, point, **opts)
        checked = "" if census is None else f" The Census geocoder puts the address {census} m away."
        rows.append(
            {
                "layer": spec.get("layer", "poi_named"),
                "name": spec["name"],
                "address": spec["address"],
                "town": spec["town"],
                "geometry": point,
                "confidence": "high" if agrees else "medium",
                "address_offset_m": gap,
                "census_offset_m": census,
                "notes": (
                    f"Address point, and a business listing {gap} m away agrees."
                    if agrees
                    else f"Address point is confirmed. That it is there comes from {said} only."
                )
                + checked,
            }
        )
    gdf = gpd.GeoDataFrame(rows, crs=METRIC).to_crs(CRS)
    return {
        layer: stamp(
            found.drop(columns="layer"),
            layer,
            source="National Address Database (US DOT) via Overture addresses",
            source_url="https://www.transportation.gov/gis/national-address-database",
            retrieved_at=book.got.retrieved_at,
        )
        for layer, found in gdf.groupby("layer")
    }
