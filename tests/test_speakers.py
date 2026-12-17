
from __future__ import annotations

import numpy as np

from ecoa.infrastructure.speakers import SpeakerTracker, _Cluster, _cosine, _normalize, read_active_speaker_name


class FakeEmbedder:
    """Deterministic embedder: maps samples to a vector based on signal shape.

    Uses a small spectral fingerprint so different synthetic "voices" (different
    frequency/noise seed) produce different embeddings, while identical signals
    produce identical embeddings.
    """

    def __init__(self):
        self.calls = 0

    def embed(self, samples: np.ndarray) -> np.ndarray:
        self.calls += 1
        s = np.asarray(samples, dtype=np.float32).reshape(-1)
        if s.size == 0:
            return np.zeros(8, dtype=np.float32)
        # Spectral fingerprint (stable for same signal, distinct for different voices).
        spec = np.abs(np.fft.rfft(s))
        # bucket into 8 bands
        bands = np.array_split(spec, 8)
        feats = np.array([float(b.mean()) for b in bands], dtype=np.float32)
        return _normalize(feats)


def _tone(freq: float, seconds: float = 1.0, sr: int = 16000, amp: float = 0.2) -> np.ndarray:
    t = np.arange(int(sr * seconds), dtype=np.float32) / sr
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def _noise(seconds: float = 1.0, sr: int = 16000, seed: int = 0, amp: float = 0.2) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return (amp * rng.standard_normal(int(sr * seconds))).astype(np.float32)


def test_same_voice_gets_same_label():
    embedder = FakeEmbedder()
    t = SpeakerTracker(embedder=embedder, screen_reader=lambda: None)
    a1 = t.label(_tone(220), started_at=1.0)
    a2 = t.label(_tone(220), started_at=2.0)
    assert a1 == "Pessoa 1"
    assert a2 == "Pessoa 1"


def test_different_voices_get_different_labels():
    embedder = FakeEmbedder()
    t = SpeakerTracker(embedder=embedder, screen_reader=lambda: None)
    a = t.label(_tone(220), started_at=1.0)
    b = t.label(_noise(seed=1), started_at=2.0)
    c = t.label(_tone(220), started_at=3.0)
    d = t.label(_noise(seed=1), started_at=4.0)
    assert a == "Pessoa 1"
    assert b == "Pessoa 2"
    assert c == "Pessoa 1"
    assert d == "Pessoa 2"


def test_reset_forgets_voices_and_names():
    embedder = FakeEmbedder()
    names = iter(["Alice", None, None])
    t = SpeakerTracker(embedder=embedder, screen_reader=lambda: next(names, None))
    assert t.label(_tone(220), started_at=1.0) == "Alice"
    t.reset()
    # after reset, same voice is a new cluster and no remembered name
    assert t.label(_tone(220), started_at=10.0) == "Pessoa 1"


def test_screen_name_overrides_cluster_label_by_vote():
    embedder = FakeEmbedder()
    # first two segments for same voice see the screen name, third does not
    names = iter(["Maria", "Maria", None])
    t = SpeakerTracker(embedder=embedder, screen_reader=lambda: next(names, None))
    assert t.label(_tone(300), started_at=1.0) == "Maria"
    assert t.label(_tone(300), started_at=2.0) == "Maria"
    assert t.label(_tone(300), started_at=3.0) == "Maria"


def test_screen_name_vote_majority_wins():
    embedder = FakeEmbedder()
    # conflicting names: Maria, Maria, Joao => Maria wins
    names = iter(["Maria", "Joao", "Maria", None])
    t = SpeakerTracker(embedder=embedder, screen_reader=lambda: next(names, None))
    t.label(_tone(300), started_at=1.0)
    t.label(_tone(300), started_at=2.0)
    t.label(_tone(300), started_at=3.0)
    assert t.label(_tone(300), started_at=4.0) == "Maria"


