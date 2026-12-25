"""NJ Office of GIS basemaps (maps.nj.gov).

The NJGIS caches use their own tile origin and 512 px tiles, so their /tile addresses do not line up with the
z/x/y grid that web maps use. The app therefore gives Leaflet its own tile address, and redirects the browser to
the matching NJGIS image request. The image always comes straight from NJGIS; nothing is copied or proxied.
"""

import math

from flask import Blueprint, abort, redirect

ROOT_URL = "https://maps.nj.gov/arcgis/rest/services/Basemap"
SERVICES = {
    "light": ("Light gray", "LtGray_NJ_WM"),
    "color": ("Color", "Color_NJ_WM"),
    "aerial": ("Aerial photo 2020", "Orthos_Natural_2020_NJ_WM"),
}
ATTRIBUTION = '<a href="https://www.nj.gov/njgin/edata/maps/">NJ Office of GIS</a>'
HALF = math.pi * 6378137  # half the width of the Web Mercator world, in metres

blueprint = Blueprint("basemap", __name__)


def tile_bounds(z: int, x: int, y: int) -> tuple[float, float, float, float]:
    """Web Mercator bounds (west, south, east, north) of a standard z/x/y tile."""
    size = 2 * HALF / 2**z
    return (-HALF + x * size, HALF - (y + 1) * size, -HALF + (x + 1) * size, HALF - y * size)


def image_url(service: str, z: int, x: int, y: int, pixels: int = 256) -> str:
    box = ",".join(f"{v:.3f}" for v in tile_bounds(z, x, y))
    return (
        f"{ROOT_URL}/{service}/MapServer/export?bbox={box}&bboxSR=3857&imageSR=3857&size={pixels},{pixels}"
        "&format=png&transparent=false&f=image"
    )


@blueprint.get("/basemap/<style>/<int:z>/<int:x>/<int:y>")
def tile(style: str, z: int, x: int, y: int):
    if style not in SERVICES or not 7 <= z <= 20 or not (0 <= x < 2**z and 0 <= y < 2**z):
        abort(404)
    response = redirect(image_url(SERVICES[style][1], z, x, y, 512))
    response.headers["Cache-Control"] = "public, max-age=604800"
    return response
