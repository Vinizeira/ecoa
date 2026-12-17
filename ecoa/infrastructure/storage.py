"""
Persistent transcript history for Ecoa.

`HistoryStore` keeps every *final* transcript in a small SQLite database so the
user can browse, search and export what they dictated.

Design notes
------------
* One connection is shared by every thread (``check_same_thread=False``) and
  serialised with a ``threading.Lock``. SQLite connections are not safe for
  concurrent use, and the write rate here (one row per utterance) is far too
  low for a connection pool to be worth it.
* The journal runs in WAL mode: readers (e.g. a history window) never block the
  inference thread's writes, and a crash cannot corrupt the database.
* Full-text search uses an FTS5 index when the SQLite build ships it (CPython's
  bundled SQLite does on Windows and most Linux distros). Otherwise search
  falls back to a plain ``LIKE`` scan, which is fine for a personal history.
* Storage failures are logged and reported through return values (``-1`` /
  empty lists) instead of raising: losing a history row must never take down
  the real-time pipeline.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # only for annotations: keeps this module free of numpy at runtime
    from ecoa.application.contracts import TranscriptEvent

log = logging.getLogger(__name__)

#: uncopied entries are permanently deleted this many seconds after they were created
EXPIRY_S = 15 * 60

_COLUMNS = ("id", "created_at", "text", "language", "mode", "audio_s", "latency_ms", "rtf")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at  REAL    NOT NULL,          -- wall clock (time.time()) of the event
    text        TEXT    NOT NULL,
    language    TEXT,
    mode        TEXT    NOT NULL,          -- "overlay" | "typing"
    audio_s     REAL    NOT NULL DEFAULT 0,
    latency_ms  REAL    NOT NULL DEFAULT 0,
    rtf         REAL    NOT NULL DEFAULT 0,
    kept        INTEGER NOT NULL DEFAULT 1   -- 0 = auto-deleted after EXPIRY_S unless copied
);
CREATE INDEX IF NOT EXISTS idx_history_created_at ON history(created_at);
"""

# External-content FTS5 table: the text lives only once (in `history`); the
# triggers keep the inverted index in step with inserts, deletes and updates.
_FTS_TRIGGERS = """
CREATE TRIGGER IF NOT EXISTS history_ai AFTER INSERT ON history BEGIN
    INSERT INTO history_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS history_ad AFTER DELETE ON history BEGIN
    INSERT INTO history_fts(history_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;
CREATE TRIGGER IF NOT EXISTS history_au AFTER UPDATE OF text ON history BEGIN
    INSERT INTO history_fts(history_fts, rowid, text) VALUES ('delete', old.id, old.text);
    INSERT INTO history_fts(rowid, text) VALUES (new.id, new.text);
END;
"""

# Tokenizers to try, best first. "remove_diacritics 2" lets "acao" match "ação",
# which matters for Portuguese; it needs SQLite >= 3.27, hence the fallback.
_FTS_TOKENIZERS = ("unicode61 remove_diacritics 2", "unicode61")

_WORD_RE = re.compile(r"\w+", re.UNICODE)


