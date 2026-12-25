"""24 x 36 inch, 300 DPI poster with a full legend and no public transit: `uv run export poster`."""

import itertools
import textwrap
from datetime import date
from functools import lru_cache
from pathlib import Path
from xml.etree import ElementTree

import geopandas as gpd
import matplotlib

matplotlib.use("Agg")

import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import numpy as np
import shapely
import shapely.affinity
from matplotlib.collections import LineCollection, PatchCollection
from matplotlib.lines import Line2D
from matplotlib.patches import PathPatch, Rectangle
from matplotlib.path import Path as MplPath
from matplotlib.transforms import Affine2D
from svgpath2mpl import parse_path

from pipeline.config import BOUNDS, CRS, METRIC, ROOT
from pipeline.provenance import read

WIDTH, HEIGHT, DPI = 24, 36, 300
ICON_DIR = ROOT / "app" / "assets" / "icons"
COLORS = {
    "county": "#257de0",
    "town": "#006b12",
    "state": "#444444",
    "proposed": "#ff8c1a",
    "existing": "#d6267a",
}
STREET_WIDTH = {"motorway": 3.4, "trunk": 3.0, "primary": 2.4, "secondary": 2.0, "tertiary": 1.5}
HALO = [pe.withStroke(linewidth=4, foreground="white")]

PLACES = [
    ("poi_schools", "school", "School"),
    ("poi_worship", "cross", "Church"),
    ("poi_municipal", "municipal", "Municipal building"),
    ("poi_pools", "pool", "Pool"),
    ("poi_gas", "gas", "Gas station"),
    ("poi_shopping", "shopping", "Shopping center"),
    ("poi_bike_shops", "bike_shop", "Bike shop"),
    ("poi_dairy_queen", "dairy_queen", "Dairy Queen"),
    ("poi_named", "named", "Son Rise, Town Hardware, Card$mart".replace("$", r"\$")),
    ("poi_local", "local", "Other local place"),
]
WORSHIP = {"cross": "cross", "star_of_david": "star_of_david", "other": "worship"}


def request_width(requests: int) -> float:
    return 4 + 0.62 * requests


@lru_cache
def icon_parts(name: str) -> list[tuple[MplPath, str, str, float]]:
    """(path, fill, stroke, stroke width) for each path of an app icon, y pointing up, centred on 0, 16 units wide."""
    parts = []
    for el in ElementTree.parse(ICON_DIR / f"{name}.svg").getroot():
        path = parse_path(el.get("d")).transformed(Affine2D().translate(-8, -8).scale(1, -1))
        parts.append(
            (path, el.get("fill", "none"), el.get("stroke", "none"), float(el.get("stroke-width", 0)))
        )
    return parts


def draw_icon(
    ax, name: str, x: float, y: float, inches: float, box: bool = True, z: float = 30, rotate: float = 0
) -> None:
    """Draw an icon at data coordinates with a fixed size on paper."""
    unit = inches * DPI / 16 if ax.figure.dpi == DPI else inches * ax.figure.dpi / 16
    place = Affine2D().rotate_deg(-rotate).scale(unit * (0.68 if box else 1)) + _Anchor(ax, x, y)
    if box:
        frame = Rectangle((-8, -8), 16, 16, facecolor="white", edgecolor="#333333", linewidth=1.1, zorder=z)
        frame.set_transform(Affine2D().scale(unit) + _Anchor(ax, x, y))
        ax.add_patch(frame)
        frame.set_clip_on(True)
    for path, fill, stroke, width in icon_parts(name):
        patch = PathPatch(
            path,
            facecolor=fill,
            edgecolor=stroke,
            zorder=z + 0.1,
            capstyle="round",
            joinstyle="round",
            linewidth=width * inches * 72 / 16 * (0.68 if box else 1),
        )
        patch.set_transform(place)
        ax.add_patch(patch)


def _Anchor(ax, x: float, y: float):
    px, py = ax.transData.transform((x, y))
    return Affine2D().translate(px, py)


def lines(ax, gdf, z: float, **style) -> None:
    parts = shapely.get_parts(gdf.geometry.values)
    ax.add_collection(LineCollection([np.asarray(p.coords) for p in parts], zorder=z, **style))


