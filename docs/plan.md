# Plan on one page

**Goal.** Replace the hand-built map with one that anyone can rebuild from named sources, and show what 32 residents
asked for next to what exists and what is proposed.

**How it fits together**

1. `uv run data` downloads each source into `data/raw` with a timestamp and checksum.
2. It builds 25 layers in `data/processed`. Every feature carries source, address, date, confidence and notes.
3. It checks the layers against each other, validates them and writes the reports in `docs/`.
4. The app, the poster and the data export read only `data/processed`.

**Rules**

- No coordinate is typed in by hand. Proposals are picked from mapped streets and rail lines, or left empty and flagged.
- Private survey data never leaves `inputs/`. One script copies the yes/no columns and nothing else.
- High confidence needs two sources that agree. One good source is medium. An assumption is low.

**Source decisions**

| Topic | Old map | Now | Why |
|---|---|---|---|
| Streets, rail | OSM, TIGER | OSM through Overture, names checked against TIGER | Same data, pinned monthly release, no overloaded server |
| Who owns a road | Assumed | NJDOT road network, checked against OSM | Official, with route numbers |
| Parks | Hand trace | OSM shapes, county parks from NJDEP | OSM has the shapes, the state has the manager |
| Bus, stations | Hand trace | NJ Transit GTFS | Official and refreshable |
| Places | Hand-placed points | Overture places on address points, checked with OSM and the Census geocoder | Three independent checks |
| Cyclist deaths | News | FARS, then the State Police list for 2025 and 2026, drawn only with a second source | Two records of each death |
| Rail trails | Hand trace | OSM disused and abandoned rail | No official alignment was found. Low confidence |
| Existing bike routes | None | OSM, plus a slot for the township's map | The township's map needs a manual export |
| County safety corridors | None | Appendix H mileposts on NJDOT lines | Exact limits from the county |
| Basemap | None | NJ Office of GIS tiles | Requested |

Details and licences: [data_sources.md](data_sources.md).

**App.** Dash with dash-leaflet. Streamlit with folium was the other option, but it reruns the script and redraws the
whole map on every click. Dash changes one layer in place, which matters with about 4,900 street features, merged
from some 35,000 OSM segments.

**Tooling.** uv does what the brief gave to pip and make: `uv run data`, `uv run app`, `uv run pytest`.
