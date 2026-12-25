# Inputs

Put the project's own files here. Nothing in this folder except this file is ever committed, because the
survey export holds private data and this repository is public.

| File | Used by |
|---|---|
| `survey_responses_cleaned.csv` | `uv run scripts/make_public_survey.py`, and nothing else |
| `cranford_bike_map_data.geojson`, `cranford_pois.csv`, `cranford_routes.csv`, `cranford_parks.csv` | `uv run pipeline diff`, to compare the old map with the new data |
| `old_map.html` | For reference only |