def areas(ax, gdf, z: float, **style) -> None:
    patches = []
    for poly in shapely.get_parts(gdf.geometry.values):
        rings = [np.asarray(poly.exterior.coords), *(np.asarray(r.coords) for r in poly.interiors)]
        codes = np.concatenate(
            [[MplPath.MOVETO, *[MplPath.LINETO] * (len(r) - 2), MplPath.CLOSEPOLY] for r in rings]
        )
        patches.append(PathPatch(MplPath(np.concatenate(rings), codes)))
    ax.add_collection(PatchCollection(patches, zorder=z, **style))


class Labels:
    """Places text so that no two labels overlap, most important first."""

    def __init__(self, ax):
        self.ax, self.taken = ax, []
        west, east = ax.get_xlim()
        self.metres_per_point = (east - west) / (ax.get_position().width * WIDTH * 72)

    def fits(self, x: float, y: float, text: str, size: float, angle: float = 0) -> bool:
        rows = text.split("\n")
        w = max(map(len, rows)) * size * 0.7 * self.metres_per_point / 2
        h = len(rows) * size * 1.25 * self.metres_per_point / 2
        box = shapely.affinity.rotate(shapely.box(x - w, y - h, x + w, y + h), angle)
        frame = shapely.box(
            self.ax.get_xlim()[0], self.ax.get_ylim()[0], self.ax.get_xlim()[1], self.ax.get_ylim()[1]
        )
        if not frame.contains(box) or any(box.intersects(other) for other in self.taken):
            return False
        self.taken.append(box)
        return True

    def road(
        self,
        geometry,
        text: str,
        size: float,
        color: str = "black",
        required: bool = True,
        beside: bool = False,
    ) -> None:
        """Along the road's longest piece at the first free spot; a required label may also sit beside the road."""
        line = max(shapely.get_parts(geometry), key=lambda p: p.length)
        sizes = (size, size * 0.72) if required else (size,)
        sides = (1, -1, 2, -2, 0) if beside else (0, 1, -1, 2, -2) if required else (0,)
        spots = (0.5, 0.4, 0.6, 0.3, 0.7, 0.2, 0.8, 0.1, 0.9)
        for side, points, share in itertools.product(sides, sizes, spots):
            mid = line.length * share
            a = line.interpolate(max(mid - 200, 0))
            b = line.interpolate(min(mid + 200, line.length))
            angle = np.degrees(np.arctan2(b.y - a.y, b.x - a.x))
            angle = angle - 180 if angle > 90 else angle + 180 if angle < -90 else angle
            at, step = line.interpolate(mid), side * points * 1.5 * self.metres_per_point
            x = at.x - step * np.sin(np.radians(angle))
            y = at.y + step * np.cos(np.radians(angle))
            if self.fits(x, y, text, points, angle):
                style = {
                    "fontsize": points,
                    "color": color,
                    "weight": "bold",
                    "path_effects": HALO,
                    "zorder": 40,
                }
                self.ax.text(
                    x, y, text, rotation=angle, rotation_mode="anchor", ha="center", va="center", **style
                )
                return

    def beside(self, at, text: str, size: float, keep_clear, optional: bool = False) -> None:
        """Right or left of a marker: the side that hides less of the bike lines.

        An optional label is left out when both sides would cover another label.
        """
        half = len(text) * size * 0.35 * self.metres_per_point
        gap = 13 * self.metres_per_point

        def hidden(side):
            x = at.x + side * (gap + half)
            return (
                shapely.box(x - half, at.y - gap / 2, x + half, at.y + gap / 2)
                .intersection(keep_clear)
                .length
            )

        def crowded(side):
            x = at.x + side * (gap + half)
            box = shapely.box(x - half, at.y - gap, x + half, at.y + gap)
            return any(box.intersects(t) for t in self.taken)

        sides = [s for s in (1, -1) if not (optional and crowded(s))]
        if not sides:
            return
        side = min(sides, key=hidden)
        x = at.x + side * (gap + half)
        self.taken.append(shapely.box(x - half, at.y - gap, x + half, at.y + gap))
        style = {"fontsize": size, "weight": "bold", "path_effects": HALO, "zorder": 45}
        self.ax.text(at.x + side * gap, at.y, text, ha="left" if side > 0 else "right", va="center", **style)

    def area(self, geometry, text: str, size: float, **style) -> None:
        """Inside a town or park, as close to its middle as there is room."""
        middle = shapely.Point(shapely.maximum_inscribed_circle(geometry).coords[0])
        west, south, east, north = geometry.bounds
        grid = shapely.points(
            *(g.ravel() for g in np.meshgrid(np.linspace(west, east, 25), np.linspace(south, north, 25)))
        )
        grid = grid[shapely.contains(geometry, grid)]
        for at in [middle, *grid[np.argsort(shapely.distance(grid, middle))]]:
            if self.fits(at.x, at.y, text, size):
                self.ax.text(at.x, at.y, text, fontsize=size, ha="center", va="center", zorder=39, **style)
                return


