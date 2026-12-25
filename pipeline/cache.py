"""Download cache: every raw file is stored with a timestamp, the query that produced it and a checksum.

Layout: data/raw/<source>/<name>/<UTC timestamp>.<ext> plus a .meta.json sidecar. Reruns reuse the newest file, so
the pipeline works offline once data is cached. A failed refresh falls back to the newest cached copy, and
the substitution is written to data/processed/fetch_log.json where the app and reports can show it.
"""

import hashlib
import json
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import requests

from pipeline.config import PROCESSED, RAW, source_info

FETCH_LOG = PROCESSED / "fetch_log.json"
USER_AGENT = "cranford-bikemap/0.1 (open data pipeline)"


class SourceUnavailable(RuntimeError):
    """A source could not be reached and nothing is cached for it."""


@dataclass
class Cached:
    path: Path
    meta: dict

    @property
    def retrieved_at(self) -> str:
        return self.meta["retrieved_at"]


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_log() -> dict:
    return json.loads(FETCH_LOG.read_text()) if FETCH_LOG.exists() else {}


_log_lock = threading.Lock()


def _log(key: str, entry: dict) -> None:
    with _log_lock:
        log = read_log()
        log[key] = entry
        FETCH_LOG.parent.mkdir(parents=True, exist_ok=True)
        # Swap the file in whole: other threads read it without taking the lock.
        partial = FETCH_LOG.with_suffix(".part")
        partial.write_text(json.dumps(dict(sorted(log.items())), indent=1) + "\n")
        partial.replace(FETCH_LOG)


def newest(source: str, name: str) -> Cached | None:
    sidecars = sorted((RAW / source / name).glob("*.meta.json"))
    if not sidecars:
        return None
    meta = json.loads(sidecars[-1].read_text())
    path = sidecars[-1].parent / meta["file"]
    if not path.exists() or sha256(path.read_bytes()) != meta["sha256"]:
        raise RuntimeError(
            f"Cached file {path} is missing or fails its checksum. Delete its folder and refetch."
        )
    return Cached(path, meta)


def cached(
    source: str,
    name: str,
    ext: str,
    url: str,
    query: str,
    produce: Callable[[], bytes | tuple[bytes, dict]],
    refresh: bool = False,
    offline: bool = False,
) -> Cached:
    """Return the newest cached copy, or call `produce` for the bytes and store them.

    `produce` may return (bytes, {"url": ..., "substitution": ...}) when it had to use a fallback source.
    """
    key = f"{source}/{name}"
    have = newest(source, name)
    if have and not refresh:
        # Rebuild the log entry if it is absent, so a wiped log never hides provenance.
        if key not in read_log():
            _log(key, _ok(have.meta))
        return have
    error = "offline mode" if offline else ""
    if not offline:
        try:
            data = produce()
        except (requests.RequestException, OSError, SourceUnavailable, ValueError) as exc:
            error = _short(exc)
        else:
            extra = {}
            if isinstance(data, tuple):
                data, extra = data
            return _store(source, name, ext, url, query, data, extra, have)
    if offline and not have:
        raise SourceUnavailable(f"{key} has not been downloaded here")  # not a failed fetch, so not logged
    if have:
        _log(key, {"status": "stale", "error": error, "attempted_at": now(), **have.meta})
        return have
    _log(
        key,
        {
            "status": "unavailable",
            "error": error,
            "attempted_at": now(),
            "source": source,
            "url": url,
            "query": query,
        },
    )
    raise SourceUnavailable(f"{key}: {error}")


def _store(source, name, ext, url, query, data: bytes, extra: dict, have: Cached | None) -> Cached:
    stamp, digest = now(), sha256(data)
    folder = RAW / source / name
    folder.mkdir(parents=True, exist_ok=True)
    file = f"{stamp.replace(':', '').replace('-', '')}.{ext}"
    if have and have.meta["sha256"] == digest:
        file = have.path.name  # unchanged upstream: keep one copy, record the new retrieval time
    else:
        (folder / file).write_bytes(data)
    meta = {
        "source": source,
        "url": url,
        "query": query,
        "license": source_info(source)["license"],
        "retrieved_at": stamp,
        "file": file,
        "bytes": len(data),
        "sha256": digest,
        **extra,
    }
    (folder / f"{Path(file).stem}.meta.json").write_text(json.dumps(meta, indent=1))
    _log(f"{source}/{name}", _ok(meta))
    return Cached(folder / file, meta)


def _ok(meta: dict) -> dict:
    return {"status": "substitute" if "substitution" in meta else "ok", **meta}


def _short(exc: Exception) -> str:
    text = f"{type(exc).__name__}: {exc}"
    if "403 Forbidden" in text and "Tunnel" in text or "ProxyError" in text:
        return "blocked by this machine's network policy"
    return text[:200]


def http_get(url: str, params: dict | None = None, timeout: int = 180) -> bytes:
    response = requests.get(url, params=params, timeout=timeout, headers={"User-Agent": USER_AGENT})
    response.raise_for_status()
    return response.content