def test_short_segment_returns_last_label_or_participante():
    embedder = FakeEmbedder()
    t = SpeakerTracker(embedder=embedder, screen_reader=lambda: None)
    # too short (<0.6s default) before any known label
    short = _tone(220, seconds=0.2)
    assert t.label(short, started_at=1.0) == "Participante"
    # establish a label
    assert t.label(_tone(220, seconds=1.0), started_at=2.0) == "Pessoa 1"
    # short segment now falls back to last label
    assert t.label(_tone(440, seconds=0.1), started_at=3.0) == "Pessoa 1"
    # embedder must not have been called for the short segments
    assert embedder.calls == 1


def test_screen_reader_failure_returns_none_and_does_not_break_labeling():
    embedder = FakeEmbedder()

    def boom():
        raise RuntimeError("uia exploded")

    t = SpeakerTracker(embedder=embedder, screen_reader=boom)
    assert t.label(_tone(220), started_at=1.0) == "Pessoa 1"
    assert t.label(_tone(220), started_at=2.0) == "Pessoa 1"


def test_embedder_failure_falls_back_to_last_label():
    class Broken:
        def embed(self, samples):
            raise RuntimeError("boom")

    t = SpeakerTracker(embedder=Broken(), screen_reader=lambda: None)
    assert t.label(_tone(220, seconds=1.0), started_at=1.0) == "Participante"


def test_read_active_speaker_name_respects_budget_and_failures():
    calls = []

    class SlowReader:
        app_name = "slow"
        def read_active_speaker(self, deadline):
            calls.append("slow")
            return None

    class GoodReader:
        app_name = "good"
        def read_active_speaker(self, deadline):
            calls.append("good")
            return "Alice"

    class BadReader:
        app_name = "bad"
        def read_active_speaker(self, deadline):
            calls.append("bad")
            raise RuntimeError("nope")

    # bad reader fails silently, good reader returns name
    name = read_active_speaker_name([BadReader(), GoodReader(), SlowReader()], budget_s=1.0)
    assert name == "Alice"
    assert calls == ["bad", "good"]


def test_read_active_speaker_name_timeout():
    ticks = iter([0.0, 0.2])  # second check already past budget

    def now():
        return next(ticks, 1.0)

    class R:
        app_name = "r"
        def read_active_speaker(self, deadline):
            return "X"

    assert read_active_speaker_name([R()], budget_s=0.1, now=now) is None


def test_cluster_display_name_fallback():
    c = _Cluster(index=3, centroid=np.ones(4, dtype=np.float32))
    assert c.display_name() == "Pessoa 3"
    c.record_name(None)
    assert c.display_name() == "Pessoa 3"
    c.record_name("Bob")
    assert c.display_name() == "Bob"


def test_cosine_and_normalize():
    a = np.array([1.0, 0.0], dtype=np.float32)
    b = np.array([1.0, 0.0], dtype=np.float32)
    c = np.array([0.0, 1.0], dtype=np.float32)
    assert _cosine(a, b) > 0.99
    assert abs(_cosine(a, c)) < 0.01
    n = _normalize(np.array([3.0, 4.0], dtype=np.float32))
    assert abs(float(np.linalg.norm(n)) - 1.0) < 1e-6


def test_label_never_downloads_on_the_transcription_path(monkeypatch):
    import threading
    import time

    import numpy as np

    from ecoa.infrastructure import speakers

    gate = threading.Event()
    calls = []

    def slow_download(_model_dir):
        calls.append(1)
        gate.wait(5)
        raise OSError("offline")

    monkeypatch.setattr(speakers, "_ensure_speaker_model", slow_download)
    tracker = speakers.SpeakerTracker(screen_reader=lambda: None)
    t0 = time.monotonic()
    assert tracker.label(np.zeros(16000 * 2, dtype=np.float32), time.time()) == "Participante"
    tracker.reset()                                  # must not wait behind the download either
    assert time.monotonic() - t0 < 0.5
    gate.set()
    tracker._preload.join(2)
    tracker.label(np.zeros(16000 * 2, dtype=np.float32), time.time())
    assert calls == [1]                              # a failed download is not retried per segment
