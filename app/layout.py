"""Page layout: map on the right; layers (which double as the legend), proposals and data sources on the left."""

import dash_leaflet as dl
from dash import dcc, html

from app import basemap
from app.data import index, layer_info, street_options, web_path
from app.feedback import MAX_LENGTH, proposals
from pipeline.config import BOUNDS, load

JS = "dashExtensions.bikemap."


def fn(name: str) -> dict:
    return {"variable": JS + name}


# Drawn bottom to top. Vector layers get their own pane so toggling one never changes the stacking.
DRAW_ORDER = [
    "parks",
    "towns",
    "ss4a_corridors",
    "streets",
    "rail",
    "bus_routes",
    "survey_routes",
    "bike_facilities",
    "rail_trails_proposed",
    "walnut_extension",
    "wadsworth_path",
]
GROUPS = [
    (
        "Bike routes and proposals",
        "bike",
        [
            "survey_routes",
            "bike_facilities",
            "walnut_extension",
            "rail_trails_proposed",
            "wadsworth_path",
            "ss4a_corridors",
        ],
    ),
    ("Base map", "base", ["streets", "towns", "parks", "rail"]),
    ("Safety", "safety", ["cyclist_fatalities", "road_condition"]),
    ("Transit", "transit", ["bus_routes", "train_stations"]),
    (
        "Places",
        "places",
        [
            "poi_schools",
            "poi_worship",
            "poi_municipal",
            "poi_pools",
            "poi_gas",
            "poi_food",
            "poi_shopping",
            "poi_bike_shops",
            "poi_dairy_queen",
            "poi_named",
            "poi_local",
        ],
    ),
]
ON_AT_START = {
    "survey_routes",
    "bike_facilities",
    "walnut_extension",
    "rail_trails_proposed",
    "wadsworth_path",
    "streets",
    "towns",
    "parks",
    "rail",
}
# Layers drawn along with another one.
COMPANIONS = {"rail_trails_proposed": "edge_arrows", "bus_routes": "bus_badges"}

LINE_KEYS = {
    "survey_routes": '<path d="M2 6H32" stroke="#257de0" stroke-width="5"/><path d="M2 13H32" stroke="#006b12" stroke-width="5"/>',
    "bike_facilities": '<path d="M2 9H32" stroke="#d6267a" stroke-width="3.5"/>',
    "walnut_extension": '<path d="M1 9H33" stroke="#ff8c1a" stroke-width="7" stroke-dasharray="9 4"/>',
    "rail_trails_proposed": '<path d="M4 9H32" stroke="#ff8c1a" stroke-width="5" stroke-dasharray="0.1 8.5" stroke-linecap="round"/>',
    "ss4a_corridors": '<path d="M1 9H33" stroke="#ffd43b" stroke-width="14" opacity=".6"/>',
    "streets": '<path d="M2 9H32" stroke="#000" stroke-width="2"/>',
    "towns": '<path d="M2 9H32" stroke="#5a4a78" stroke-width="2" stroke-dasharray="7 4"/>',
    "parks": '<rect x="1" y="2" width="15" height="14" fill="#b9dcae"/><rect x="18" y="2" width="15" height="14" fill="#5f9e58"/>',
    "rail": '<path d="M1 5H33" stroke="#555" stroke-width="3" stroke-dasharray="8 3"/>'
    '<path d="M2 13H32" stroke="#8d6e63" stroke-width="2" stroke-dasharray="2 4"/>',
    "bus_routes": '<path d="M2 9H32" stroke="#5b6b7b" stroke-width="3"/>',
    "road_condition": '<path d="M2 9H32" stroke="#8a8a8a" stroke-width="2"/>',
}
ICON_KEYS = {
    "poi_schools": ["school"],
    "poi_worship": ["cross", "star_of_david"],
    "poi_municipal": ["municipal"],
    "poi_pools": ["pool"],
    "poi_gas": ["gas"],
    "poi_food": ["food"],
    "poi_shopping": ["shopping"],
    "poi_bike_shops": ["bike_shop"],
    "poi_dairy_queen": ["dairy_queen"],
    "poi_named": ["named"],
    "poi_local": ["local"],
    "train_stations": ["station"],
    "wadsworth_path": ["bollard"],
    "cyclist_fatalities": ["fatality"],
}
SUBTITLES = {
    "survey_routes": "Blue: county road. Green: town road.",
    "parks": "Darker: county park.",
    "rail": "Gray: in use. Brown dots: disused or abandoned.",
}


def key(layer: str):
    if layer in ICON_KEYS:
        return html.Span(
            [html.Img(src=f"/assets/icons/{i}.svg", width=16, height=16, alt="") for i in ICON_KEYS[layer]],
            className="key",
        )
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 34 18" fill="none">{LINE_KEYS[layer]}</svg>'
    return html.Span(
        html.Img(src="data:image/svg+xml;utf8," + svg.replace("#", "%23"), width=34, height=18, alt=""),
        className="key",
    )


