"""History auto-clean: uncopied entries are deleted after 15 min, copied ones are kept."""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from ecoa.infrastructure.storage import EXPIRY_S, HistoryStore


def _ev(text, at):
    return SimpleNamespace(text=text, language="pt", created_at=at, audio_s=1.0,
                           latency_ms=1.0, rtf=0.1)


def test_old_database_rows_are_kept(tmp_path):
    db = tmp_path / "h.sqlite3"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE history (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at REAL NOT NULL,"
                " text TEXT NOT NULL, language TEXT, mode TEXT NOT NULL, audio_s REAL NOT NULL DEFAULT 0,"
                " latency_ms REAL NOT NULL DEFAULT 0, rtf REAL NOT NULL DEFAULT 0)")
    con.execute("INSERT INTO history (created_at, text, mode) VALUES (1.0, 'antigo', 'typing')")
    con.commit()
    con.close()
    with HistoryStore(db) as s:
        assert s.purge_expired() == []
        assert [r["text"] for r in s.recent()] == ["antigo"]


def test_purge_expired_only_uncopied(tmp_path):
    now = time.time()
    old = now - EXPIRY_S - 5
    with HistoryStore(tmp_path / "h.sqlite3") as s:
        s.add(_ev("velho solto", old), "typing")
        s.add(_ev("velho copiado", old + 1), "typing")
        s.add(_ev("novo", now), "typing")
        s.keep(old + 1)
        assert s.purge_expired(now) == [old]
        assert sorted(r["text"] for r in s.recent()) == ["novo", "velho copiado"]
        assert s.search("solto") == []


def test_meeting_history_stays_until_explicit_clear(tmp_path):
    old = time.time() - EXPIRY_S - 5
    with HistoryStore(tmp_path / "h.sqlite3") as s:
        s.add(_ev("trecho da reunião", old), "overlay", keep=True)
        assert s.purge_expired() == []
        assert [r["text"] for r in s.recent()] == ["trecho da reunião"]

        s.clear_all()
        assert s.recent() == []
        assert s.search("reunião") == []


def test_correction_updates_two_rows_atomically_and_hides_empty_residual(tmp_path):
    with HistoryStore(tmp_path / "corrections.sqlite3") as s:
        s.add(_ev("before sentence", 10.0), "overlay")
        s.add(_ev("corrected sentence", 11.0), "overlay")

        assert s.replace_texts([(10.0, "after sentence"), (11.0, "")])
        assert [r["text"] for r in s.recent()] == ["after sentence"]
        assert s.search("before") == []
        assert s.search("after")[0]["text"] == "after sentence"

        assert s.replace_texts([(10.0, "before sentence"), (11.0, "corrected sentence")])
        assert {r["text"] for r in s.recent()} == {"before sentence", "corrected sentence"}
        assert not s.replace_texts([(10.0, "partial"), (99.0, "missing")])
        assert {r["text"] for r in s.recent()} == {"before sentence", "corrected sentence"}


def test_ui_list_drops_purged_cards(app):
    from ecoa.ui.history import HistoryList
    h = HistoryList()
    h.commit_final(1, "um", "pt", 100.0)
    h.commit_final(2, "dois", "pt", 200.0)
    keeps = []
    h.keepRequested.connect(keeps.append)
    h._cards[1].copy_text()
    h.remove_entries([100.0])
    assert h.finals == ["dois"] and len(h._cards) == 1
    assert keeps == [200.0]


def test_meeting_ui_list_keeps_all_cards_until_clear(app, monkeypatch):
    from ecoa.ui.history import HistoryList
    monkeypatch.setattr(HistoryList, "MAX_CARDS", 1)
    h = HistoryList()
    h.retain_until_clear = True
    h.commit_final(1, "um", "pt", 100.0)
    h.commit_final(2, "dois", "pt", 200.0)

    assert h.finals == ["um", "dois"]
    h.clear_all()
    assert h.finals == []
