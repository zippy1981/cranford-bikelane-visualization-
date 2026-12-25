"""Compare the old hand-built map (inputs/) with the new layers: what moved, appeared or vanished."""

import re

import geopandas as gpd
import pandas as pd
import shapely

from pipeline.config import AREA, CHECKS, CORE_TOWNS, CRS, DOCS, INPUTS, METRIC
from pipeline.layers.places import _different_service, similar
from pipeline.layers.streets import normalise, with_town
from pipeline.provenance import LAYER_INFO, read

OLD_MAP = INPUTS / "cranford_bike_map_data.geojson"
OLD_POIS = INPUTS / "cranford_pois.csv"
OLD_ROUTES = INPUTS / "cranford_routes.csv"
OLD_PARKS = INPUTS / "cranford_parks.csv"
MOVED_M = 50
SEARCH_M = 1000  # a place further away than this is another branch, not the same one moved
ON_LINE_M = 40  # hand-traced lines wander about this much
NAME_FIELDS = ["name", "title", "label", "road", "route", "Name"]
KIND_FIELDS = ["layer", "category", "type", "kind", "class"]
# Old crash records may carry a person's name. It is never written to any output.
PERSON = re.compile(r"fatal|crash|killed|victim|memorial|ghost.?bike|cyclist death", re.I)
WITHHELD = "(crash record, name withheld)"
ORDINALS = {"First": "1st", "Second": "2nd", "Third": "3rd"}
GONE = "not in new data"


def _first(row, fields) -> str:
    return next((str(row[f]) for f in fields if f in row and pd.notna(row[f]) and str(row[f]).strip()), "")


def load_old() -> gpd.GeoDataFrame | None:
    frames = []
    if OLD_MAP.exists():
        frames.append(gpd.read_file(OLD_MAP).to_crs(CRS))
    if OLD_POIS.exists():
        table = pd.read_csv(OLD_POIS)
        cols = {c.lower(): c for c in table.columns}
        lat = next((cols[c] for c in ("lat", "latitude", "y") if c in cols), None)
        lon = next((cols[c] for c in ("lon", "lng", "long", "longitude", "x") if c in cols), None)
        if lat and lon:
            points = gpd.points_from_xy(table[lon], table[lat])
            frames.append(gpd.GeoDataFrame(table.assign(layer="poi"), geometry=points, crs=CRS))
    # These two tables are compared by name; the shapes are in the GeoJSON.
    for file, kind in ((OLD_ROUTES, "route"), (OLD_PARKS, "park")):
        if file.exists():
            table = pd.read_csv(file)
            frames.append(gpd.GeoDataFrame(table.assign(kind=kind), geometry=[None] * len(table), crs=CRS))
    if not frames:
        return None
    old = gpd.GeoDataFrame(pd.concat(frames, ignore_index=True), crs=CRS)
    old["old_name"] = [_first(r, NAME_FIELDS) for _, r in old.iterrows()]
    old["old_kind"] = [_first(r, KIND_FIELDS) for _, r in old.iterrows()]
    old["gas"] = [r.get("category_code") == "fuel" for _, r in old.iterrows()]
    person = [_is_crash(r) for _, r in old.drop(columns="geometry").iterrows()]
    old.loc[person, ["old_name", "old_kind"]] = [WITHHELD, "fatality"]
    old = old[old["old_name"] != ""][["old_name", "old_kind", "gas", "geometry"]]
    # The tables repeat the GeoJSON. Two branches of one shop share a name but not a place, so both stay.
    drawn = old[old.geometry.notna()]
    spot = [(round(p.x, 5), round(p.y, 5)) for p in drawn.geometry.representative_point()]
    drawn = drawn[~pd.DataFrame({"n": drawn["old_name"].values, "at": spot}).duplicated().values]
    named = old[old.geometry.isna() & ~old["old_name"].isin(drawn["old_name"])].drop_duplicates("old_name")
    return gpd.GeoDataFrame(pd.concat([drawn, named], ignore_index=True), crs=CRS)


def _is_crash(row) -> bool:
    """Judged by the category when the file has one: "Memorial Park" is a park."""
    kind = " ".join(str(row[f]) for f in (*KIND_FIELDS, "category_code") if f in row and pd.notna(row[f]))
    if PERSON.search(kind):
        return True
    return not kind.strip() and bool(PERSON.search(" ".join(map(str, row.values))))


