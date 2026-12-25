"""Votes and comments on proposals, kept in SQLite.

Privacy: no accounts, names, emails or IP addresses are stored. A vote is tied to a keyed hash of a random
browser cookie, only so it can be changed. A comment is stored with no link to its author at all, is refused if
it looks like it holds contact details, and stays hidden until a person approves it (`uv run moderate`).
"""

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from collections import defaultdict, deque
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from pipeline.config import ROOT, load

MAX_LENGTH = 500
MIN_LENGTH = 3
VOTES_PER_HOUR = 60
COMMENTS_PER_HOUR = 5

CONTACT = [
    (
        re.compile(r"[\w.+-]+\s*(?:@|\(at\)|\[at\])\s*[\w-]+\s*(?:\.|\(dot\)|\[dot\])\s*\w{2,}", re.I),
        "an email address",
    ),
    (re.compile(r"(?<!\d)(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}(?!\d)"), "a phone number"),
    (re.compile(r"https?://|www\.|\b[\w-]+\.(?:com|org|net|app|gov|io)\b", re.I), "a link"),
    (re.compile(r"(?<!\w)@\w{2,}"), "a social media handle"),
    (
        re.compile(r"\b(?:i|we)\s+live\s+(?:on|at)\b|\bmy\s+address\b|\bmy name is\b", re.I),
        "where you live or who you are",
    ),
    (
        re.compile(
            r"\b\d{1,5}\s+(?!(?:way|lane|foot|feet|ft|mile|block|car|more|other|busy|major|new)s?\b)(?:[NSEW]\.?\s+)?[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?\s+(?:st|street|ave|avenue|rd|road|dr|drive|pl|place|"
            r"ct|court|ln|lane|ter|terrace|blvd|way)\b",
            re.I,
        ),
        "a street address",
    ),
]


class Rejected(ValueError):
    """Shown to the visitor as is."""


def data_dir() -> Path:
    return Path(os.environ.get("BIKEMAP_FEEDBACK_DIR", ROOT / "data" / "feedback"))


def proposals() -> list[dict]:
    """Every proposal people can vote on: the named facilities, then each road requested in the survey."""
    config = [dict(p) for p in load("proposals")["votable"]]
    roads = load("survey_roads")["roads"]
    ranked = sorted((k for k, r in roads.items() if r["osm_names"]), key=lambda k: -roads[k]["requests"])
    return config + [
        {
            "id": f"survey-{k}",
            "title": f"Bike lane on {roads[k]['label']}",
            "group": "Roads requested in the survey",
            "layer": "survey_routes",
            "match": roads[k]["label"],
        }
        for k in ranked
    ]


def screen(text: str) -> str:
    """Return the cleaned comment, or raise Rejected with the reason."""
    text = re.sub(r"\s+", " ", text or "").strip()
    if len(text) < MIN_LENGTH:
        raise Rejected("Write a comment first.")
    if len(text) > MAX_LENGTH:
        raise Rejected(f"Keep it under {MAX_LENGTH} characters. This one has {len(text)}.")
    for pattern, what in CONTACT:
        if pattern.search(text):
            raise Rejected(f"This looks like it includes {what}. Take it out, because comments are public.")
    return text


class RateLimiter:
    """Counts recent actions per visitor in memory only, keyed by a hash that changes at every restart."""

    def __init__(self):
        self.salt = secrets.token_bytes(16)
        self.seen: dict[str, deque] = defaultdict(deque)

    def check(self, action: str, who: str, per_hour: int) -> None:
        key = hashlib.blake2b(f"{action}|{who}".encode(), key=self.salt).hexdigest()
        cutoff, times = time.monotonic() - 3600, self.seen[key]
        while times and times[0] < cutoff:
            times.popleft()
        if len(times) >= per_hour:
            raise Rejected("That is a lot in one hour. Try again later.")
        times.append(time.monotonic())
        if len(self.seen) > 10_000:
            self.seen = defaultdict(deque, {k: v for k, v in self.seen.items() if v and v[-1] > cutoff})


