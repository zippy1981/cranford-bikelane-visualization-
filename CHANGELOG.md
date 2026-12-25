# Changelog

## Unreleased: first version of the rebuilt map

What differs from the old hand-built map, based on the project brief. The old files are not in `inputs/` yet. Once they
are, `uv run pipeline diff` writes a feature by feature comparison to `docs/old_map_diff.md`.

### Changed

- Bus routes follow NJ Transit's published shapes. 15 routes serve the core towns, including 58, 59, 66 and 113.
- Road owners are confirmed by NJDOT. Springfield Ave is CR 615, and part of it is CR 509. Walnut Ave is CR 632,
  Centennial Ave CR 615 and South Ave CR 610. The other seven drawn roads are local.
- Parks are real outlines. County parks are the ones NJDEP records as county-run.
- Places sit on their address point.
- Cyclist deaths come from the federal FARS record and are confirmed by NJDOT's. Three are shown, with no names.
- Rail lines are marked in use, disused or abandoned.
- The poster is made from the same data, at 24 x 36 inches and 300 DPI.

### Added

- 17 county Safe Streets focus corridors.
- Existing bike paths from OpenStreetMap.
- Voting and moderated comments on 15 proposals.
- NJ Office of GIS basemaps.
- Source, date, confidence and notes on every feature, and a Data sources panel.
- GeoJSON and CSV export of every layer.

### Removed

- Everything traced by hand.
- Any survey detail beyond counts per road.

### Not carried over

- The Second Ave bike lane in Roselle Park, because no such street was found there. See `docs/accuracy_report.md`.
- Springfield Ave as a county Safe Streets corridor, because the county's list does not include it.