def render(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    plt.rcParams.update({"font.family": "DejaVu Sans"})
    fig = plt.figure(figsize=(WIDTH, HEIGHT), dpi=DPI, facecolor="white")
    fig.text(0.04, 0.971, "Cranford bike lane map", fontsize=62, weight="bold", va="center")
    fig.text(
        0.04,
        0.948,
        "Roads 32 residents asked for, existing bike routes and proposed connections",
        fontsize=27,
        va="center",
        color="#333333",
    )

    frame = shapely.box(*BOUNDS)
    west, south, east, north = gpd.GeoSeries([frame], crs=CRS).to_crs(METRIC).total_bounds
    inset = 110  # the UTM grid is slightly turned, so trim the thin wedges at the edges
    west, south, east, north = west + inset, south + inset, east - inset, north - inset
    map_width = 0.92
    map_height = map_width * WIDTH * (north - south) / (east - west) / HEIGHT
    ax = fig.add_axes((0.04, 0.932 - map_height, map_width, map_height))
    ax.set_xlim(west, east)
    ax.set_ylim(south, north)
    ax.set_xticks([])
    ax.set_yticks([])
    for spine in ax.spines.values():
        spine.set_linewidth(2.5)
    draw_map(ax)
    legend(fig, 0.932 - map_height - 0.012)

    partial = path.with_suffix(".part.png")
    fig.savefig(partial, dpi=DPI, pil_kwargs={"compress_level": 4})
    plt.close(fig)
    partial.replace(path)
    return path


def draw_map(ax) -> None:
    layer = {
        n: read(n).to_crs(METRIC)
        for n in (
            "parks",
            "towns",
            "streets",
            "rail",
            "survey_routes",
            "bike_facilities",
            "walnut_extension",
            "rail_trails_proposed",
            "wadsworth_path",
            "edge_arrows",
            "ss4a_corridors",
            "cyclist_fatalities",
            *(p[0] for p in PLACES),
        )
    }
    parks = layer["parks"]
    areas(ax, parks[~parks["county_park"]], 1, facecolor="#cfe8c6", edgecolor="none")
    areas(ax, parks[parks["county_park"]], 1.1, facecolor="#86ba7e", edgecolor="none")
    lines(ax, layer["ss4a_corridors"], 2, color="#ffe066", linewidth=30, alpha=0.75, capstyle="butt")
    town_lines = layer["towns"].set_geometry(layer["towns"].boundary)
    lines(ax, town_lines, 6, color="#5a4a78", linewidth=2.6, linestyle=(0, (6, 4)))
    for kind, group in layer["streets"].groupby("class"):
        lines(ax, group, 4, color="black", linewidth=STREET_WIDTH.get(kind, 0.85), capstyle="round")
    rail = layer["rail"]
    lines(ax, rail[rail["status"] == "active"], 5, color="#555555", linewidth=1.8, linestyle=(0, (5, 2)))
    lines(ax, rail[rail["status"] != "active"], 5, color="#8d6e63", linewidth=1.8, linestyle=(0, (1, 2.5)))
    for r in layer["survey_routes"].sort_values("requests", ascending=False).itertuples():
        parts = [np.asarray(p.coords) for p in shapely.get_parts(r.geometry)]
        ax.add_collection(
            LineCollection(
                parts,
                color=COLORS[r.owner],
                linewidth=request_width(r.requests),
                alpha=0.88,
                capstyle="round",
                zorder=10,
            )
        )
    facilities = layer["bike_facilities"]
    lines(ax, facilities, 12, color="white", linewidth=6)
    lines(ax, facilities, 12.1, color=COLORS["existing"], linewidth=4)
    lines(
        ax,
        layer["rail_trails_proposed"],
        13,
        color=COLORS["proposed"],
        linewidth=8,
        linestyle=(0, (0.1, 1.9)),
        capstyle="round",
    )
    lines(
        ax,
        layer["walnut_extension"],
        13,
        color=COLORS["proposed"],
        linewidth=10,
        linestyle=(0, (2.2, 1.2)),
        capstyle="butt",
    )
    path = layer["wadsworth_path"]
    lines(ax, path[path["kind"] == "path"], 12.2, color=COLORS["existing"], linewidth=5)

    labels = Labels(ax)
    for name, icon, _ in PLACES:
        for p in layer[name].itertuples():
            draw_icon(
                ax,
                WORSHIP[p.symbol] if name == "poi_worship" else icon,
                p.geometry.x,
                p.geometry.y,
                0.24 if name in ("poi_named", "poi_local", "poi_dairy_queen", "poi_bike_shops") else 0.17,
            )
    for p in path[path["kind"] == "bollard"].itertuples():
        draw_icon(ax, "bollard", p.geometry.x, p.geometry.y, 0.26)
    for p in layer["cyclist_fatalities"].itertuples():
        draw_icon(ax, "fatality", p.geometry.x, p.geometry.y, 0.3, box=False)
    for p in layer["edge_arrows"].itertuples():
        draw_icon(ax, "arrow", p.geometry.x, p.geometry.y, 0.42, box=False, rotate=p.bearing, z=41)
        ax.annotate(
            textwrap.fill(p.name, 26),
            (p.geometry.x, p.geometry.y),
            xytext=(-24, 0),
            textcoords="offset points",
            ha="right",
            va="center",
            fontsize=15,
            weight="bold",
            color="#8a4500",
            path_effects=HALO,
            zorder=42,
        )
        text = textwrap.fill(p.name, 26)
        width = max(map(len, text.split("\n"))) * 15 * 0.35 * labels.metres_per_point
        labels.fits(p.geometry.x - 24 * labels.metres_per_point - width, p.geometry.y, text, 15)

    routes = layer["survey_routes"].sort_values("requests", ascending=False)
    for r in routes.itertuples():
        labels.road(r.geometry, r.name, 15)
    for r in layer["walnut_extension"].itertuples():
        labels.road(r.geometry, "Broadway (proposed)", 10, "#8a4500", beside=True)
    for r in layer["rail_trails_proposed"].itertuples():
        labels.road(r.geometry, f"{r.name.split(' (')[0]} (approximate)", 16, "#8a4500", beside=True)
    lines_to_keep_clear = shapely.union_all(
        [g for n in ("survey_routes", "walnut_extension", "rail_trails_proposed") for g in layer[n].geometry]
    )
    for p in [*layer["poi_named"].itertuples(), *layer["poi_local"].itertuples()]:
        minor = p.layer == "poi_local"
        labels.beside(p.geometry, p.name.replace("$", r"\$"), 13, lines_to_keep_clear, optional=minor)
    frame = shapely.box(ax.get_xlim()[0], ax.get_ylim()[0], ax.get_xlim()[1], ax.get_ylim()[1])
    for t in layer["towns"].sort_values("core", ascending=False).itertuples():
        visible = max(shapely.get_parts(t.geometry.intersection(frame)), key=lambda p: p.area)
        labels.area(
            visible,
            t.name.upper(),
            26 if t.core else 19,
            weight="bold",
            color="#4a3b69",
            path_effects=[pe.withStroke(linewidth=6, foreground="white")],
        )
    for p in parks[parks["county_park"] & (parks.area > 60_000)].itertuples():
        biggest = max(shapely.get_parts(p.geometry), key=lambda g: g.area)
        labels.area(
            biggest,
            textwrap.fill(p.name.split(" (")[0], 14),
            12,
            style="italic",
            color="#1f4d1a",
            path_effects=HALO,
        )
    streets = layer["streets"]
    surveyed = (
        {name for names in routes["osm_names"] for name in names.split("; ")}
        if "osm_names" in routes
        else set()
    )
    major = streets[
        streets["class"].isin(["primary", "secondary", "tertiary"])
        & (streets["name"] != "")
        & streets["core"]
    ]
    major = major[major["name"] != "Broadway"]  # already labelled as a proposal
    major = major[~(major["name"].isin(surveyed) & (major["town"] == "Cranford"))]
    major = major.dissolve("name").assign(length=lambda d: d.length).sort_values("length", ascending=False)
    for name, r in major.iterrows():
        if max(p.length for p in shapely.get_parts(r.geometry)) > 900:
            labels.road(
                r.geometry,
                name.replace("Avenue", "Ave").replace("Road", "Rd").replace("Street", "St"),
                10.5,
                required=False,
            )


def legend(fig, top: float) -> None:
    ax = fig.add_axes((0.04, 0.02, 0.92, top - 0.02))
    ax.set_xlim(0, 100)
    ax.set_ylim(0, 100)
    ax.axis("off")
    size, head = 19, 24

    def heading(x, y, text):
        ax.text(x, y, text, fontsize=head, weight="bold", va="center")

    def line_row(x, y, text, **style):
        ax.add_line(
            Line2D(
                [x, x + 6],
                [y, y],
                solid_capstyle=style.pop("cap", "butt"),
                dash_capstyle=style.pop("dash", "butt"),
                **style,
            )
        )
        ax.text(x + 7.2, y, text, fontsize=size, va="center")

    routes = read("survey_routes").sort_values("requests", ascending=False)
    total = int(routes["respondents"].iloc[0])
    heading(0, 97, f"Roads requested (out of {total} responses)")
    for i, r in enumerate(routes.itertuples()):
        y = 90 - i * 7.6
        line_row(
            0,
            y,
            f"{r.name}: {r.requests}",
            color=COLORS[r.owner],
            linewidth=request_width(r.requests),
            cap="round",
        )
        ax.text(26, y, r.route or "", fontsize=size - 3, va="center", color="#555555")
    ax.text(
        0,
        4,
        "Blue: county road.  Green: town road.  Owner: NJDOT.",
        fontsize=size - 3,
        va="center",
        color="#333333",
    )

    x = 35
    heading(x, 97, "Bike routes and proposals")
    line_row(x, 89, "Existing bike path or lane", color=COLORS["existing"], linewidth=5)
    line_row(
        x,
        80,
        "Proposed Walnut Ave extension",
        color=COLORS["proposed"],
        linewidth=11,
        linestyle=(0, (2.2, 1.2)),
    )
    line_row(
        x,
        71,
        "Proposed rail trail (approximate)",
        color=COLORS["proposed"],
        linewidth=8,
        linestyle=(0, (0.1, 1.9)),
        dash="round",
    )
    line_row(x, 62, "County Safe Streets focus corridor", color="#ffe066", linewidth=24)
    draw_icon(ax, "bollard", x + 3, 53, 0.3)
    ax.text(x + 7.2, 53, "Proposed yellow bollards", fontsize=size, va="center")
    heading(x, 42, "Base map")
    line_row(x, 34, "Street", color="black", linewidth=2.4)
    line_row(x, 26, "Town border", color="#5a4a78", linewidth=2.6, linestyle=(0, (6, 4)))
    line_row(x, 18, "Railroad track in use", color="#555555", linewidth=2.4, linestyle=(0, (5, 2)))
    line_row(x, 10, "Disused or abandoned track", color="#8d6e63", linewidth=2.4, linestyle=(0, (1, 2.5)))
    for y, color, text in ((2, "#cfe8c6", "Park"),):
        ax.add_patch(Rectangle((x, y - 2.2), 6, 4.4, facecolor=color))
        ax.text(x + 7.2, y, text, fontsize=size, va="center")
    ax.add_patch(Rectangle((x + 14, -0.2), 6, 4.4, facecolor="#86ba7e"))
    ax.text(x + 21.2, 2, "County park", fontsize=size, va="center")

    x = 70
    heading(x, 97, "Places")
    entries = [(i, t) for _, i, t in PLACES]
    entries[2:2] = [("star_of_david", "Temple"), ("worship", "Other place of worship")]
    if len(read("cyclist_fatalities")):
        entries.append(("fatality", "Cyclist killed"))
    step = 72.6 / (len(entries) - 1)  # ends above the credits
    for i, (icon, text) in enumerate(entries):
        y = 90 - i * step
        draw_icon(ax, icon, x + 1.2, y, 0.3)
        ax.text(x + 3.6, y, text, fontsize=size, va="center")
    credit = (
        "Streets, parks, rail: © OpenStreetMap contributors (ODbL), Overture Maps. Places: Overture Maps. Road owners: NJDOT. County parks: NJDEP. Addresses: US DOT "
        f"National Address Database. Proposed routes are approximate. Printed {date.today():%B %-d, %Y}."
    )
    ax.text(x, 7, textwrap.fill(credit, 62), fontsize=12.5, va="center", color="#444444", linespacing=1.35)
