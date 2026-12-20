"""Mascot one-shot reactions: a pose plays, then the mascot returns to its current base pose.

Offscreen; the reaction timer is fired by hand so the test never waits on the clock.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from ecoa.ui.mascot import MascotView  # noqa: E402


def test_reaction_plays_then_returns_to_base_pose_and_never_covers_error(app):
    m = MascotView(40)
    m.react("laugh")
    assert m.state == "laugh"
    m._reaction_timer.timeout.emit()
    assert m.state == "idle"

    m.apply_app_state("listening")                 # listening starts: brief surprise...
    assert m.state == "surprised"
    m._reaction_timer.timeout.emit()
    assert m.state == "listening"                  # ...then back to the listening base, not idle

    m.apply_app_state("error")
    m.react("love")
    assert m.state == "error"