class HistoryStore:
    """Thread-safe SQLite store of final transcripts."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self._lock = threading.Lock()
        self._closed = False
        self.fts_enabled = False

        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)

        # isolation_level=None -> autocommit; we open explicit transactions where
        # several statements must be atomic.
        self._conn = sqlite3.connect(
            str(self.db_path), check_same_thread=False, isolation_level=None, timeout=5.0
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._init_schema()

    # ------------------------------------------------------------------ setup
    def _init_schema(self) -> None:
        cur = self._conn.cursor()
        try:
            cur.execute("PRAGMA journal_mode=WAL")
            # NORMAL is durable enough under WAL (a power cut can lose the last
            # transaction, never corrupt the file) and avoids an fsync per row.
            cur.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.Error as exc:  # e.g. read-only media: keep going in default mode
            log.warning("could not enable WAL on %s: %s", self.db_path, exc)
        cur.executescript(_SCHEMA)
        if not any(r[1] == "kept" for r in cur.execute("PRAGMA table_info(history)")):
            # Old database: rows that already exist count as kept (DEFAULT 1), nothing is lost.
            cur.execute("ALTER TABLE history ADD COLUMN kept INTEGER NOT NULL DEFAULT 1")
        self.fts_enabled = self._init_fts(cur)
        log.info("history store at %s (search: %s)", self.db_path,
                 "fts5" if self.fts_enabled else "LIKE")

    def _init_fts(self, cur: sqlite3.Cursor) -> bool:
        """Create the FTS5 index if this SQLite build supports it."""
        existed = cur.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='history_fts'"
        ).fetchone() is not None
        if not existed:
            for tokenizer in _FTS_TOKENIZERS:
                try:
                    cur.execute(
                        "CREATE VIRTUAL TABLE history_fts USING fts5("
                        f"text, content='history', content_rowid='id', tokenize='{tokenizer}')"
                    )
                    break
                except sqlite3.OperationalError as exc:
                    log.debug("fts5 with tokenizer %r unavailable: %s", tokenizer, exc)
            else:
                return False
        try:
            cur.executescript(_FTS_TRIGGERS)
            if not existed:
                # Index rows written before FTS existed (e.g. DB created by a
                # build without FTS5, or an older app version).
                cur.execute("INSERT INTO history_fts(history_fts) VALUES ('rebuild')")
        except sqlite3.Error as exc:
            log.warning("fts5 index setup failed, using LIKE search: %s", exc)
            return False
        return True

    # ------------------------------------------------------------------ API
    def add(self, ev: TranscriptEvent, mode: str, *, keep: bool = False) -> int:
        """Insert one final transcript. Returns the new row id, or -1 on failure."""
        with self._lock:
            if self._closed:
                log.warning("HistoryStore.add() after close(); dropping row")
                return -1
            try:
                cur = self._conn.execute(
                    "INSERT INTO history (created_at, text, language, mode, audio_s, latency_ms, rtf, kept)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        float(ev.created_at),
                        ev.text,
                        ev.language,
                        mode,
                        float(ev.audio_s),
                        float(ev.latency_ms),
                        float(ev.rtf),
                        int(keep),
                    ),
                )
                return int(cur.lastrowid or -1)
            except sqlite3.Error as exc:
                log.error("failed to store transcript: %s", exc)
                return -1

    def replace_texts(self, updates: tuple[tuple[float, str], ...] | list[tuple[float, str]]) -> bool:
        """Atomically update several final rows, rolling back if any target is missing."""
        with self._lock:
            if self._closed:
                return False
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                for created_at, text in updates:
                    cur = self._conn.execute(
                        "UPDATE history SET text = ? WHERE id = ("
                        "SELECT id FROM history WHERE created_at = ? ORDER BY id DESC LIMIT 1)",
                        (str(text), float(created_at)),
                    )
                    if not cur.rowcount:
                        self._conn.execute("ROLLBACK")
                        return False
                self._conn.execute("COMMIT")
                return True
            except sqlite3.Error as exc:
                try:
                    self._conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                log.error("failed to replace transcript: %s", exc)
                return False

    def clear_all(self) -> None:
        """Permanently remove every transcript from history."""
        self._exec("DELETE FROM history", ())

    def keep(self, created_at: float) -> None:
        """Mark the entry created at `created_at` as copied: it is never auto-deleted."""
        self._exec("UPDATE history SET kept = 1 WHERE created_at = ?", (float(created_at),))

    def purge_expired(self, now: float | None = None) -> list[float]:
        """Permanently delete uncopied rows older than EXPIRY_S. Returns their `created_at`."""
        cutoff = (time.time() if now is None else now) - EXPIRY_S
        rows = self._query("SELECT created_at FROM history WHERE kept = 0 AND created_at < ?",
                           (cutoff,))
        if rows:
            self._exec("DELETE FROM history WHERE kept = 0 AND created_at < ?", (cutoff,))
        return [r["created_at"] for r in rows]

    def recent(self, limit: int = 50) -> list[dict]:
        """Newest-first list of rows as dicts."""
        return self._query(
            f"SELECT {', '.join(_COLUMNS)} FROM history WHERE text <> ''"
            " ORDER BY created_at DESC, id DESC LIMIT ?",
            (max(0, int(limit)),),
        )

    def search(self, query: str, limit: int = 50) -> list[dict]:
        """Rows whose text matches every word of `query` (prefix match), newest first."""
        words = _WORD_RE.findall(query or "")
        if not words:
            return []
        limit = max(0, int(limit))
        if self.fts_enabled:
            # Quote every token so user input can never be parsed as FTS syntax
            # (AND/OR/NEAR, column filters, stray quotes) and add `*` for prefix
            # matching while the user is still typing.
            match = " ".join('"' + w.replace('"', '""') + '"*' for w in words)
            cols = ", ".join(f"h.{c}" for c in _COLUMNS)
            rows = self._query(
                f"SELECT {cols} FROM history_fts f JOIN history h ON h.id = f.rowid"
                " WHERE history_fts MATCH ? AND h.text <> '' ORDER BY h.created_at DESC, h.id DESC LIMIT ?",
                (match, limit),
                swallow=False,
            )
            if rows is not None:
                return rows
            # fall through to LIKE if the FTS query failed for any reason
        clauses = " AND ".join("text LIKE ? ESCAPE '\\'" for _ in words)
        params: list[Any] = [f"%{_escape_like(w)}%" for w in words]
        params.append(limit)
        return self._query(
            f"SELECT {', '.join(_COLUMNS)} FROM history WHERE text <> '' AND {clauses}"
            " ORDER BY created_at DESC, id DESC LIMIT ?",
            tuple(params),
        )

    def export_json(self, path: Path) -> int:
        """Write the whole history (oldest first) as a JSON array. Returns the row count."""
        rows = self._query(
            f"SELECT {', '.join(_COLUMNS)} FROM history WHERE text <> '' ORDER BY created_at ASC, id ASC", ()
        )
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Write to a temp file in the same directory and atomically replace, so a
        # crash mid-export never leaves a truncated file behind.
        fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(rows, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        log.info("exported %d history rows to %s", len(rows), path)
        return len(rows)

    def close(self) -> None:
        """Close the connection. Safe to call more than once."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._conn.close()
            except sqlite3.Error as exc:
                log.warning("error closing history db: %s", exc)

    # ------------------------------------------------------------------ helpers
    def _query(self, sql: str, params: tuple, swallow: bool = True) -> Any:
        """Run a SELECT under the lock. On error: [] if `swallow`, else None."""
        with self._lock:
            if self._closed:
                log.warning("HistoryStore query after close()")
                return [] if swallow else None
            try:
                return [dict(r) for r in self._conn.execute(sql, params).fetchall()]
            except sqlite3.Error as exc:
                log.error("history query failed: %s", exc)
                return [] if swallow else None

    def _exec(self, sql: str, params: tuple) -> None:
        with self._lock:
            if self._closed:
                return
            try:
                self._conn.execute(sql, params)
            except sqlite3.Error as exc:
                log.error("history write failed: %s", exc)

    def __enter__(self) -> "HistoryStore":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def _escape_like(s: str) -> str:
    """Escape LIKE wildcards so user text is matched literally."""
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# ---------------------------------------------------------------------- self-test
if __name__ == "__main__":
    import time
    from dataclasses import dataclass

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    @dataclass
    class _Ev:  # duck-typed stand-in for TranscriptEvent (no numpy needed)
        text: str
        language: str | None = "pt"
        latency_ms: float = 120.0
        rtf: float = 0.2
        audio_s: float = 2.0
        created_at: float = 0.0

    with tempfile.TemporaryDirectory() as d:
        db = Path(d) / "sub" / "history.sqlite3"
        store = HistoryStore(db)
        t0 = time.time()
        ids = [
            store.add(_Ev("Olá, isto é uma ação de teste.", created_at=t0), "typing"),
            store.add(_Ev("Hello world, testing 100% coverage_here.", "en", created_at=t0 + 1), "overlay"),
            store.add(_Ev("Outra frase qualquer.", created_at=t0 + 2), "overlay"),
        ]
        assert ids == [1, 2, 3], ids

        rec = store.recent(2)
        assert [r["id"] for r in rec] == [3, 2], rec
        assert set(rec[0]) == set(_COLUMNS)

        assert [r["id"] for r in store.search("hello")] == [2]
        assert [r["id"] for r in store.search("test")] == [2, 1]          # prefix match
        assert [r["id"] for r in store.search("frase outra")] == [3]       # all words, any order
        assert store.search("") == [] and store.search("   ") == []
        assert store.search("inexistente") == []
        assert store.search('"OR (*') == []                                 # FTS syntax is neutralised
        if store.fts_enabled:
            assert [r["id"] for r in store.search("acao")] == [1]           # diacritics folded

        # Exercise the LIKE fallback explicitly.
        store.fts_enabled = False
        assert [r["id"] for r in store.search("100%")] == [2]
        assert [r["id"] for r in store.search("coverage_here")] == [2]
        assert [r["id"] for r in store.search("ação")] == [1]
        store.fts_enabled = True

        out = Path(d) / "export" / "history.json"
        n = store.export_json(out)
        data = json.loads(out.read_text(encoding="utf-8"))
        assert n == 3 and [r["id"] for r in data] == [1, 2, 3]
        assert "ação" in out.read_text(encoding="utf-8")                   # ensure_ascii=False
        store.close()
        store.close()                                                       # idempotent
        assert store.add(_Ev("late"), "typing") == -1

        # Reopen: data persists and the FTS index is reused.
        with HistoryStore(db) as again:
            assert len(again.recent()) == 3
            assert [r["id"] for r in again.search("hello")] == [2]
        print(f"storage self-test OK (fts5={store.fts_enabled})")
