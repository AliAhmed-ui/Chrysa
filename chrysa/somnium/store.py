"""The intelligence database (``somnium.db``): the analysis queue, checkpoints and results.

It is a separate SQLite file next to ``chrysa.db`` so that nothing Somnium does - a migration, a
damaged file, a long write - can stand between Chrysa and its Library. Rows refer to Library items by
``media.id`` (stable: SQLite AUTOINCREMENT never reuses one) and to *content* by fingerprint, so a
renamed or moved file keeps what was learned about it, and two copies of one film are analysed once.

Regenerable data (frames, checkpoints, probe results) lives in ``assets``/``stages``/``frames`` and may
be thrown away at any time; nothing a person created is stored in those tables.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import threading
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from ..database import _statements

SCHEMA_VERSION = 1

# Item states, as shown in Settings ▸ Somnium ▸ Analysis Queue.
PENDING = "pending"          # registered, not looked at yet
SCHEDULED = "scheduled"      # handed to the worker, not started
ANALYZING = "analyzing"
PARTIAL = "partial"          # some stages done; interrupted or waiting for its turn again
PAUSED = "paused"            # analysis of this item is on hold (resource policy or Paused mode)
COMPLETED = "completed"
FAILED = "failed"
STALE = "stale"              # requires reanalysis: the file changed, or the user asked for it
STATES = (PENDING, SCHEDULED, ANALYZING, PARTIAL, PAUSED, COMPLETED, FAILED, STALE)
WAITING = (PENDING, PARTIAL, STALE, PAUSED, SCHEDULED, ANALYZING)  # still has work to do

_SCHEMA = """
-- One row per distinct content (identified by fingerprint), whatever it is called or wherever it lives.
CREATE TABLE IF NOT EXISTS assets (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    fingerprint    TEXT NOT NULL UNIQUE,
    size           INTEGER NOT NULL,
    duration       REAL NOT NULL DEFAULT 0,
    width          INTEGER NOT NULL DEFAULT 0,
    height         INTEGER NOT NULL DEFAULT 0,
    video_codec    TEXT,
    hdr            INTEGER NOT NULL DEFAULT 0,
    probe          TEXT NOT NULL,             -- the worker's probe result (JSON): streams, subtitles, chapters
    probe_version  INTEGER NOT NULL,
    hero_path      TEXT,                      -- the best frame again, screen-wide (stage "frames")
    hero_time      REAL,
    created_at     REAL NOT NULL,
    updated_at     REAL NOT NULL
);

-- The Library items Somnium knows about (media_id = chrysa.db media.id; a separate file, so no foreign key).
CREATE TABLE IF NOT EXISTS items (
    media_id       INTEGER PRIMARY KEY,
    asset_id       INTEGER REFERENCES assets(id) ON DELETE SET NULL,
    path           TEXT NOT NULL,
    size           INTEGER NOT NULL,
    mtime          REAL NOT NULL,
    kind           TEXT NOT NULL,
    title          TEXT NOT NULL,
    state          TEXT NOT NULL,
    priority       INTEGER NOT NULL DEFAULT 0,
    attempts       INTEGER NOT NULL DEFAULT 0,  -- failed or crashed tries since the last success
    error_code     TEXT,
    error          TEXT,
    retry_after    REAL NOT NULL DEFAULT 0,
    registered_at  REAL NOT NULL,
    updated_at     REAL NOT NULL,
    completed_at   REAL
);
CREATE INDEX IF NOT EXISTS items_queue ON items(state, priority DESC, registered_at);
CREATE INDEX IF NOT EXISTS items_asset ON items(asset_id);

