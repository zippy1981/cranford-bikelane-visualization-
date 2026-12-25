"""Download every source into data/raw. A blocked source is reported and skipped, never faked."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from itertools import groupby

from pipeline.cache import SourceUnavailable
from pipeline.config import AREA, load
from pipeline.layers import places, streets
from pipeline.sources import gtfs, overture, remote


def jobs() -> list[tuple[str, object]]:
    sources = load("sources")
    listed = [(f"overture/{k}", partial(overture.fetch, k)) for k in overture.TYPES if k != "building"]
    listed += [(f"gtfs/{m}", partial(gtfs.fetch, m)) for m in gtfs.FEEDS]
    listed += [(f"overpass/{q}", partial(remote.overpass, q)) for q in remote.OVERPASS_QUERIES]
    listed += [(f"tiger/{k}", partial(remote.tiger, k)) for k in ("roads", "cousub")]
    listed += [
        (
            "njdot_roads/roadway",
            partial(remote.arcgis, "njdot_roads", "roadway", sources["njdot_roads"]["url"]),
        ),
        (
            "njdot_crashes/cyclist_deaths",
            partial(
                remote.arcgis,
                "njdot_crashes",
                "cyclist_deaths",
                sources["njdot_crashes"]["url"],
                remote.NJDOT_CYCLIST_DEATHS,
            ),
        ),
        (
            "njdep_openspace/openspace",
            partial(remote.arcgis, "njdep_openspace", "openspace", sources["njdep_openspace"]["url"]),
        ),
    ]
    listed += [(f"fars/{y}", partial(remote.fars, y)) for y in AREA["fars_years"]]
    years = AREA["fars_years"] + AREA["newer_years"]
    listed += [(f"njsp_crashes/{y}", partial(remote.njsp, y)) for y in years]
    listed.append(
        (
            "ss4a/appendix_h",
            partial(remote.document, "ss4a", "appendix_h", load("proposals")["ss4a"]["source_url"]),
        )
    )
    for place in load("pois")["named_places"]:
        slug = places.slug(place["name"])
        address = f"{place['address']}, {place['town']}, NJ {place['postcode']}"
        listed.append((f"census_geocoder/{slug}", partial(remote.census_geocode, address, slug)))
    return listed


def _run_source(group: list, opts: dict) -> list[tuple[str, str | None]]:
    """Downloads from one source run one after another, so no server gets parallel requests from us."""
    results = []
    for name, job in group:
        try:
            got = job(**opts)
            print(f"  ok       {name:28} {got.meta['bytes'] / 1e6:7.1f} MB  {got.retrieved_at}", flush=True)
            results.append((name, None))
        except SourceUnavailable as exc:
            reason = str(exc).split(": ", 1)[-1]
            print(f"  MISSING  {name:28} {reason}", flush=True)
            results.append((name, reason))
    return results


def fetch_all(**opts) -> list[str]:
    """Fetch every job, different sources in parallel. Returns the names that could not be fetched."""
    groups = [list(g) for _, g in groupby(jobs(), key=lambda j: j[0].split("/")[0])]
    with ThreadPoolExecutor(max_workers=len(groups)) as pool:
        done = [r for results in pool.map(lambda g: _run_source(g, opts), groups) for r in results]
    # This one needs the business listings fetched above.
    batch = lambda **o: places.fetch_census_batch(streets.towns(offline=True), **o)  # noqa: E731
    done += _run_source([("census_geocoder/batch", batch)], opts)
    return [name for name, reason in done if reason]