class Store:
    def __init__(self, folder: Path | None = None):
        self.folder = folder or data_dir()
        self.folder.mkdir(parents=True, exist_ok=True)
        self.path = self.folder / "feedback.sqlite3"
        self.ids = {p["id"] for p in proposals()}
        with self._db() as db:
            db.executescript("""
                PRAGMA journal_mode = WAL;
                CREATE TABLE IF NOT EXISTS votes (
                    proposal TEXT NOT NULL, voter TEXT NOT NULL, value INTEGER NOT NULL CHECK (value IN (-1, 1)),
                    PRIMARY KEY (proposal, voter));
                CREATE TABLE IF NOT EXISTS comments (
                    id INTEGER PRIMARY KEY, proposal TEXT NOT NULL, body TEXT NOT NULL, day TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected')));
            """)

    def _db(self):
        connection = sqlite3.connect(self.path, timeout=10)
        return _Closing(connection)

    def secret(self) -> bytes:
        """Key for hashing voter cookies. Kept beside the database, or given in BIKEMAP_SECRET."""
        if value := os.environ.get("BIKEMAP_SECRET"):
            return value.encode()
        path = self.folder / "secret"
        try:
            with open(path, "xb", opener=lambda p, flags: os.open(p, flags, 0o600)) as f:
                f.write(secrets.token_bytes(32))
        except FileExistsError:
            pass
        return path.read_bytes()

    def voter(self, cookie: str) -> str:
        return hmac.new(self.secret(), cookie.encode(), "sha256").hexdigest()

    def _known(self, proposal: str) -> None:
        if proposal not in self.ids:
            raise Rejected("That proposal no longer exists.")

    def vote(self, proposal: str, voter: str, value: int) -> int:
        """Set a vote; voting the same way again takes it back. Returns the visitor's vote now: -1, 0 or 1."""
        self._known(proposal)
        if value not in (-1, 1):
            raise Rejected("Vote for or against.")
        with self._db() as db:
            row = db.execute(
                "SELECT value FROM votes WHERE proposal = ? AND voter = ?", (proposal, voter)
            ).fetchone()
            if row and row[0] == value:
                db.execute("DELETE FROM votes WHERE proposal = ? AND voter = ?", (proposal, voter))
                return 0
            db.execute(
                "INSERT INTO votes VALUES (?, ?, ?) ON CONFLICT DO UPDATE SET value = excluded.value",
                (proposal, voter, value),
            )
            return value

    def tallies(self) -> dict[str, dict[str, int]]:
        with self._db() as db:
            rows = db.execute(
                "SELECT proposal, SUM(value = 1), SUM(value = -1) FROM votes GROUP BY proposal"
            ).fetchall()
        counts = {p: {"for": up, "against": down} for p, up, down in rows}
        return {p: counts.get(p, {"for": 0, "against": 0}) for p in self.ids}

    def my_votes(self, voter: str) -> dict[str, int]:
        with self._db() as db:
            return dict(db.execute("SELECT proposal, value FROM votes WHERE voter = ?", (voter,)).fetchall())

    def comment(self, proposal: str, text: str) -> None:
        self._known(proposal)
        body = screen(text)
        with self._db() as db:
            db.execute(
                "INSERT INTO comments (proposal, body, day) VALUES (?, ?, ?)",
                (proposal, body, datetime.now(UTC).date().isoformat()),
            )

    def comments(self, status: str = "approved", proposal: str | None = None) -> list[dict]:
        query, args = "SELECT id, proposal, body, day, status FROM comments WHERE status = ?", [status]
        if proposal:
            query, args = query + " AND proposal = ?", [*args, proposal]
        with self._db() as db:
            rows = db.execute(query + " ORDER BY id DESC", args).fetchall()
        return [dict(zip(("id", "proposal", "body", "day", "status"), r, strict=True)) for r in rows]

    def moderate(self, comment_id: int, status: str) -> bool:
        with self._db() as db:
            return (
                db.execute("UPDATE comments SET status = ? WHERE id = ?", (status, comment_id)).rowcount == 1
            )


class _Closing(closing):
    """Commit on success, roll back on error, always close."""

    def __exit__(self, kind, *rest):
        if kind is None:
            self.thing.commit()
        else:
            self.thing.rollback()
        return super().__exit__(kind, *rest)