def option(layer: str) -> dict:
    info = layer_info(layer)
    detail = SUBTITLES.get(layer) or ("" if info["features"] else info["empty_reason"])
    text = [info["title"]] + ([html.Br(), html.Span(detail, className="count")] if detail else [])
    return {
        "label": html.Span([key(layer), html.Span(text)], className="opt"),
        "value": layer,
        "disabled": info["features"] == 0,
    }


def geo(layer: str) -> dl.GeoJSON:
    extra = (
        {"cluster": True, "superClusterOptions": {"radius": 60, "maxZoom": 15}} if layer == "poi_food" else {}
    )
    return dl.GeoJSON(
        id={"type": "geo", "layer": layer},
        url=web_path(layer),
        style=fn("style"),
        pointToLayer=fn("marker"),
        onEachFeature=fn("describe"),
        hideout={"zoom": 13, "selected": []},
        **extra,
    )


def overlays(active: list[str]) -> list:
    """Panes for the active layers. Pane ids and z-order are fixed, so the browser reuses what is already loaded."""
    wanted = [*active, *(COMPANIONS[a] for a in active if a in COMPANIONS)]
    ordered = [n for n in DRAW_ORDER if n in wanted] + [n for n in wanted if n not in DRAW_ORDER]
    out = []
    for name in ordered:
        z = 401 + DRAW_ORDER.index(name) if name in DRAW_ORDER else 600
        out.append(dl.Pane(geo(name), name=f"pane-{name}", id=f"pane-{name}", style={"zIndex": z}))
    return out


def the_map() -> html.Div:
    west, south, east, north = BOUNDS
    bases = [
        dl.BaseLayer(
            dl.TileLayer(
                url=f"/basemap/{k}/{{z}}/{{x}}/{{y}}",
                attribution=basemap.ATTRIBUTION,
                # 512 px tiles from one zoom level up, so NJGIS labels keep the size they were drawn at.
                tileSize=512,
                zoomOffset=-1,
                maxZoom=19,
                minZoom=12,
                opacity=0.55 if k == "color" else 1,
            ),
            name=title,
            checked=k == "light",
        )
        for k, (title, _) in basemap.SERVICES.items()
    ]
    bases.append(dl.BaseLayer(dl.TileLayer(url="", opacity=0), name="No background", checked=False))
    data_credit = '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>, Overture Maps, NJ TRANSIT, US DOT NAD'
    return html.Div(
        className="map-wrap",
        children=dl.Map(
            id="map",
            className="map",
            center=index()["center"],
            zoom=13.5,
            minZoom=12,
            maxZoom=19,
            zoomSnap=0.5,
            maxBounds=[[south - 0.03, west - 0.05], [north + 0.03, east + 0.05]],
            trackViewport=True,
            children=[
                dl.LayersControl(bases, position="topright", collapsed=True),
                dl.AttributionControl(position="bottomright", prefix=data_credit)
                if hasattr(dl, "AttributionControl")
                else None,
                dl.ScaleControl(position="bottomleft", metric=True, imperial=True),
                html.Div(id="overlays", children=overlays(sorted(ON_AT_START))),
            ],
            attributionControl=not hasattr(dl, "AttributionControl"),
        ),
    )


def layers_tab() -> html.Div:
    shortlist = load("survey_roads")["highlight_shortlist"]
    children = [
        html.H2("Highlight a road"),
        dcc.Dropdown(id="road-search", options=street_options(), multi=True, placeholder="Search any street"),
        dcc.Checklist(
            id="road-checks",
            className="checks",
            value=[],
            options=[{"label": n, "value": n} for n in shortlist],
        ),
    ]
    for title, group, names in GROUPS:
        children += [
            html.H2(title),
            dcc.Checklist(
                id={"type": "layers", "group": group},
                className="checks",
                options=[option(n) for n in names],
                value=[n for n in names if n in ON_AT_START and layer_info(n)["features"]],
            ),
        ]
        if group == "bike":
            children.append(width_scale())
    children += [
        html.H2("Print"),
        html.P("24 x 36 inch poster at 300 DPI, with a full legend and no public transit.", className="hint"),
        html.A(
            "Download poster (PNG)",
            href="/download/poster.png",
            className="button",
            download="cranford-bike-map-24x36.png",
        ),
    ]
    return html.Div(children)


