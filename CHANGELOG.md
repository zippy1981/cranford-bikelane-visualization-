# Changelog

## Unreleased: first version of the rebuilt map

What differs from the old hand-built map. The feature by feature comparison is in `docs/old_map_diff.md`: of 159 old
features, 142 match, 10 moved and 7 are not in the new data.

### Changed

- Bus routes follow NJ Transit's published shapes. 15 routes serve the core towns, including 58, 59, 66 and 113.
- Road owners are confirmed by NJDOT. Springfield Ave is CR 615, and part of it is CR 509. Walnut Ave is CR 632,
  Centennial Ave CR 615 and South Ave CR 610. The other seven drawn roads are local.
- Parks are real outlines. County parks are the ones NJDEP records as county-run.
- Places sit on their address point.
- Cyclist deaths come from the federal FARS record and the State Police list, each confirmed by a second source. Five are
  shown, with no names. The one in Westfield moved 1.6 km west, to the block the police gave.
- Locust Ave in the road checklist is now Locust Street, the road the old map drew.
- Rail lines are marked in use, disused or abandoned.
- The poster is made from the same data, at 24 x 36 inches and 300 DPI.

### Added

- 17 county Safe Streets focus corridors.
- Existing bike paths from OpenStreetMap, and the 2nd Ave bike lane, which is in Roselle.
- Voting and moderated comments on 15 proposals.
- NJ Office of GIS basemaps.
- Source, date, confidence and notes on every feature, and a Data sources panel.
- GeoJSON and CSV export of every layer.

### Removed

- Everything traced by hand.
- Any survey detail beyond counts per road.

### Not carried over

- The September 2025 deaths on Burnside Avenue, until the project owner decides. The State Police do not list them as
  traffic deaths.
- Three gas stations in Linden, because places are listed only for the 11 towns around Cranford.
- Geraldine Nursery School and an unnamed place of worship on Hamilton Ave, because no current source names them.
- Springfield Ave as a county Safe Streets corridor, because the county's list does not include it.
