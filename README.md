# Cranford bike lane map

An interactive map of Cranford, NJ and its neighbors. It shows the roads 32 residents asked to have bike lanes on, the
bike routes that exist, and the ones that are proposed. Visitors can vote and comment on each proposal.

Everything on the map comes from a named source that can be downloaded again, and says how sure we are of it.

## Start

You need [uv](https://docs.astral.sh/uv/). It installs Python and the packages.

```sh
uv sync
uv run app        # then open http://127.0.0.1:8050
```

The built data is in the repository, so this works without downloading anything. `python -m app` works too, inside the
project's environment.

This project uses uv for what pip and make would do. There is no Makefile.

## Add your files

The project's own files go in `inputs/`, which git ignores. See [inputs/README.md](inputs/README.md) for the list. Until they
arrive, the map uses the survey counts from the project brief.

```sh
uv run scripts/make_public_survey.py    # keeps the yes/no columns, drops everything else
uv run pipeline survey                  # updates the counts, compares with the old map, validates, writes the reports
```

Neither command downloads anything. What they write is safe to commit: `data/processed/` and `docs/`.

The script prints which survey column it used for each road, and stops if it is unsure. Pick a column by hand with
`--column walnut='Walnut Avenue'`.

### Privacy

The survey export holds emails, phone numbers, Strava links and free text, and two respondents are under 18.
`make_public_survey.py` is the only code that opens it. It copies one yes/no column per road and two yes/no answers, and
sorts the rows so their order says nothing. The app reads only that file. Tests check that no contact detail reaches the
map data. Never commit the original.

## Refresh the data

```sh
uv run data              # download what is missing, build, validate, write the reports
uv run data --refresh    # download everything again
```

The first run downloads about 400 MB. The public OpenStreetMap server is often busy, and then the run waits and retries
for several minutes. A source that cannot be reached is reported, and its older copy is used if there is one.

Common changes:

| To change | Edit |
|---|---|
| Map area, towns, OpenStreetMap release, crash years | `config/area.yaml` |
| Which places count as what | `config/pois.yaml` |
| Proposals, existing routes named by hand, county corridors | `config/proposals.yaml` |
| Survey roads | `config/survey_roads.yaml` |

`uv run pipeline <step>` runs one step: `fetch`, `build`, `survey`, `diff`, `validate` or `report`.

**Cranford's own bike map** still has to be exported by hand. The steps are in `config/proposals.yaml` under `township_map`.

## Export

```sh
uv run export poster     # 24 x 36 inch PNG at 300 DPI, full legend, no public transit
uv run export data       # every layer as GeoJSON and CSV, with source, date, confidence and notes
```

Both write to `data/exports/`. The app also has a poster download button.

## Votes and comments

Each visitor gets one vote per proposal and can change it. Comments stay hidden until someone approves them, and are
refused if they contain contact details. No names, emails or IP addresses are stored.

```sh
uv run moderate                 # comments waiting for review
uv run moderate approve 3 4     # or reject
uv run moderate votes           # current counts
```

A vote is tied to a browser cookie. Someone who clears it can vote again, so read the counts as a rough signal, not a
ballot.

## Tests

```sh
uv run playwright install chromium    # once, for the browser tests
uv run pytest
```

## Deploy

The app needs a host that runs Python and keeps a folder between restarts, because votes and comments live in a SQLite
file. A static host will not do.

```sh
uv sync --extra deploy
uv run gunicorn app.server:server --workers 1 --threads 8 --bind 0.0.0.0:8000
```

Keep it at one worker. The limits on votes and comments are counted per worker.

| Setting | Meaning |
|---|---|
| `BIKEMAP_FEEDBACK_DIR` | Folder for votes and comments. Default `data/feedback`. Back it up |
| `BIKEMAP_SECRET` | Long random text that scrambles voter cookies. Made and saved in that folder if not set |
| `BIKEMAP_TRUSTED_PROXIES` | Number of proxies in front of the app, usually `1`. Without it all visitors share one limit |

Use HTTPS. The basemap comes from the NJ Office of GIS, which asks to hear about apps that use it (njgin@oit.nj.gov).

## How it is built

`pipeline/` downloads, builds and checks the layers. `app/` is the web app. It uses Dash with dash-leaflet: Streamlit with
folium redraws the whole map on every click, and Dash changes one layer in place.

- [Plan and source decisions on one page](docs/plan.md)
- [Data sources, licences and the last download](docs/data_sources.md)
- [Accuracy report](docs/accuracy_report.md)
- [Changes from the old map](CHANGELOG.md)

Map data © OpenStreetMap contributors, under the [ODbL](https://www.openstreetmap.org/copyright).