-- Progress of each analysis stage of each asset: independently recoverable, and re-run only when that
-- stage's algorithm version moves on.
CREATE TABLE IF NOT EXISTS stages (
    asset_id       INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    stage          TEXT NOT NULL,
    state          TEXT NOT NULL,             -- running | done | failed
    version        INTEGER NOT NULL,
    cursor         TEXT,                      -- the worker's last checkpoint (JSON), handed back to resume
    summary        TEXT,                      -- small JSON outcome (candidate and rejection counts)
    updated_at     REAL NOT NULL,
    PRIMARY KEY (asset_id, stage)
);

-- Representative frames chosen by the worker (stage "frames"). Pixel measurements only.
CREATE TABLE IF NOT EXISTS frames (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id       INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    time           REAL NOT NULL,
    path           TEXT NOT NULL,
    width          INTEGER NOT NULL,
    height         INTEGER NOT NULL,
    luma           REAL NOT NULL,
    contrast       REAL NOT NULL,
    sharpness      REAL NOT NULL,
    colourfulness  REAL NOT NULL,
    warmth         REAL NOT NULL,
    appeal         REAL NOT NULL,
    palette        TEXT NOT NULL,             -- JSON [{"rgb": "#rrggbb", "share": 0.31}, ...]
    version        INTEGER NOT NULL,
    UNIQUE (asset_id, time)
);
CREATE INDEX IF NOT EXISTS frames_by_asset ON frames(asset_id, time);
"""


@dataclass(frozen=True, slots=True)
class MediaRef:
    """What Somnium needs to know about a Library item to queue it."""

    media_id: int
    path: str
    size: int
    mtime: float
    kind: str
    title: str
    priority: int = 0


@dataclass(slots=True)
class Item:
    media_id: int
    asset_id: int | None
    path: str
    size: int
    mtime: float
    kind: str
    title: str
    state: str
    priority: int
    attempts: int
    error_code: str | None
    error: str | None
    retry_after: float
    completed_at: float | None


@dataclass(slots=True)
class Frame:
    id: int
    asset_id: int
    media_id: int
    title: str
    kind: str
    time: float
    path: str
    width: int
    height: int
    luma: float
    contrast: float
    colourfulness: float
    warmth: float
    appeal: float
    palette: list[dict]
    duration: float
    hero_path: str | None = None   # a screen-wide rendering of this asset's best frame
    hero_time: float | None = None


@dataclass(slots=True)
class StudiedTitle:
    """A Library item whose frames are ready, for Somnium's rows."""

    media_id: int
    title: str
    kind: str
    frame_count: int
    completed_at: float
    duration: float


