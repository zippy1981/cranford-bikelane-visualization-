import gzip
import json
import math

import pytest

from app import basemap, data
from app.server import COOKIE, create_app


@pytest.fixture
def client(store):
    return create_app(store).server.test_client()


def callback(client, output, inputs, state=(), changed=None):
    return client.post(
        "/_dash-update-component",
        json={
            "output": output,
            "outputs": [],
            "inputs": inputs,
            "state": list(state),
            "changedPropIds": changed or [],
        },
    )


def test_page_sets_an_anonymous_cookie(client):
    response = client.get("/")
    assert response.status_code == 200
    header = response.headers["Set-Cookie"]
    assert header.startswith(COOKIE) and "HttpOnly" in header and "SameSite=Lax" in header


def test_layers_are_served(client):
    response = client.get("/layers/survey_routes.geojson")
    assert response.headers["Content-Encoding"] == "gzip"
    features = json.loads(gzip.decompress(response.data))["features"]
    assert len(features) == 11
    assert {"source", "source_url", "retrieved_at", "confidence", "notes"} <= set(features[0]["properties"])


@pytest.mark.parametrize("path", ["/layers/nope.geojson", "/basemap/light/3/1/1", "/basemap/x/14/1/1"])
def test_unknown_files_are_404(client, path):
    assert client.get(path).status_code == 404


def test_only_known_layers_can_be_read():
    assert data.gzipped("../layers") is None and data.gzipped("../../fetch_log") is None


def test_whole_street_network_stays_small(client):
    assert len(client.get("/layers/streets.geojson").data) < 1_000_000


def test_basemap_redirects_to_njgis(client):
    response = client.get("/basemap/light/14/4811/6165")
    assert response.status_code == 302
    assert response.headers["Location"].startswith(
        "https://maps.nj.gov/arcgis/rest/services/Basemap/LtGray_NJ_WM/"
    )


def test_tile_bounds_cover_cranford():
    lon, lat, z = -74.3036, 40.6564, 14
    x = int((lon + 180) / 360 * 2**z)
    y = int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * 2**z)
    west, south, east, north = basemap.tile_bounds(z, x, y)
    px, py = math.radians(lon) * 6378137, math.asinh(math.tan(math.radians(lat))) * 6378137
    assert west <= px <= east and south <= py <= north
    assert basemap.tile_bounds(0, 0, 0) == pytest.approx(
        (-basemap.HALF, -basemap.HALF, basemap.HALF, basemap.HALF)
    )


def test_highlight_brings_both_halves_and_stays_local():
    assert data.same_road(["Michigan Avenue"]) == ["Michigan Avenue", "North Michigan Avenue"]
    (south, west), (north, east) = data.road_bounds(["Michigan Avenue"])
    assert north - south < 0.05 and east - west < 0.05
    assert data.road_bounds(["No Such Street"]) is None
