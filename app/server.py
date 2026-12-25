"""The Dash app. `server` is the WSGI entry point: gunicorn app.server:server"""

import os
import secrets
import threading

from dash import ALL, MATCH, ClientsideFunction, Dash, Input, Output, State, ctx, no_update
from dash import html as h
from flask import Response, abort, g, request, send_file
from werkzeug.middleware.proxy_fix import ProxyFix

from app import basemap, data
from app import layout as page
from app.feedback import COMMENTS_PER_HOUR, VOTES_PER_HOUR, RateLimiter, Rejected, Store, proposals
from pipeline.config import EXPORTS, PROCESSED

COOKIE = "bikemap_voter"
YEAR = 365 * 24 * 3600
PROPOSALS = {p["id"]: p for p in proposals()}


def create_app(store: Store | None = None) -> Dash:
    app = Dash(
        __name__,
        title="Cranford bike lane map",
        update_title=None,
        assets_folder="assets",
        meta_tags=[{"name": "viewport", "content": "width=device-width, initial-scale=1"}],
    )
    app.layout = page.layout
    server = app.server
    server.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024
    # Behind a reverse proxy every visitor shares one address unless this is set, and they would share rate limits.
    if hops := int(os.environ.get("BIKEMAP_TRUSTED_PROXIES", "0")):
        server.wsgi_app = ProxyFix(server.wsgi_app, x_for=hops, x_proto=hops)
    server.register_blueprint(basemap.blueprint)
    _routes(server)
    _map_callbacks(app)
    _feedback_callbacks(app, store or Store(), RateLimiter())
    return app


def _routes(server) -> None:
    poster_lock = threading.Lock()

    @server.before_request
    def read_cookie():
        g.voter_cookie = request.cookies.get(COOKIE) or secrets.token_urlsafe(24)

    @server.after_request
    def set_cookie(response):
        if request.path == "/" and COOKIE not in request.cookies:
            response.set_cookie(
                COOKIE, g.voter_cookie, max_age=YEAR, httponly=True, samesite="Lax", secure=request.is_secure
            )
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return response

    @server.get("/layers/<layer>.geojson")
    def layer_file(layer: str):
        body = data.gzipped(layer)
        if body is None:
            abort(404)
        return Response(
            body,
            mimetype="application/geo+json",
            headers={"Content-Encoding": "gzip", "Cache-Control": "public, max-age=31536000, immutable"},
        )

    @server.get("/download/poster.png")
    def poster():
        path = EXPORTS / "cranford-bike-map-24x36.png"
        with poster_lock:  # one render at a time; it takes a while and a lot of memory
            if not path.exists() or path.stat().st_mtime < (PROCESSED / "layers.json").stat().st_mtime:
                from pipeline.poster import render

                render(path)
        return send_file(path, as_attachment=True, download_name=path.name)


def _map_callbacks(app: Dash) -> None:
    app.clientside_callback(
        ClientsideFunction("bikemap", "hideout"),
        Output({"type": "geo", "layer": ALL}, "hideout"),
        Input("map", "zoom"),
        Input("road-pick", "data"),
        State({"type": "geo", "layer": ALL}, "id"),
    )

    @app.callback(
        Output("overlays", "children"),
        Input({"type": "layers", "group": ALL}, "value"),
        prevent_initial_call=True,
    )
    def draw(values):
        return page.overlays([name for group in values for name in group or []])

    @app.callback(
        [Output(f"body-{t}", "style") for t in ("layers", "proposals", "sources")], Input("tabs", "value")
    )
    def switch(tab):
        return [{} if tab == t else {"display": "none"} for t in ("layers", "proposals", "sources")]

    @app.callback(
        Output("road-pick", "data"),
        Output("map", "viewport"),
        Input("road-search", "value"),
        Input("road-checks", "value"),
        prevent_initial_call=True,
    )
    def highlight(searched, checked):
        names = data.same_road([*(searched or []), *(checked or [])])
        bounds = data.road_bounds(names) if names else None
        return names, {"bounds": bounds, "transition": "flyToBounds"} if bounds else no_update

    @app.callback(
        Output("map", "viewport", allow_duplicate=True),
        Input({"type": "show", "id": ALL}, "n_clicks"),
        prevent_initial_call=True,
    )
    def show(_):
        if not ctx.triggered_id or not ctx.triggered[0]["value"]:
            return no_update
        bounds = data.proposal_bounds(PROPOSALS[ctx.triggered_id["id"]])
        return {"bounds": bounds, "transition": "flyToBounds"} if bounds else no_update


def _tally(counts: dict) -> str:
    return f"{counts['for']} support, {counts['against']} oppose"


def _feedback_callbacks(app: Dash, store: Store, limiter: RateLimiter) -> None:
    def buttons(mine: int):
        return ["button on" if mine == v else "button" for v in (1, -1)]

    @app.callback(
        Output({"type": "tally", "id": MATCH}, "children"),
        Output({"type": "for", "id": MATCH}, "className"),
        Output({"type": "against", "id": MATCH}, "className"),
        Output({"type": "vote-message", "id": MATCH}, "children"),
        Output({"type": "comments", "id": MATCH}, "children"),
        Input({"type": "for", "id": MATCH}, "n_clicks"),
        Input({"type": "against", "id": MATCH}, "n_clicks"),
        State({"type": "for", "id": MATCH}, "id"),
    )
    def vote(_for, _against, button):
        pid, voter, message = button["id"], store.voter(g.voter_cookie), ""
        if pid not in PROPOSALS:
            abort(400)
        if ctx.triggered and ctx.triggered[0]["value"]:
            try:
                limiter.check("vote", request.remote_addr or "", VOTES_PER_HOUR)
                now = store.vote(pid, voter, 1 if ctx.triggered_id["type"] == "for" else -1)
                message = {1: "You support this.", -1: "You oppose this.", 0: "Your vote was taken back."}[
                    now
                ]
            except Rejected as exc:
                message = str(exc)
        mine = store.my_votes(voter).get(pid, 0)
        comments = [
            h.Div([c["body"], h.Small(c["day"])], className="comment")
            for c in store.comments("approved", pid)
        ]
        return _tally(store.tallies()[pid]), *buttons(mine), message, comments

    @app.callback(
        Output({"type": "comment-message", "id": MATCH}, "children"),
        Output({"type": "comment-message", "id": MATCH}, "className"),
        Output({"type": "text", "id": MATCH}, "value"),
        Input({"type": "send", "id": MATCH}, "n_clicks"),
        State({"type": "text", "id": MATCH}, "value"),
        State({"type": "send", "id": MATCH}, "id"),
        prevent_initial_call=True,
    )
    def comment(clicks, text, button):
        if not clicks:
            return no_update, no_update, no_update
        try:
            limiter.check("comment", request.remote_addr or "", COMMENTS_PER_HOUR)
            store.comment(button["id"], text)
        except Rejected as exc:
            return str(exc), "message bad", no_update
        return "Thanks. Your comment will appear once it has been reviewed.", "message good", ""


app = create_app()
server = app.server
