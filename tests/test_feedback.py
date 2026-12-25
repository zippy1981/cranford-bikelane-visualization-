import sqlite3

import pytest

from app.feedback import RateLimiter, Rejected, proposals, screen
from pipeline.provenance import read

PID = "walnut-broadway"


def test_every_proposal_is_on_the_map():
    for p in proposals():
        layer = read(p["layer"])
        if "match" in p:
            layer = layer[layer["name"].str.contains(p["match"], regex=False)]
        assert len(layer), p["id"]
    assert len({p["id"] for p in proposals()}) == len(proposals()) == 15


def test_vote_change_and_take_back(store):
    a, b = store.voter("cookie-a"), store.voter("cookie-b")
    assert store.vote(PID, a, 1) == 1
    assert store.vote(PID, b, 1) == 1
    assert store.tallies()[PID] == {"for": 2, "against": 0}
    assert store.vote(PID, a, -1) == -1
    assert store.tallies()[PID] == {"for": 1, "against": 1}
    assert store.vote(PID, a, -1) == 0
    assert store.tallies()[PID] == {"for": 1, "against": 0}
    assert store.my_votes(b) == {PID: 1}


def test_bad_votes_are_refused(store):
    with pytest.raises(Rejected):
        store.vote("no-such-proposal", "x", 1)
    with pytest.raises(Rejected):
        store.vote(PID, "x", 5)


def test_comments_wait_for_review(store):
    store.comment(PID, "  Good link to\n the shops ")
    assert store.comments("approved", PID) == []
    waiting = store.comments("pending")
    assert waiting[0]["body"] == "Good link to the shops"
    assert store.moderate(waiting[0]["id"], "approved")
    assert len(store.comments("approved", PID)) == 1
    assert not store.moderate(999, "approved")


def test_nothing_identifying_is_stored(store):
    store.vote(PID, store.voter("my-cookie"), 1)
    store.comment(PID, "Good idea")
    db = sqlite3.connect(store.path)
    columns = [c[1] for table in ("votes", "comments") for c in db.execute(f"PRAGMA table_info({table})")]
    assert columns == ["proposal", "voter", "value", "id", "proposal", "body", "day", "status"]
    assert "my-cookie" not in "\n".join(db.iterdump())
    assert (store.folder / "secret").stat().st_mode & 0o077 == 0


@pytest.mark.parametrize(
    "text",
    [
        "write to jo@example.com",
        "jo (at) example (dot) com",
        "call 908-555-0100",
        "call (908) 555 0100",
        "see https://example.org/x",
        "strava.com/athletes/1",
        "follow @cranfordrider",
        "I live on Orange Ave",
        "My name is Jo",
        "I am at 12 Orange Ave",
        "come to 101 N Union Avenue",
        "",
        "x" * 501,
    ],
)
def test_screen_refuses(text):
    with pytest.raises(Rejected):
        screen(text)


@pytest.mark.parametrize(
    "text",
    [
        "Springfield Ave needs this most",
        "Turn the 2 lane road into a 1 way street with a bike lane",
        "28 people asked for it in 2025",
        "A 10 foot lane would fit. Cars go 45 mph here!",
        "Route 28 is dangerous at Walnut Ave",
        "I bike here with my kids <3 & would use it",
    ],
)
def test_screen_accepts(text):
    assert screen(text) == text


def test_rate_limit_is_per_visitor_and_per_action():
    limiter = RateLimiter()
    for _ in range(3):
        limiter.check("comment", "a", 3)
    with pytest.raises(Rejected):
        limiter.check("comment", "a", 3)
    limiter.check("comment", "b", 3)
    limiter.check("vote", "a", 3)