def compare(old: gpd.GeoDataFrame, new: gpd.GeoDataFrame) -> pd.DataFrame:
    """One row per old feature: matched, moved or gone, with what it was compared by."""
    old, new = old.to_crs(METRIC), new.to_crs(METRIC).reset_index(drop=True)
    new["key"] = new["name"].map(_road_key)
    places = new[new["layer"].str.startswith("poi_") | new["layer"].isin(["train_stations", "parks"])]
    rows = []
    for o in old.itertuples():
        shape = "" if o.geometry is None else o.geometry.geom_type
        if not shape:
            found = _by_name(o, new)
        elif o.old_kind == "fatality":
            found = _nearest(o, new[new["layer"] == "cyclist_fatalities"], any_name=True, reach=2000)
        elif "Line" in shape:
            found = _line(o, new)
        elif "Polygon" in shape:
            found = _area(o, new[new["layer"] == "parks"])
        elif o.gas:
            found = _nearest(o, new[new["layer"] == "poi_gas"], any_name=True, reach=60)
        elif o.old_kind == "park" and new[new["layer"] == "parks"].distance(o.geometry).min() < 1:
            found = _nearest(o, new[new["layer"] == "parks"], any_name=True)
        else:
            found = _nearest(o, places)
        rows.append({"old_name": o.old_name, "old_kind": o.old_kind, **found})
    columns = ["old_name", "old_kind", "result", "new_layer", "new_name", "distance_m", "detail"]
    return pd.DataFrame(rows, columns=columns)


def _by_name(o, new) -> dict:
    hits = new[new["key"] == _road_key(o.old_name)]
    return {"result": "matches", "new_layer": hits["layer"].iloc[0]} if len(hits) else {"result": GONE}


def _nearest(o, new, any_name: bool = False, reach: float = SEARCH_M) -> dict:
    """The closest place with a like name, or with any name for crashes and gas stations, whose brands change."""
    near = new[new.distance(o.geometry) <= reach]
    if not any_name:
        near = near.loc[[i for i, n in near["name"].items() if _alike(o.old_name, n)]]
    if near.empty:
        return {"result": GONE}
    gap = near.distance(o.geometry)
    best = near.loc[gap.idxmin()]
    renamed = o.old_kind != "fatality" and not _alike(o.old_name, best["name"])
    return {
        "result": "moved" if gap.min() > MOVED_M else "matches",
        "new_layer": best["layer"],
        "new_name": best["name"],
        "distance_m": round(gap.min()),
        "detail": f"now {best['name']}" if renamed else "",
    }


def _alike(old: str, new: str) -> bool:
    return similar(_plain(old), _plain(new)) >= 80 and not _different_service(old, new)


def _plain(name: str) -> str:
    name = re.sub(r"\s*\(.*?\)", "", name)
    return re.sub(r"\b(?:the|of|saint|st)\b\.?", "", name, flags=re.I).strip()


def _area(o, parks) -> dict:
    """Parks are compared by ground covered, so a renamed or unnamed one still matches."""
    shared = parks.geometry.intersection(o.geometry).area
    share = shared.sum() / o.geometry.area
    if share < 0.05:
        return {"result": GONE}
    best = parks.loc[shared.idxmax()]
    return {
        "result": "matches" if share >= 0.7 else "moved",
        "new_layer": "parks",
        "new_name": best["name"],
        "detail": f"{min(share, 1):.0%} of the old outline is park in the new data",
    }


def _line(o, new) -> dict:
    """Lines are compared by how much of the old one runs along the same road or route in the new data."""
    if o.old_kind == "bus_route":
        number = re.search(r"\b(\d+)\b", o.old_name)[1]
        layer = new[new["layer"] == "bus_routes"]
        hits = layer[layer["name"].str.contains(rf"\b{number}\b")]
    elif o.old_kind == "rail":
        hits = new[new["layer"] == "rail"]
    else:
        roads = new[new["layer"].isin(["streets", "bike_facilities"])]
        number = re.search(r"\bRoute (\d+)\b", o.old_name)
        by_route = roads["route"].fillna("").str.contains(rf"\b{number[1]}\b") if number else False
        hits = roads[(roads["key"] == _road_key(o.old_name)) | by_route]
        return _road(o, hits, roads)
    if hits.empty:
        return {"result": GONE}
    share = o.geometry.intersection(hits.union_all().buffer(ON_LINE_M)).length / o.geometry.length
    label = "of the old line is within 40 m of the new one"
    return {
        "result": "matches" if share >= 0.9 else "moved",
        "new_layer": hits["layer"].iloc[0],
        "new_name": hits["name"].mode().iloc[0],
        "detail": f"{share:.0%} {label}",
    }


