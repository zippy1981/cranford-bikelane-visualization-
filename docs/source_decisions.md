## Decisions

### Kept

- **OpenStreetMap.** Roads, rail, park shapes and town borders. Most of it now comes through Overture Maps, which
  publishes OSM monthly as files. The release is pinned in `config/area.yaml`, so two builds give the same map. The
  Overpass server is still used for on-street bike tags, rail status and named amenities, which Overture leaves out.
- **Census TIGER/Line.** Used to check street names in Union County and town borders. Not drawn.
- **Census geocoder.** Used to check business addresses. Only public business addresses are sent, never survey data.

### Replaced

- **Bus routes** are NJ Transit's own shapes for every route with a stop in the core towns. If njtransit.com is
  down, a copy hosted by MobilityData is used and marked medium.
- **Stations and passenger rail** come from NJ Transit's rail feed. Active, disused and abandoned come from OSM tags.
- **Road owners** come from NJDOT's roadway network (route subtype 5 and 6 are county, 7 is local). OSM route numbers are
  the second source. Where they differ the popup says so.
- **Parks** keep OSM's shapes, which are more detailed. NJDEP's open space parcels decide which are county-run and add
  county parkland that OSM lacks. Where a name list and NJDEP disagree, NJDEP wins.
- **Cyclist deaths** come from FARS, 2015 to 2024. A point is drawn only when NJDOT's crash records, which start in 2017,
  or the State Police list has the same death. FARS runs about two years behind, so for 2025 and 2026 the State Police
  list is the first source. It gives a date, town and road but no coordinates, so each of those deaths also needs an entry
  in `config/fatality_checks.yaml` with its milepost or corner and a second source. Names are never stored, and news pages
  are not linked because they give names.

### Added

- **National Address Database.** The local geocoder. A business is drawn at its address point when the listing is off.
- **Overture places.** Business listings with a confidence score. OSM is the second source.
- **Union County Safe Streets plan, Appendix H.** The 20 focus corridors with mileposts, rank and cost.
- **NJ Office of GIS basemaps.** Light gray, color and the 2020 aerial. The app fetches images through NJOGIS's export
  address, because the two drawn maps use a tile grid that web maps cannot read directly. NJOGIS says the light gray and
  color maps have had their last update, and asks to be told about apps that use its services (njgin@oit.nj.gov).

### Looked for and not used

- **Cranford Bike Ways Map** ([township page](https://cranfordnj.org/2002/Cranford-Bike-Ways-Map)). Published only on
  Scribble Maps. **TODO:** export it by hand to `data/manual/cranford_bike_map.geojson` and set `exported_on` in
  `config/proposals.yaml`. The build then adds it.
- **NJDOT bike layers.** `BikeInfra2` has 64 path segments here, but it is a copy of OpenStreetMap: 90% of its points sit
  1 m from an OSM point, a constant shift. It adds no evidence, so it does not raise any confidence. `Bike_Infra` has
  nothing in this area.
- **Union County cycling routes** ([county page](https://ucnj.org/parks-recreation/cycling/)). Five history tours, up to 41
  miles, on ordinary roads. They are Google Maps links, not bike facilities, and cannot be downloaded as data.
- **News reports.** nj.com and TAPinto refuse automated readers, so nothing on the map rests on them.
- **Union County Connects rail trail alignments.** No downloadable alignment was found, so the trails stay low confidence.
- **Pavement condition near the east end of Bloomingdale Ave.** NJDOT publishes no pavement layer among its online map
  services. OSM's condition tags could not be checked because the server was overloaded. The layer is an empty
  placeholder.
