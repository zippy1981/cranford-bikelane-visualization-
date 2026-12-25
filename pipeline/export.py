"""Export commands: `uv run export data` and `uv run export poster`."""

import argparse
import shutil

from pipeline.config import EXPORTS
from pipeline.provenance import LAYER_INFO, read, to_geojson


def data() -> None:
    """One GeoJSON and one CSV per layer, each feature with its provenance, plus a zip of the lot."""
    out = EXPORTS / "layers"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    for name in LAYER_INFO:
        gdf = read(name)
        (out / f"{name}.geojson").write_text(to_geojson(gdf))
        table = gdf.drop(columns="geometry")
        if len(gdf) and (gdf.geom_type == "Point").all():
            table = table.assign(lon=gdf.geometry.x.round(6), lat=gdf.geometry.y.round(6))
        else:
            table = table.assign(wkt=gdf.geometry.to_wkt(rounding_precision=6))
        table.to_csv(out / f"{name}.csv", index=False)
        print(f"  {name:22} {len(gdf):6}")
    archive = shutil.make_archive(str(EXPORTS / "cranford-bike-map-data"), "zip", out)
    print(f"Wrote {out} and {archive}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="export", description=__doc__)
    parser.add_argument("what", choices=["data", "poster"])
    args = parser.parse_args(argv)
    if args.what == "data":
        data()
    else:
        from pipeline.poster import render

        print(f"Wrote {render(EXPORTS / 'cranford-bike-map-24x36.png')}")