def _road(o, hits, roads) -> dict:
    """A road often changes its name at a town line, so streets of other names under the old line count too."""
    line, zone = o.geometry, hits.union_all().buffer(ON_LINE_M) if len(hits) else shapely.Point()
    share = line.intersection(zone).length / line.length
    rest = line.difference(zone)
    under = roads[(roads["layer"] == "streets") & (roads["name"] != "") & ~roads.index.isin(hits.index)]
    under = under[under.distance(rest) < 25] if not rest.is_empty else under[:0]
    others, covered = [], zone
    for name, piece in under.groupby("name"):
        strip = piece.union_all().buffer(25)
        # Side streets only cross the old line; count the ones that run along it.
        if rest.intersection(strip).length > max(150, 0.05 * line.length):
            others.append(name)
            covered = covered.union(strip)
    total = line.intersection(covered).length / line.length
    if total < 0.05:
        return {"result": GONE}
    detail = f"{total:.0%} of the old line is on the new road"
    if others:
        names = f"{', '.join(others)}"
        detail += f", which is called {names}" if share < 0.05 else f"; part of it is called {names}"
    main = hits if share >= 0.05 else under[under["name"].isin(others)]
    return {
        "result": "matches" if total >= 0.9 else "moved",
        "new_layer": main["layer"].iloc[0],
        "new_name": main["name"].mode().iloc[0],
        "detail": detail,
    }


def _road_key(name: str) -> str:
    """Road name without side, notes or town: "Colfax Ave" equals "West Colfax Avenue"."""
    name = re.sub(r"\s*\(.*?\)|,.*$|\bbike lane\b", "", name or "", flags=re.I)
    words = [ORDINALS.get(w, w) for w in name.split()]
    return " ".join(w for w in normalise(" ".join(words)).split() if w not in {"N", "S", "E", "W"})


def appeared(old: gpd.GeoDataFrame, new: gpd.GeoDataFrame) -> pd.DataFrame:
    """New places near nothing alike on the old map, counted by layer."""
    old, new = old[old.geometry.notna()].to_crs(METRIC), new.to_crs(METRIC)
    counts = []
    for layer in [n for n in LAYER_INFO if n.startswith("poi_") or n == "train_stations"]:
        fresh = 0
        for n in new[new["layer"] == layer].itertuples():
            near = old[old.distance(n.geometry) <= 200]
            fresh += not any(
                o.gas and layer == "poi_gas" or _alike(o.old_name, n.name) for o in near.itertuples()
            )
        counts.append({"layer": layer, "total": (new["layer"] == layer).sum(), "new": fresh})
    return pd.DataFrame(counts)


def run() -> str:
    old = load_old()
    if old is None:
        return "Old map comparison skipped: inputs/cranford_bike_map_data.geojson is not here yet."
    columns = ["layer", "name", "route", "geometry"]
    new = pd.concat([read(n).reindex(columns=columns) for n in LAYER_INFO], ignore_index=True)
    new = gpd.GeoDataFrame(new, crs=CRS)
    table = compare(old, new)
    covered = with_town(old[old.geometry.notna()], read("towns")).reindex(old.index).fillna("")
    lost = table["result"].eq(GONE) & old["old_kind"].isin(["poi"]).values
    for i in table.index[lost & ~covered.isin(["", *CORE_TOWNS]).values]:
        table.loc[i, "detail"] = f"in {covered[i]}, where the new map does not list places"
    table.to_csv(CHECKS / "old_map_diff.csv", index=False)
    (DOCS / "old_map_diff.md").write_text(_page(table.fillna(""), appeared(old, new)))
    counts = table["result"].value_counts()
    summary = ", ".join(f"{n} {k}" for k, n in counts.items())
    return f"Old map comparison: {summary}. See docs/old_map_diff.md"


def _page(table: pd.DataFrame, fresh: pd.DataFrame) -> str:
    lines = [
        "# Old map compared with new data",
        "",
        "Generated by `uv run pipeline diff`. Places match within 50 m, roads and routes when 90% of the old line lies "
        "within 40 m of the new one, and parks when the new parks cover 70% of the old outline.",
        "",
        *[f"- {k}: {v}" for k, v in table["result"].value_counts().items()],
    ]
    for result, title in ((GONE, "Not in the new data"), ("moved", "Moved"), ("matches", "Matches")):
        rows = table[table["result"] == result].sort_values(["old_kind", "old_name"])
        if rows.empty:
            continue
        lines += ["", f"## {title}", "", "| Old feature | Kind | New feature | Distance (m) | Detail |"]
        lines.append("|---|---|---|---|---|")
        for r in rows.itertuples():
            gap = "" if r.distance_m == "" else round(r.distance_m)
            title_ = LAYER_INFO.get(r.new_layer, {}).get("title", "")
            now = f"{r.new_name or 'unnamed'} ({title_})" if title_ else ""
            lines.append(f"| {r.old_name} | {r.old_kind} | {now} | {gap} | {r.detail} |")
    lines += [
        "",
        "## Added since the old map",
        "",
        f"Places in {len(AREA['core_towns'])} towns with nothing alike within 200 m on the old map.",
        "",
        "| Layer | On the new map | Not on the old one |",
        "|---|---|---|",
    ]
    lines += [f"| {LAYER_INFO[r.layer]['title']} | {r.total} | {r.new} |" for r in fresh.itertuples()]
    return "\n".join(lines) + "\n"