def width_scale() -> html.Div:
    rows = [
        html.Span("Line width", className="count"),
        html.Span("requests, out of 32 responses", className="count"),
    ]
    for n in (1, 10, 28):
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 70 18"><path d="M8 9H62" stroke="%23257de0" '
            f'stroke-width="{3 + 0.4 * n}" stroke-linecap="round"/></svg>'
        )
        rows += [
            html.Img(src="data:image/svg+xml;utf8," + svg, width=70, height=18, alt=""),
            html.Span(str(n)),
        ]
    return html.Div(rows, className="scale")


def proposals_tab() -> html.Div:
    children = [
        html.P(
            "Say what you think of each proposal. Votes are anonymous, one per browser, and can be changed. "
            "They are an informal count, kept apart from the 32-person survey.",
            className="hint",
        )
    ]
    group = None
    for p in proposals():
        if p["group"] != group:
            group = p["group"]
            children.append(html.H2(group))
        children.append(card(p))
    return html.Div(children)


def card(p: dict) -> html.Details:
    pid = p["id"]
    return html.Details(
        id={"type": "card", "id": pid},
        className="proposal",
        children=[
            html.Summary([p["title"], html.Span(id={"type": "tally", "id": pid}, className="tally")]),
            html.Div(
                className="inside",
                children=[
                    html.Div(
                        className="row",
                        children=[
                            html.Button(
                                "Support", id={"type": "for", "id": pid}, className="button", n_clicks=0
                            ),
                            html.Button(
                                "Oppose", id={"type": "against", "id": pid}, className="button", n_clicks=0
                            ),
                            html.Button(
                                "Show on map", id={"type": "show", "id": pid}, className="button", n_clicks=0
                            ),
                        ],
                    ),
                    html.Div(id={"type": "vote-message", "id": pid}, className="message", role="status"),
                    dcc.Textarea(
                        id={"type": "text", "id": pid},
                        maxLength=MAX_LENGTH,
                        placeholder="Add a comment. Leave out names, contact details and addresses.",
                    ),
                    html.Button(
                        "Send comment", id={"type": "send", "id": pid}, className="button", n_clicks=0
                    ),
                    html.Div(id={"type": "comment-message", "id": pid}, className="message", role="status"),
                    html.Div(id={"type": "comments", "id": pid}),
                ],
            ),
        ],
    )


def sources_tab() -> html.Div:
    data = index()
    rows = [
        html.P(
            [
                "Every feature carries its source, retrieval date and confidence. High: two sources agree. Medium: one "
                "authoritative source. Low: an assumption or one weak source."
            ],
            className="hint",
        )
    ]
    for layer in data["layers"]:
        if layer["features"]:
            levels = ", ".join(
                f"{layer['confidence'][k]} {k}" for k in ("high", "medium", "low") if k in layer["confidence"]
            )
            body = [
                html.Div("; ".join(layer["sources"])),
                html.Div(f"Retrieved {layer['retrieved_at'][:10]}. Confidence: {levels}.", className="meta"),
                html.A("Source", href=layer["source_url"], target="_blank", rel="noopener")
                if layer["source_url"].startswith("http")
                else html.Span(layer["source_url"], className="meta"),
            ]
        else:
            body = [html.Div(layer["empty_reason"], className="meta")]
        rows.append(html.Div([html.Strong(layer["title"]), *body], className="source"))
    rows.append(
        html.Div(
            [
                html.Strong("Background map"),
                html.Div("NJ Office of GIS basemaps, loaded live"),
                html.A(
                    "Source", href="https://www.nj.gov/njgin/edata/maps/", target="_blank", rel="noopener"
                ),
            ],
            className="source",
        )
    )
    return html.Div(rows)


def layout() -> html.Div:
    hidden = {"display": "none"}
    return html.Div(
        className="shell",
        children=[
            dcc.Store(id="road-pick", data=[]),
            html.Aside(
                className="panel",
                children=[
                    html.Header(
                        [
                            html.H1("Cranford bike lane map"),
                            html.P("What 32 residents asked for, and what could connect to it"),
                        ]
                    ),
                    dcc.Tabs(
                        id="tabs",
                        value="layers",
                        parent_className="tabs",
                        mobile_breakpoint=0,
                        children=[
                            dcc.Tab(
                                label="Layers",
                                value="layers",
                                className="tab",
                                selected_className="tab--selected",
                            ),
                            dcc.Tab(
                                label="Proposals",
                                value="proposals",
                                className="tab",
                                selected_className="tab--selected",
                            ),
                            dcc.Tab(
                                label="Data sources",
                                value="sources",
                                className="tab",
                                selected_className="tab--selected",
                            ),
                        ],
                    ),
                    html.Div(id="body-layers", className="tab-body", children=layers_tab()),
                    html.Div(
                        id="body-proposals", className="tab-body", style=hidden, children=proposals_tab()
                    ),
                    html.Div(id="body-sources", className="tab-body", style=hidden, children=sources_tab()),
                ],
            ),
            html.Main(the_map()),
        ],
    )
