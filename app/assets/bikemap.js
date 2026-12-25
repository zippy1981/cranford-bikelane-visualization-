/* Leaflet drawing functions used by app/layout.py. Every string from the data is escaped before it becomes HTML. */
window.dashExtensions = Object.assign({}, window.dashExtensions, {
  bikemap: (() => {
    const COLORS = { county: "#257de0", town: "#006b12", state: "#444444", proposed: "#ff8c1a", existing: "#d6267a" };
    const STREET_WEIGHT = { motorway: 2.6, trunk: 2.4, primary: 2.2, secondary: 1.9, tertiary: 1.5 };
    const ICONS = {
      poi_schools: "school", poi_municipal: "municipal", poi_pools: "pool", poi_gas: "gas", poi_food: "food",
      poi_shopping: "shopping", poi_bike_shops: "bike_shop", poi_dairy_queen: "dairy_queen", poi_named: "named",
      train_stations: "station", cyclist_fatalities: "fatality",
    };
    const WORSHIP = { cross: "cross", star_of_david: "star_of_david", other: "worship" };

    const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
    const safeUrl = (u) => (/^https?:\/\//.test(u || "") ? esc(u) : "");
    const selected = (ctx) => ctx?.hideout?.selected || [];

    function isPicked(p, picks) {
      // Only the towns this map is about: Summit has a Michigan Avenue too.
      if (p.layer === "streets") return p.core && picks.includes(p.name);
      if (p.osm_names) return p.osm_names.split("; ").some((n) => picks.includes(n));
      return false;
    }

    function style(feature, ctx) {
      const p = feature.properties, picks = selected(ctx), zoom = ctx?.hideout?.zoom || 13;
      const scale = zoom >= 16 ? 2.2 : zoom >= 15 ? 1.7 : zoom >= 14 ? 1.25 : zoom >= 13 ? 0.9 : 0.55;
      const faded = picks.length > 0 && !isPicked(p, picks);
      switch (p.layer) {
        case "towns":
          return { color: "#5a4a78", weight: p.core ? 1.8 : 1, dashArray: "7 5", fill: false, interactive: false };
        case "parks":
          return { stroke: false, fillColor: p.county_park ? "#5f9e58" : "#b9dcae", fillOpacity: p.county_park ? 0.75 : 0.7 };
        case "streets":
          if (picks.length && !faded) return { color: "#000000", weight: 6, opacity: 1 };
          return { color: faded ? "#9a9a9a" : "#000000", weight: (STREET_WEIGHT[p.class] || 0.8) * scale, opacity: faded ? 0.55 : 0.9 };
        case "rail":
          if (p.status !== "active") return { color: "#8d6e63", weight: 1.6, dashArray: "2 5", opacity: 0.9 };
          return { color: "#555555", weight: p.service === "passenger" ? 3 : 1.6, dashArray: p.service === "passenger" ? "8 3" : "3 3" };
        case "survey_routes":
          return { color: COLORS[p.owner] || "#444444", weight: 3 + 0.4 * p.requests, opacity: faded ? 0.12 : 0.85, lineCap: "round" };
        case "bike_facilities":
          return { color: COLORS.existing, weight: 3.2, opacity: 0.95 };
        case "walnut_extension":
          return { color: COLORS.proposed, weight: 7, dashArray: "14 9", lineCap: "butt" };
        case "rail_trails_proposed":
          return { color: COLORS.proposed, weight: 5, dashArray: "1 9", lineCap: "round" };
        case "wadsworth_path":
          return { color: COLORS.existing, weight: 4 };
        case "ss4a_corridors":
          return { color: "#ffd43b", weight: 18, opacity: 0.55, lineCap: "butt" };
        case "bus_routes":
          return { color: "#5b6b7b", weight: 2.6, opacity: 0.85 };
        default:
          return { color: "#444444", weight: 2 };
      }
    }

    function proposalId(p) {
      if (p.layer === "survey_routes") return `survey-${p.road_key}`;
      if (p.layer === "walnut_extension") return "walnut-broadway";
      if (p.layer === "rail_trails_proposed") return `rail-trail-${p.corridor.replace("_", "-")}`;
      return p.layer === "wadsworth_path" ? "wadsworth-bollards" : null;
    }

    const image = (name, size, extra = "") => `<img src="/assets/icons/${name}.svg" width="${size}" height="${size}" alt="" ${extra}>`;

    function marker(feature, latlng, ctx) {
      const p = feature.properties;
      if (p.layer === "bus_badges") {
        return L.marker(latlng, { interactive: false, icon: L.divIcon({
          className: "bus-badge", iconSize: null, html: esc(p.routes).split(" ").map((r) => `<b>${r}</b>`).join("") }) });
      }
      if (p.layer === "edge_arrows") {
        return L.marker(latlng, { icon: L.divIcon({ className: "edge-arrow", iconSize: null,
          html: `${image("arrow", 26, `style="transform:rotate(${Number(p.bearing)}deg)"`)}<span>${esc(p.name)}</span>` }) });
      }
      if (p.layer === "wadsworth_path") {
        return L.marker(latlng, { icon: L.divIcon({ className: "poi", iconSize: [26, 26], html: image("bollard", 18) }) });
      }
      const icon = p.layer === "poi_worship" ? WORSHIP[p.symbol] || "worship" : ICONS[p.layer] || "named";
      const label = p.layer === "poi_named" ? `<span class="poi-label">${esc(p.name)}</span>` : "";
      return L.marker(latlng, { title: p.name, alt: p.name,
        icon: L.divIcon({ className: "poi", iconSize: [22, 22], html: image(icon, 15) + label }) });
    }

    function details(p) {
      const rows = [];
      const add = (k, v) => v !== undefined && v !== "" && v !== null && rows.push(`<dt>${k}</dt><dd>${esc(v)}</dd>`);
      if (p.layer === "survey_routes") {
        add("Requests", `${p.requests} of ${p.respondents} respondents`);
        add("Jurisdiction", `${p.owner === "county" ? "County road" : p.owner === "town" ? "Town road" : p.owner}, ${p.owner_status}`);
      }
      add("Route", p.route);
      add("County focus corridor", p.focus_corridor);
      add("Type", p.kind);
      add("Status", p.status);
      add("Address", p.address);
      add("Town", p.town);
      add("Date", p.date);
      add("Location", p.location);
      const second = safeUrl(p.second_source);
      if (second) rows.push(`<dt>Second source</dt><dd><a href="${second}" target="_blank" rel="noopener">News report</a></dd>`);
      add("Mileposts", p.mileposts);
      add("Towns", p.towns);
      add("County rank", p.rank && `${p.rank} of 20 focus corridors`);
      add("Cost estimate", p.cost_estimate && `$${(p.cost_estimate / 1e6).toFixed(1)} million`);
      add("Length", p.length_km && `${p.length_km} km`);
      add("Confidence", p.confidence);
      const url = safeUrl(p.source_url);
      rows.push(`<dt>Source</dt><dd>${url ? `<a href="${url}" target="_blank" rel="noopener">${esc(p.source)}</a>` : esc(p.source)}` +
        ` <small>(${esc((p.retrieved_at || "").slice(0, 10))})</small></dd>`);
      const note = p.notes ? `<p>${esc(p.notes)}</p>` : "";
      const proposal = proposalId(p);
      const vote = proposal ? `<p><button class="button" data-proposal="${esc(proposal)}">Vote or comment</button></p>` : "";
      return `<h3>${esc(p.name || "Unnamed")}</h3><dl>${rows.join("")}</dl>${note}${vote}`;
    }

    function describe(feature, layer) {
      const p = feature.properties;
      if (["towns", "bus_badges"].includes(p.layer)) return;
      layer.bindPopup(() => details(p), { maxWidth: 320 });
      if (p.name && !p.layer.startsWith("poi_")) {
        const text = p.layer === "survey_routes" ? `${esc(p.name)}: ${esc(p.requests)} of ${esc(p.respondents)} asked` : esc(p.name);
        layer.bindTooltip(text, { sticky: true, direction: "top", opacity: 0.95 });
      }
    }

    return { style, marker, describe };
  })(),
});

/* Keep line widths in step with the zoom level without a round trip to the server. */
window.dash_clientside = Object.assign({}, window.dash_clientside, {
  bikemap: {
    hideout: (zoom, picks, ids) => ids.map(() => ({ zoom: Math.round(zoom || 13), selected: picks || [] })),
  },
});

/* "Vote or comment" in a map popup opens that proposal's card. */
document.addEventListener("click", (event) => {
  const id = event.target.closest?.("[data-proposal]")?.dataset.proposal;
  if (!id) return;
  [...document.querySelectorAll(".tab")].find((t) => t.textContent.trim() === "Proposals")?.click();
  const card = [...document.querySelectorAll("details.proposal")].find((d) => JSON.parse(d.id).id === id);
  if (!card) return;
  card.open = true;
  requestAnimationFrame(() => setTimeout(() => card.scrollIntoView({ block: "start", behavior: "smooth" }), 80));
});
