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
from .dialogue import Cue

SCHEMA_VERSION = 7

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

-- Dialogue (schema 2): one row per subtitle track that was read, and every cue in an FTS5 index.
-- Only the words and their times are kept, never the subtitle file.
CREATE TABLE IF NOT EXISTS subtitle_tracks (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id       INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    kind           TEXT NOT NULL,             -- embedded | external
    ref            TEXT NOT NULL,             -- stream index, or the file path
    language       TEXT NOT NULL DEFAULT '',
    label          TEXT NOT NULL DEFAULT '',
    cue_count      INTEGER NOT NULL,
    version        INTEGER NOT NULL,
    updated_at     REAL NOT NULL,
    UNIQUE (asset_id, kind, ref)
);
-- Shots (schema 3): where the picture changes, and each shot's mean look (a 64-byte signature) for grouping.
CREATE TABLE IF NOT EXISTS shots (
    asset_id       INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    idx            INTEGER NOT NULL,
    start          REAL NOT NULL,
    end            REAL NOT NULL,
    kind           TEXT NOT NULL,             -- start | cut | fade | dissolve (how this shot began)
    sig            BLOB NOT NULL,
    PRIMARY KEY (asset_id, idx)
) WITHOUT ROWID;
CREATE VIRTUAL TABLE IF NOT EXISTS cues USING fts5(
    text, track_id UNINDEXED, start UNINDEXED, end UNINDEXED,
    tokenize = 'unicode61 remove_diacritics 2', prefix = '2 3'
);
CREATE TABLE IF NOT EXISTS subtitle_ranges (
    track_id       INTEGER PRIMARY KEY REFERENCES subtitle_tracks(id) ON DELETE CASCADE,
    first_cue      INTEGER NOT NULL,
    last_cue       INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS timeline_frames (
    asset_id       INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    time           REAL NOT NULL,
    path           TEXT NOT NULL,
    appeal         REAL NOT NULL,
    PRIMARY KEY (asset_id, time)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS scene_embeddings (
    asset_id       INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    version        INTEGER NOT NULL,
    time           REAL NOT NULL,
    path           TEXT NOT NULL,
    vector         BLOB NOT NULL,
    PRIMARY KEY (asset_id, version, time)
) WITHOUT ROWID;
-- Personal moments survive clearing analysis and deleting regenerable assets.
CREATE TABLE IF NOT EXISTS favourite_moments (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    media_id       INTEGER NOT NULL,
    media_path     TEXT NOT NULL,
    time           REAL NOT NULL,
    end_time       REAL,
    title          TEXT NOT NULL,
    note           TEXT NOT NULL,
    saved_at       REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS curator_feedback (
    media_id       INTEGER PRIMARY KEY,
    vote           INTEGER NOT NULL CHECK (vote IN (-1, 1))
);
CREATE TABLE IF NOT EXISTS curator_sessions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    media_id       INTEGER NOT NULL,
    started        REAL NOT NULL,
    seconds        REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS curator_sessions_recent ON curator_sessions(started DESC);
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


@dataclass(frozen=True, slots=True)
class Shot:
    index: int
    start: float
    end: float
    kind: str
    signature: bytes


@dataclass(frozen=True, slots=True)
class TimelineFrame:
    time: float
    path: str
    appeal: float


@dataclass(frozen=True, slots=True)
class FavouriteMoment:
    id: int
    media_id: int
    media_path: str
    time: float
    end_time: float | None
    title: str
    note: str


@dataclass(frozen=True, slots=True)
class DialogueHit:
    media_id: int
    title: str
    kind: str
    start: float
    end: float
    text: str
    language: str
    generated: bool = False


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
                if 0 < version < 4:
                    tx.execute("INSERT INTO subtitle_ranges SELECT track_id, MIN(rowid), MAX(rowid)"
                               " FROM cues GROUP BY track_id")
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

    def requeue_missing_stage(self, stage: str, version: int, limit: int | None = None) -> int:
        """Completed items that never ran ``stage`` (added after they were analysed) go back to the queue,
        at most ``limit`` of them (one at a time keeps backlog work behind anything new)."""
        with self.transaction() as tx:
            return tx.execute(
                "UPDATE items SET state = ?, updated_at = ? WHERE media_id IN (SELECT media_id FROM items WHERE state = ?"
                " AND asset_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM stages s WHERE s.asset_id = items.asset_id"
                " AND s.stage = ? AND s.state = 'done' AND s.version = ?) ORDER BY priority DESC, media_id LIMIT ?)",
                (PARTIAL, time.time(), COMPLETED, stage, version, -1 if limit is None else limit)).rowcount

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

    # ------------------------------------------------------------ dialogue
    def replace_track(self, asset_id: int, kind: str, ref: str, language: str, label: str, cues, version: int) -> int:
        """Store (or re-store) one subtitle track's cues. Returns the number of cues kept."""
        cues = list(cues)
        with self.transaction() as tx:
            old = tx.execute("SELECT id FROM subtitle_tracks WHERE asset_id = ? AND kind = ? AND ref = ?",
                             (asset_id, kind, ref)).fetchone()
            if old is not None:
                tx.execute("DELETE FROM cues WHERE track_id = ?", (old[0],))
                tx.execute("DELETE FROM subtitle_tracks WHERE id = ?", (old[0],))
            track_id = tx.execute(
                "INSERT INTO subtitle_tracks (asset_id, kind, ref, language, label, cue_count, version, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (asset_id, kind, ref, language, label, len(cues), version, time.time()),
            ).lastrowid
            tx.executemany("INSERT INTO cues (text, track_id, start, end) VALUES (?, ?, ?, ?)",
                           ((c.text, track_id, c.start, c.end) for c in cues))
            if cues:
                last = tx.execute("SELECT MAX(rowid) FROM cues").fetchone()[0]
                tx.execute("INSERT INTO subtitle_ranges VALUES (?, ?, ?)", (track_id, last - len(cues) + 1, last))
        return len(cues)

    def tracks_for(self, asset_id: int) -> list[sqlite3.Row]:
        return self.connection().execute("SELECT * FROM subtitle_tracks WHERE asset_id = ? ORDER BY id", (asset_id,)).fetchall()

    def excerpts_for(self, media_id: int) -> list[Cue]:
        """Fetch one track in time order without scanning the whole library's FTS index."""
        con = self.connection()
        track = con.execute(
            "SELECT t.id, r.first_cue, r.last_cue FROM items i JOIN subtitle_tracks t ON t.asset_id = i.asset_id"
            " JOIN subtitle_ranges r ON t.id = r.track_id WHERE i.media_id = ?"
            " ORDER BY lower(t.language) IN ('en', 'eng', 'english') DESC, t.cue_count DESC, t.id LIMIT 1",
            (media_id,),
        ).fetchone()
        if track is None:
            return []
        return [Cue(row["start"], row["end"], row["text"]) for row in con.execute(
            "SELECT start, end, text FROM cues WHERE rowid BETWEEN ? AND ? AND track_id = ? ORDER BY start",
            (track["first_cue"], track["last_cue"], track["id"]),
        )]

    BROAD = 5000  # more matches than this and ranking them all costs more than it is worth (measured)

    def dialogue_search(self, match: str, limit: int = 50) -> tuple[list[DialogueHit], bool]:
        """Cues matching an FTS5 expression (see ``dialogue.fts_query``), one per moment.

        Returns ``(hits, broad)``. Up to ``BROAD`` matches are ranked by relevance. A query that matches
        more than that ("you", "the") is cut off, unranked, and flagged ``broad`` so the interface can ask
        for more words: bm25 over every match of a common word took ~170 ms on 450k cues, against ~3 ms
        for a few thousand. The same line in two tracks of one title is shown once."""
        con = self.connection()
        matches = con.execute("SELECT COUNT(*) FROM (SELECT 1 FROM cues WHERE cues MATCH ? LIMIT ?)",
                              (match, self.BROAD + 1)).fetchone()[0]
        broad = matches > self.BROAD
        # The FTS query runs first, on its own (joined directly, SQLite may probe the index once per track).
        rows = con.execute(
            "WITH m AS MATERIALIZED (SELECT track_id, start, end, text, "
            + ("0" if broad else "bm25(cues)") + " AS score FROM cues WHERE cues MATCH ?"
            + ("" if broad else " ORDER BY score") + " LIMIT ?)"
            " SELECT i.media_id, i.title, i.kind, m.start, m.end, m.text, t.language, t.asset_id, t.kind AS track_kind"
            " FROM m JOIN subtitle_tracks t ON t.id = m.track_id"
            " JOIN items i ON i.media_id = (SELECT MIN(media_id) FROM items WHERE asset_id = t.asset_id)"
            " ORDER BY m.score, i.title, m.start",
            (match, limit * 4),
        ).fetchall()
        seen: set[tuple[int, int]] = set()
        hits: list[DialogueHit] = []
        for row in rows:
            key = (row["asset_id"], round(row["start"]))
            if key in seen:
                continue
            seen.add(key)
            hits.append(DialogueHit(row["media_id"], row["title"], row["kind"], row["start"], row["end"],
                                    row["text"], row["language"], row["track_kind"] == "generated"))
            if len(hits) >= limit:
                break
        return hits, broad

    def mark_stage(self, asset_id: int, stage: str, version: int, summary: dict | None = None) -> None:
        """Record a stage that ran outside the worker (Python-side) as done."""
        with self.transaction() as tx:
            tx.execute("INSERT INTO stages (asset_id, stage, state, version, summary, updated_at) VALUES (?, ?, 'done', ?, ?, ?)"
                       " ON CONFLICT(asset_id, stage) DO UPDATE SET state = 'done', version = excluded.version,"
                       " cursor = NULL, summary = excluded.summary, updated_at = excluded.updated_at",
                       (asset_id, stage, version, json.dumps(summary) if summary else None, time.time()))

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

    def stage_summary(self, asset_id: int, stage: str) -> dict:
        row = self.connection().execute(
            "SELECT summary FROM stages WHERE asset_id = ? AND stage = ? AND state = 'done'", (asset_id, stage),
        ).fetchone()
        return json.loads(row[0]) if row and row[0] else {}

    def profiles(self, stage: str, version: int) -> dict[int, dict]:
        rows = self.connection().execute(
            "SELECT i.media_id, s.summary FROM stages s JOIN items i ON i.asset_id = s.asset_id"
            " WHERE s.stage = ? AND s.version = ? AND s.state = 'done' AND i.state != ? AND s.summary IS NOT NULL",
            (stage, version, STALE),
        )
        return {row["media_id"]: json.loads(row["summary"]) for row in rows}

    def cursor(self, asset_id: int, stage: str, version: int) -> dict | None:
        """The checkpoint to resume ``stage`` from (only one written by the same algorithm version)."""
        row = self.connection().execute(
            "SELECT cursor FROM stages WHERE asset_id = ? AND stage = ? AND version = ? AND state IN ('running', 'queued')",
            (asset_id, stage, version),
        ).fetchone()
        return json.loads(row[0]) if row and row[0] else None

    def save_checkpoint(self, asset_id: int, stage: str, version: int, cursor: dict) -> None:
        self.connection().execute(
            "INSERT INTO stages (asset_id, stage, state, version, cursor, updated_at) VALUES (?, ?, 'running', ?, ?, ?)"
            " ON CONFLICT(asset_id, stage) DO UPDATE SET state = 'running', version = excluded.version,"
            " cursor = excluded.cursor, updated_at = excluded.updated_at WHERE stages.state != 'cancelled'",
            (asset_id, stage, version, json.dumps(cursor, separators=(",", ":")), time.time()),
        )

    def queue_transcription(self, media_id: int, version: int) -> bool:
        with self.transaction() as tx:
            item = tx.execute("SELECT asset_id FROM items WHERE media_id = ? AND state != ?", (media_id, STALE)).fetchone()
            if item is None or item[0] is None:
                return False
            tx.execute(
                "INSERT INTO stages (asset_id, stage, state, version, updated_at)"
                " VALUES (?, 'transcription', 'queued', ?, ?) ON CONFLICT(asset_id, stage) DO UPDATE SET"
                " state = 'queued', version = excluded.version, updated_at = excluded.updated_at"
                " WHERE stages.state IN ('cancelled', 'failed')", (item[0], version, time.time()),
            )
            tx.execute("UPDATE items SET state = ?, retry_after = 0 WHERE media_id = ? AND state IN (?, ?)",
                       (PARTIAL, media_id, COMPLETED, FAILED))
        return True

    def queued_transcription(self) -> Item | None:
        row = self.connection().execute(
            "SELECT i.* FROM items i JOIN stages s ON s.asset_id = i.asset_id"
            " WHERE s.stage = 'transcription' AND s.state IN ('queued', 'running') AND i.state != ?"
            " ORDER BY s.updated_at, i.media_id LIMIT 1", (STALE,),
        ).fetchone()
        return _item(row) if row else None

    def cancel_transcription(self, asset_id: int) -> None:
        self.connection().execute(
            "UPDATE stages SET state = 'cancelled' WHERE asset_id = ? AND stage = 'transcription'"
            " AND state IN ('queued', 'running')", (asset_id,),
        )

    def transcription_status(self, media_id: int) -> tuple[str, dict]:
        row = self.connection().execute(
            "SELECT s.state, s.summary FROM items i JOIN stages s ON s.asset_id = i.asset_id"
            " WHERE i.media_id = ? AND s.stage = 'transcription'", (media_id,),
        ).fetchone()
        return (row["state"], json.loads(row["summary"] or "{}")) if row else ("", {})

    def fail_transcription(self, asset_id: int, error: str) -> None:
        self.connection().execute(
            "UPDATE stages SET state = 'failed', summary = ?, updated_at = ?"
            " WHERE asset_id = ? AND stage = 'transcription'",
            (json.dumps({"error": error}), time.time(), asset_id),
        )

    def generated_subtitles(self, media_id: int) -> sqlite3.Row | None:
        return self.connection().execute(
            "SELECT t.ref, t.language, t.label FROM items i JOIN subtitle_tracks t ON i.asset_id = t.asset_id"
            " WHERE i.media_id = ? AND i.state != ? AND t.kind = 'generated' AND t.cue_count > 0 LIMIT 1",
            (media_id, STALE),
        ).fetchone()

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

    def record_shots(self, asset_id: int, version: int, result: dict) -> int:
        """Replace an asset's shots with a finished ``shots`` stage result, atomically."""
        rows = []
        for index, shot in enumerate(result.get("shots", [])):
            try:
                signature = bytes.fromhex(shot["g"])
            except (KeyError, ValueError):
                signature = b""
            rows.append((asset_id, index, float(shot["s"]), float(shot["e"]), shot.get("k", "cut"), signature))
        summary = {"shots": len(rows), "samples": result.get("samples"), "fps": result.get("fps"),
                   "empty_segments": result.get("empty_segments", 0), "visual_change": result.get("visual_change")}
        with self.transaction() as tx:
            tx.execute("DELETE FROM shots WHERE asset_id = ?", (asset_id,))
            tx.executemany("INSERT INTO shots (asset_id, idx, start, end, kind, sig) VALUES (?, ?, ?, ?, ?, ?)", rows)
            tx.execute("INSERT INTO stages (asset_id, stage, state, version, summary, updated_at)"
                       " VALUES (?, 'shots', 'done', ?, ?, ?) ON CONFLICT(asset_id, stage) DO UPDATE SET"
                       " state = 'done', version = excluded.version, cursor = NULL, summary = excluded.summary,"
                       " updated_at = excluded.updated_at", (asset_id, version, json.dumps(summary), time.time()))
        return len(rows)

    def shots_for(self, media_id: int) -> list[Shot]:
        rows = self.connection().execute(
            "SELECT s.* FROM shots s JOIN items i ON i.asset_id = s.asset_id WHERE i.media_id = ? ORDER BY s.idx",
            (media_id,))
        return [Shot(r["idx"], r["start"], r["end"], r["kind"], bytes(r["sig"])) for r in rows]

    def record_timeline(self, asset_id: int, version: int, result: dict) -> int:
        samples = result.get("samples", [])
        summary = {"samples": len(samples), "interval": result["interval"]}
        with self.transaction() as tx:
            tx.execute("DELETE FROM timeline_frames WHERE asset_id = ?", (asset_id,))
            tx.executemany("INSERT INTO timeline_frames VALUES (?, ?, ?, ?)",
                           [(asset_id, f["t"], f["path"], f["q"]) for f in samples])
            tx.execute("INSERT INTO stages (asset_id, stage, state, version, summary, updated_at)"
                       " VALUES (?, 'timeline', 'done', ?, ?, ?) ON CONFLICT(asset_id, stage) DO UPDATE SET"
                       " state = 'done', version = excluded.version, cursor = NULL, summary = excluded.summary,"
                       " updated_at = excluded.updated_at", (asset_id, version, json.dumps(summary), time.time()))
        return len(samples)

    def timeline_for(self, media_id: int) -> list[TimelineFrame]:
        rows = self.connection().execute(
            "SELECT f.time, f.path, f.appeal FROM timeline_frames f JOIN items i ON i.asset_id = f.asset_id"
            " WHERE i.media_id = ? ORDER BY f.time", (media_id,),
        )
        return [TimelineFrame(row["time"], row["path"], row["appeal"]) for row in rows]

    def record_embeddings(self, asset_id: int, version: int, vectors: list[tuple[float, str, bytes]],
                          centre: list[float] | None = None) -> None:
        with self.transaction() as tx:
            tx.execute("DELETE FROM scene_embeddings WHERE asset_id = ?", (asset_id,))
            tx.executemany("INSERT INTO scene_embeddings VALUES (?, ?, ?, ?, ?)",
                           [(asset_id, version, time, path, data) for time, path, data in vectors])
            tx.execute("INSERT INTO stages (asset_id, stage, state, version, summary, updated_at)"
                       " VALUES (?, 'vision', 'done', ?, ?, ?) ON CONFLICT(asset_id, stage) DO UPDATE SET"
                       " state = 'done', version = excluded.version, cursor = NULL, summary = excluded.summary,"
                       " updated_at = excluded.updated_at",
                       (asset_id, version, json.dumps({"frames": len(vectors), "centroid": centre}), time.time()))

    def embeddings(self, version: int) -> sqlite3.Cursor:
        return self.connection().execute(
            "SELECT i.media_id, f.time, f.path, f.vector FROM scene_embeddings f"
            " JOIN items i ON i.media_id = (SELECT MIN(media_id) FROM items"
            " WHERE asset_id = f.asset_id AND state != ?) WHERE f.version = ?",
            (STALE, version),
        )

    def embeddings_for(self, media_id: int, version: int) -> list[tuple[float, bytes]]:
        rows = self.connection().execute(
            "SELECT f.time, f.vector FROM scene_embeddings f JOIN items i ON i.asset_id = f.asset_id"
            " WHERE i.media_id = ? AND f.version = ? ORDER BY f.time", (media_id, version),
        )
        return [(row["time"], bytes(row["vector"])) for row in rows]

    def save_moment(self, media_id: int, media_path: str, when: float, end: float | None, title: str, note: str) -> int:
        with self.transaction() as tx:
            return tx.execute(
                "INSERT INTO favourite_moments (media_id, media_path, time, end_time, title, note, saved_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)", (media_id, media_path, when, end, title, note, time.time()),
            ).lastrowid

    def favourite_moments(self) -> list[FavouriteMoment]:
        return [FavouriteMoment(*row) for row in self.connection().execute(
            "SELECT id, media_id, media_path, time, end_time, title, note FROM favourite_moments ORDER BY saved_at DESC",
        )]

    def remove_moment(self, moment_id: int) -> None:
        self.connection().execute("DELETE FROM favourite_moments WHERE id = ?", (moment_id,))

    def set_feedback(self, media_id: int, vote: int) -> None:
        if vote in (-1, 1):
            self.connection().execute("INSERT INTO curator_feedback VALUES (?, ?)"
                                      " ON CONFLICT(media_id) DO UPDATE SET vote = excluded.vote", (media_id, vote))
        else:
            self.connection().execute("DELETE FROM curator_feedback WHERE media_id = ?", (media_id,))

    def curator_feedback(self) -> dict[int, int]:
        return dict(self.connection().execute("SELECT media_id, vote FROM curator_feedback"))

    def save_session(self, media_id: int, started: float, seconds: float) -> None:
        self.connection().execute("INSERT INTO curator_sessions (media_id, started, seconds) VALUES (?, ?, ?)",
                                  (media_id, started, seconds))

    def curator_sessions(self, cutoff: float) -> dict[int, list[tuple[float, float]]]:
        from collections import defaultdict

        sessions = defaultdict(list)
        for media_id, started, seconds in self.connection().execute(
            "SELECT media_id, started, seconds FROM curator_sessions WHERE started >= ? ORDER BY started DESC LIMIT 3000",
            (cutoff,),
        ):
            sessions[media_id].append((started, seconds))
        return sessions

    def clear_preferences(self) -> None:
        with self.transaction() as tx:
            tx.execute("DELETE FROM curator_sessions")
            tx.execute("DELETE FROM curator_feedback")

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
            f"{self._FRAME_SELECT} WHERE i.state != ? ORDER BY f.appeal DESC LIMIT ?", (STALE, limit),
        )
        return [_frame(row) for row in rows]

    def studied(self, limit: int = 60) -> list[StudiedTitle]:
        """Items with representative frames, even while later stages run."""
        rows = self.connection().execute(
            "SELECT i.media_id, i.title, i.kind, s.updated_at, a.duration, COUNT(f.id) AS n FROM items i"
            " JOIN assets a ON a.id = i.asset_id JOIN frames f ON f.asset_id = i.asset_id"
            " JOIN stages s ON s.asset_id = a.id AND s.stage = 'frames' AND s.state = 'done'"
            " WHERE i.state != ? GROUP BY i.media_id ORDER BY s.updated_at DESC LIMIT ?",
            (STALE, limit),
        )
        return [StudiedTitle(r["media_id"], r["title"], r["kind"], r["n"], r["updated_at"], r["duration"])
                for r in rows]

    def cache_bytes(self, directory: Path | None = None) -> int:
        """Disk used by regenerable visual and subtitle files."""
        total = 0
        folder = self.frames_dir if directory is None else directory
        if folder.is_dir():
            for path in folder.rglob("*"):
                if path.suffix not in (".jpg", ".srt", ".mp4"):
                    continue
                try:
                    total += path.stat().st_size
                except OSError:
                    pass
        return total

    def evict_orphaned_cache(self, need: int) -> int:
        """Reclaim regenerable files for content no longer registered in the Library."""
        rows = self.connection().execute(
            "SELECT a.id, a.fingerprint FROM assets a WHERE NOT EXISTS"
            " (SELECT 1 FROM items i WHERE i.asset_id = a.id) ORDER BY a.updated_at",
        ).fetchall()
        freed = 0
        root = self.frames_dir.resolve()
        for asset_id, fingerprint in rows:
            if freed >= need:
                break
            path = self.asset_dir(fingerprint)
            if path.resolve() == root or not path.resolve().is_relative_to(root):
                continue
            size = self.cache_bytes(path)
            if path.is_dir():
                try:
                    shutil.rmtree(path)
                except OSError:
                    continue
            with self.transaction() as tx:
                tx.execute("DELETE FROM cues WHERE track_id IN (SELECT id FROM subtitle_tracks WHERE asset_id = ?)", (asset_id,))
                tx.execute("DELETE FROM assets WHERE id = ?", (asset_id,))
            freed += size
        return freed

    def clear_cache(self) -> None:
        """Forget every analysis result and its files; the queue starts over. (Nothing user-made lives here.)"""
        with self.transaction() as tx:
            tx.execute("DELETE FROM frames")
            tx.execute("DELETE FROM shots")
            tx.execute("DELETE FROM timeline_frames")
            tx.execute("DELETE FROM cues")  # a virtual table: the tracks' CASCADE does not reach it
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