class SomniumStore:
    """``somnium.db`` with one lazily opened connection per thread (the Library's pattern)."""

    def __init__(self, path: str | Path, frames_dir: str | Path) -> None:
        self.path = Path(path)
        self.frames_dir = Path(frames_dir)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._migrate()

    # ------------------------------------------------------------ plumbing

    def connection(self) -> sqlite3.Connection:
        con = getattr(self._local, "con", None)
        if con is None:
            con = sqlite3.connect(self.path, timeout=30.0, isolation_level=None)
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA foreign_keys = ON")
            con.execute("PRAGMA journal_mode = WAL")
            con.execute("PRAGMA synchronous = NORMAL")  # regenerable data: durability of the last write is not worth an fsync each
            con.execute("PRAGMA busy_timeout = 30000")
            self._local.con = con
        return con

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        con = self.connection()
        con.execute("BEGIN IMMEDIATE")
        try:
            yield con
        except BaseException:
            con.execute("ROLLBACK")
            raise
        else:
            con.execute("COMMIT")

    def close(self) -> None:
        con = getattr(self._local, "con", None)
        if con is not None:
            con.close()
            self._local.con = None

    def _migrate(self) -> None:
        con = self.connection()
        version = con.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError(f"{self.path} was written by a newer Chrysa (Somnium schema {version}).")
        if version < SCHEMA_VERSION:
            with self.transaction() as tx:
                for statement in _statements(_SCHEMA):
                    tx.execute(statement)
                tx.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def asset_dir(self, fingerprint: str) -> Path:
        """Where an asset's frames live: ``frames/<2 hex>/<fingerprint>``."""
        return self.frames_dir / fingerprint[3:5] / fingerprint

    # ------------------------------------------------------------ the queue

    def sync(self, refs: Iterable[MediaRef], now: float | None = None) -> dict[str, int]:
        """Bring the queue in line with the Library: add new items, notice changed files, drop removed ones.

        Returns counts of what changed. Never touches assets or frames: a removed item's analysis is
        kept, so the same file coming back (a drive reconnected, a re-download) is recognised by its
        fingerprint instead of being analysed again.
        """
        now = time.time() if now is None else now
        refs = [r for r in refs if "/.chrysa-incoming/" not in r.path.replace("\\", "/")]  # never quarantine
        added = changed = moved = removed = 0
        with self.transaction() as tx:
            known = {row["media_id"]: row for row in tx.execute("SELECT * FROM items")}
            for ref in refs:
                row = known.pop(ref.media_id, None)
                if row is None:
                    tx.execute(
                        "INSERT INTO items (media_id, path, size, mtime, kind, title, state, priority, registered_at,"
                        " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (ref.media_id, ref.path, ref.size, ref.mtime, ref.kind, ref.title, PENDING, ref.priority,
                         now, now),
                    )
                    added += 1
                elif row["size"] != ref.size or abs(row["mtime"] - ref.mtime) > 1e-3:
                    # Different bytes, probably: probe again. If the fingerprint is unchanged everything is kept.
                    tx.execute(
                        "UPDATE items SET path = ?, size = ?, mtime = ?, kind = ?, title = ?, state = ?, attempts = 0,"
                        " error_code = NULL, error = NULL, retry_after = 0, updated_at = ? WHERE media_id = ?",
                        (ref.path, ref.size, ref.mtime, ref.kind, ref.title, STALE, now, ref.media_id),
                    )
                    changed += 1
                elif row["path"] != ref.path or row["title"] != ref.title or row["kind"] != ref.kind:
                    tx.execute(
                        "UPDATE items SET path = ?, kind = ?, title = ?, updated_at = ? WHERE media_id = ?",
                        (ref.path, ref.kind, ref.title, now, ref.media_id),
                    )
                    moved += row["path"] != ref.path
                    if row["state"] == FAILED and row["error_code"] == "missing_file":
                        tx.execute("UPDATE items SET state = ?, attempts = 0 WHERE media_id = ?", (PENDING, ref.media_id))
            for media_id in known:
                tx.execute("DELETE FROM items WHERE media_id = ?", (media_id,))
                removed += 1
        return {"added": added, "changed": changed, "moved": moved, "removed": removed}

    def retry_missing(self, exists=None) -> int:
        """Items that failed because their file was absent go back in the queue once it is there again."""
        import os

        exists = exists or os.path.isfile
        rows = self.connection().execute(
            "SELECT media_id, path FROM items WHERE state = ? AND error_code = 'missing_file'", (FAILED,)
        ).fetchall()
        back = [row["media_id"] for row in rows if exists(row["path"])]
        if back:
            with self.transaction() as tx:
                tx.executemany("UPDATE items SET state = ?, attempts = 0, error_code = NULL, error = NULL"
                               " WHERE media_id = ?", [(PENDING, m) for m in back])
        return len(back)

    def next_item(self, now: float | None = None) -> Item | None:
        """The next item with work left, highest priority first; failed items wait out their back-off."""
        now = time.time() if now is None else now
        row = self.connection().execute(
            "SELECT * FROM items WHERE state IN (?, ?, ?, ?, ?, ?) AND retry_after <= ?"
            " ORDER BY CASE state WHEN ? THEN 0 WHEN ? THEN 0 WHEN ? THEN 1 ELSE 2 END,"
            " priority DESC, registered_at, media_id LIMIT 1",
            (*WAITING, now, ANALYZING, PAUSED, PARTIAL),
        ).fetchone()
        return _item(row) if row else None

    def item(self, media_id: int) -> Item | None:
        row = self.connection().execute("SELECT * FROM items WHERE media_id = ?", (media_id,)).fetchone()
        return _item(row) if row else None

    def items(self, states: Iterable[str] | None = None, limit: int = 500) -> list[Item]:
        if states:
            states = tuple(states)
            marks = ", ".join("?" * len(states))
            rows = self.connection().execute(
                f"SELECT * FROM items WHERE state IN ({marks}) ORDER BY priority DESC, registered_at LIMIT ?",
                (*states, limit),
            )
        else:
            rows = self.connection().execute(
                "SELECT * FROM items ORDER BY CASE state WHEN 'analyzing' THEN 0 WHEN 'paused' THEN 1 ELSE 2 END,"
                " priority DESC, registered_at LIMIT ?", (limit,),
            )
        return [_item(row) for row in rows]

    def set_state(self, media_id: int, state: str, *, error_code: str | None = None, error: str | None = None,
                  attempt: bool = False, retry_after: float = 0.0) -> None:
        now = time.time()
        con = self.connection()
        if state == COMPLETED:
            con.execute(
                "UPDATE items SET state = ?, attempts = 0, error_code = NULL, error = NULL, retry_after = 0,"
                " updated_at = ?, completed_at = ? WHERE media_id = ?",
                (state, now, now, media_id),
            )
        else:
            con.execute(
                "UPDATE items SET state = ?, error_code = ?, error = ?, attempts = attempts + ?, retry_after = ?,"
                " updated_at = ? WHERE media_id = ?",
                (state, error_code, error, 1 if attempt else 0, retry_after, now, media_id),
            )

    def hold_active(self, state: str = PAUSED) -> None:
        """Items left mid-analysis (shutdown, a crash) are marked as on hold; they resume from their checkpoints."""
        self.connection().execute(
            "UPDATE items SET state = ?, updated_at = ? WHERE state IN (?, ?)",
            (state, time.time(), ANALYZING, SCHEDULED),
        )

    def request_reanalysis(self, media_id: int | None = None) -> int:
        """Analyse again from scratch: one item, or (None) everything. Frames are regenerated, not deleted first."""
        with self.transaction() as tx:
            if media_id is None:
                assets = [r[0] for r in tx.execute("SELECT DISTINCT asset_id FROM items WHERE asset_id IS NOT NULL")]
                count = tx.execute(
                    "UPDATE items SET state = ?, attempts = 0, error_code = NULL, error = NULL, retry_after = 0",
                    (STALE,),
                ).rowcount
            else:
                assets = [r[0] for r in tx.execute("SELECT asset_id FROM items WHERE media_id = ? AND asset_id IS NOT NULL",
                                                   (media_id,))]
                count = tx.execute(
                    "UPDATE items SET state = ?, attempts = 0, error_code = NULL, error = NULL, retry_after = 0"
                    " WHERE media_id = ?", (STALE, media_id),
                ).rowcount
            tx.executemany("DELETE FROM stages WHERE asset_id = ?", [(a,) for a in assets])
        return count

    def counts(self) -> dict[str, int]:
        counts = dict.fromkeys(STATES, 0)
        for row in self.connection().execute("SELECT state, COUNT(*) FROM items GROUP BY state"):
            counts[row[0]] = row[1]
        counts["total"] = sum(counts[s] for s in STATES)
        return counts

    # ------------------------------------------------------------ results

    def record_probe(self, media_id: int, probe: dict, version: int) -> int:
        """Store a probe result and link the item to its asset (found by fingerprint, or created)."""
        now = time.time()
        fingerprint = probe["fingerprint"]
        with self.transaction() as tx:
            row = tx.execute("SELECT id FROM assets WHERE fingerprint = ?", (fingerprint,)).fetchone()
            values = (int(probe.get("size") or 0), float(probe.get("duration") or 0), int(probe.get("width") or 0),
                      int(probe.get("height") or 0), probe.get("video_codec"), int(bool(probe.get("hdr"))),
                      json.dumps(probe, separators=(",", ":")), version, now)
            if row is None:
                asset_id = tx.execute(
                    "INSERT INTO assets (size, duration, width, height, video_codec, hdr, probe, probe_version,"
                    " updated_at, fingerprint, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (*values, fingerprint, now),
                ).lastrowid
            else:
                asset_id = row[0]
                tx.execute(
                    "UPDATE assets SET size = ?, duration = ?, width = ?, height = ?, video_codec = ?, hdr = ?,"
                    " probe = ?, probe_version = ?, updated_at = ? WHERE id = ?",
                    (*values, asset_id),
                )
            tx.execute("INSERT INTO stages (asset_id, stage, state, version, updated_at) VALUES (?, 'probe', 'done', ?, ?)"
                       " ON CONFLICT(asset_id, stage) DO UPDATE SET state = 'done', version = excluded.version,"
                       " cursor = NULL, updated_at = excluded.updated_at", (asset_id, version, now))
            tx.execute("UPDATE items SET asset_id = ?, updated_at = ? WHERE media_id = ?", (asset_id, now, media_id))
        return asset_id

    def asset_probe(self, asset_id: int) -> dict | None:
        row = self.connection().execute("SELECT probe FROM assets WHERE id = ?", (asset_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def asset_fingerprint(self, asset_id: int) -> str | None:
        row = self.connection().execute("SELECT fingerprint FROM assets WHERE id = ?", (asset_id,)).fetchone()
        return row[0] if row else None

    def stage_versions(self, asset_id: int) -> dict[str, tuple[str, int]]:
        """stage -> (state, version) for an asset."""
        rows = self.connection().execute("SELECT stage, state, version FROM stages WHERE asset_id = ?", (asset_id,))
        return {row["stage"]: (row["state"], row["version"]) for row in rows}

    def cursor(self, asset_id: int, stage: str, version: int) -> dict | None:
        """The checkpoint to resume ``stage`` from (only one written by the same algorithm version)."""
        row = self.connection().execute(
            "SELECT cursor FROM stages WHERE asset_id = ? AND stage = ? AND version = ? AND state = 'running'",
            (asset_id, stage, version),
        ).fetchone()
        return json.loads(row[0]) if row and row[0] else None

    def save_checkpoint(self, asset_id: int, stage: str, version: int, cursor: dict) -> None:
        self.connection().execute(
            "INSERT INTO stages (asset_id, stage, state, version, cursor, updated_at) VALUES (?, ?, 'running', ?, ?, ?)"
            " ON CONFLICT(asset_id, stage) DO UPDATE SET state = 'running', version = excluded.version,"
            " cursor = excluded.cursor, updated_at = excluded.updated_at",
            (asset_id, stage, version, json.dumps(cursor, separators=(",", ":")), time.time()),
        )

    def record_frames(self, asset_id: int, version: int, result: dict) -> int:
        """Replace an asset's frames with a finished ``frames`` stage result, atomically."""
        now = time.time()
        frames = result.get("frames", [])
        summary = {k: result.get(k) for k in ("candidates", "usable", "rejected")}
        with self.transaction() as tx:
            tx.execute("DELETE FROM frames WHERE asset_id = ?", (asset_id,))
            tx.executemany(
                "INSERT INTO frames (asset_id, time, path, width, height, luma, contrast, sharpness, colourfulness,"
                " warmth, appeal, palette, version) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(asset_id, f["time"], f["path"], f["width"], f["height"], f["luma"], f["contrast"], f["sharpness"],
                  f["colourfulness"], f["warmth"], f["appeal"], json.dumps(f.get("palette", [])), version)
                 for f in frames],
            )
            hero = result.get("hero") or {}
            tx.execute("UPDATE assets SET hero_path = ?, hero_time = ?, updated_at = ? WHERE id = ?",
                       (hero.get("path"), hero.get("time"), now, asset_id))
            tx.execute("INSERT INTO stages (asset_id, stage, state, version, summary, updated_at)"
                       " VALUES (?, 'frames', 'done', ?, ?, ?) ON CONFLICT(asset_id, stage) DO UPDATE SET"
                       " state = 'done', version = excluded.version, cursor = NULL, summary = excluded.summary,"
                       " updated_at = excluded.updated_at", (asset_id, version, json.dumps(summary), now))
        return len(frames)

    # ------------------------------------------------------------ reading, for the UI

    _FRAME_SELECT = (
        "SELECT f.*, i.media_id, i.title, i.kind, a.duration, a.hero_path, a.hero_time FROM frames f JOIN assets a ON a.id = f.asset_id"
        " JOIN items i ON i.asset_id = f.asset_id"
    )

    def frames_for(self, media_id: int) -> list[Frame]:
        rows = self.connection().execute(f"{self._FRAME_SELECT} WHERE i.media_id = ? ORDER BY f.time", (media_id,))
        return [_frame(row) for row in rows]

    def best_frames(self, limit: int = 40) -> list[Frame]:
        """Every analysed item's frames, most appealing first (one entry per Library item and frame)."""
        rows = self.connection().execute(
            f"{self._FRAME_SELECT} WHERE i.state = ? ORDER BY f.appeal DESC LIMIT ?", (COMPLETED, limit),
        )
        return [_frame(row) for row in rows]

    def studied(self, limit: int = 60) -> list[StudiedTitle]:
        """Items whose analysis is complete and produced frames, most recently finished first."""
        rows = self.connection().execute(
            "SELECT i.media_id, i.title, i.kind, i.completed_at, a.duration, COUNT(f.id) AS n FROM items i"
            " JOIN assets a ON a.id = i.asset_id JOIN frames f ON f.asset_id = i.asset_id"
            " WHERE i.state = ? GROUP BY i.media_id ORDER BY i.completed_at DESC LIMIT ?",
            (COMPLETED, limit),
        )
        return [StudiedTitle(r["media_id"], r["title"], r["kind"], r["n"], r["completed_at"] or 0.0, r["duration"])
                for r in rows]

    def cache_bytes(self) -> int:
        """Disk used by regenerable frames."""
        total = 0
        if self.frames_dir.is_dir():
            for path in self.frames_dir.rglob("*.jpg"):
                try:
                    total += path.stat().st_size
                except OSError:
                    pass
        return total

    def clear_cache(self) -> None:
        """Forget every analysis result and its files; the queue starts over. (Nothing user-made lives here.)"""
        with self.transaction() as tx:
            tx.execute("DELETE FROM frames")
            tx.execute("DELETE FROM stages")
            tx.execute("UPDATE items SET asset_id = NULL, state = ?, attempts = 0, error_code = NULL, error = NULL,"
                       " retry_after = 0, completed_at = NULL", (PENDING,))
            tx.execute("DELETE FROM assets")
        shutil.rmtree(self.frames_dir, ignore_errors=True)


def _item(row: sqlite3.Row) -> Item:
    return Item(row["media_id"], row["asset_id"], row["path"], row["size"], row["mtime"], row["kind"], row["title"],
                row["state"], row["priority"], row["attempts"], row["error_code"], row["error"], row["retry_after"],
                row["completed_at"])


def _frame(row: sqlite3.Row) -> Frame:
    return Frame(row["id"], row["asset_id"], row["media_id"], row["title"], row["kind"], row["time"], row["path"],
                 row["width"], row["height"], row["luma"], row["contrast"], row["colourfulness"], row["warmth"],
                 row["appeal"], json.loads(row["palette"] or "[]"), row["duration"], row["hero_path"], row["hero_time"])
