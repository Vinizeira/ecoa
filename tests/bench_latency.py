"""Real-time latency benchmark: a WAV is fed to the real Segmenter + Orchestrator + model.

No microphone, window, hotkey or keystroke is used. Frames are pushed into the
orchestrator's frame queue at real-time pace, and every partial/final the bridge emits is
timestamped. Speech regions come from the WAV itself (clean TTS silence), so:

* time-to-first-partial = first partial shown - speech start of that region
* partial cadence       = mean gap between consecutive partials of a region
* end-of-speech->final  = final shown - speech end (continuous mode) or - key release (--ptt)
* end-of-speech->text   = first partial/final shown after speech end (the whole sentence visible)
* final RTF             = final inference time / final audio length
* WER (--ref)           = word error rate of all finals against a reference text file

Usage (isolated ECOA_HOME, e.g. a temp dir; models are looked up there / in the HF cache)::

    python tests/bench_latency.py speech.wav --model large-v3-turbo --device cuda
    python tests/bench_latency.py speech.wav --model small --device cpu --ptt
    python tests/bench_latency.py speech.wav --model small --device cpu --ref speech.txt \
        --cfg model.final_beam_size=5 --cfg audio.silence_to_end_ms=3000
"""
from __future__ import annotations

import argparse
import re
import os
import statistics
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("ECOA_HOME", tempfile.mkdtemp(prefix="ecoa-bench-"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402
from PyQt6.QtCore import Qt  # noqa: E402

from ecoa.application.settings import AppConfig  # noqa: E402
from ecoa.infrastructure.audio import frame_samples  # noqa: E402
from ecoa.runtime.orchestrator import Orchestrator  # noqa: E402

PTT_RELEASE_S = 0.2       # a person lets go of the keys ~200 ms after the last word


def _read_wav(path: str) -> np.ndarray:
    with wave.open(path, "rb") as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1 and w.getsampwidth() == 2, \
            "need 16 kHz mono 16-bit PCM"
        return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768.0


def _regions(audio: np.ndarray, fs: int, sr: int, gap_s: float = 1.0) -> list[tuple[float, float]]:
    """(start_s, end_s) of speech, merging pauses shorter than gap_s (commas, breaths)."""
    rms = [float(np.sqrt(np.mean(audio[i:i + fs] ** 2))) for i in range(0, len(audio) - fs + 1, fs)]
    voiced = [i for i, r in enumerate(rms) if r > 0.01]
    out: list[list[float]] = []
    for i in voiced:
        t = i * fs / sr
        if out and t - out[-1][1] <= gap_s:
            out[-1][1] = t + fs / sr
        else:
            out.append([t, t + fs / sr])
    return [(a, b) for a, b in out if b - a > 0.3]


def _words(text: str) -> list[str]:
    return re.sub(r"[^\w\s]", " ", text.lower()).split()


def wer(ref: str, hyp: str) -> float:
    """Word error rate (word-level Levenshtein / reference words), punctuation and case ignored."""
    r, h = _words(ref), _words(hyp)
    row = list(range(len(h) + 1))
    for i, rw in enumerate(r, 1):
        prev, row[0] = row[0], i
        for j, hw in enumerate(h, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (rw != hw))
    return row[-1] / max(1, len(r))


def _override(cfg: AppConfig, items: list[str]) -> None:
    """Apply ``section.field=value`` overrides (value parsed with the field's current type)."""
    for item in items:
        key, value = item.split("=", 1)
        section, name = key.split(".", 1)
        obj = getattr(cfg, section)
        cur = getattr(obj, name)
        setattr(obj, name, None if value == "None" else type(cur)(value) if cur is not None else value)


def run(wav: str, model: str, device: str, ptt: bool, overrides: list[str] | None = None) -> dict:
    cfg = AppConfig()
    cfg.model.model_size, cfg.model.device = model, device
    _override(cfg, overrides or [])
    cfg.model.idle_unload_min = 0
    orch = Orchestrator(cfg, config_writer=lambda *_a, **_k: None, lazy=True)
    events: list[tuple[float, bool, str, int, float]] = []
    orch.bridge.transcript.connect(lambda ev: events.append((time.monotonic(), ev.is_final, ev.text,
                                                             ev.utterance_id, ev.rtf)),
                                   type=Qt.ConnectionType.DirectConnection)
    orch.transcriber.load()
    orch.transcriber.warmup()
    orch._ready.set()
    orch._listening = True
    orch.segmenter.start()
    orch._infer_thread.start()

    sr = cfg.audio.sample_rate
    fs = frame_samples(cfg.audio)
    audio = _read_wav(wav)
    regions = _regions(audio, fs, sr, gap_s=cfg.audio.silence_to_end_ms / 1000)
    frames = orch.streamer.frames
    t0 = time.monotonic()
    releases: list[float] = []
    ri = 0
    for k, i in enumerate(range(0, len(audio) - fs + 1, fs)):
        t = i / sr
        if ptt:
            # Push-to-talk: keys held from region start until PTT_RELEASE_S after it ends.
            while ri < len(regions) and t > regions[ri][1] + PTT_RELEASE_S:
                releases.append(t0 + regions[ri][1] + PTT_RELEASE_S)
                threading.Timer(0.15, orch.segmenter.flush).start()    # as _on_ptt_release
                ri += 1
            held = ri < len(regions) and t >= regions[ri][0] - 0.1
        else:
            held = True
        if held:
            frames.put(audio[i:i + fs].copy())
        delay = t0 + (k + 1) * fs / sr - time.monotonic()
        if delay > 0:
            time.sleep(delay)
    if ptt and ri < len(regions):
        releases.append(time.monotonic())
        threading.Timer(0.15, orch.segmenter.flush).start()
    time.sleep(4.0)
    orch._stop.set()
    orch.segmenter.stop()

    # One utterance per region (the WAV's pauses are longer than silence_to_end_ms): match by
    # utterance id so a late final (slow CPU) still counts for its own region.
    uids = sorted({e[3] for e in events})
    by_id = len(uids) == len(regions)
    rows = []
    for n, (a, b) in enumerate(regions):
        start, end = t0 + a, t0 + b
        nxt = t0 + regions[n + 1][0] if n + 1 < len(regions) else float("inf")
        mine = [e for e in events if (e[3] == uids[n] if by_id else start <= e[0] < nxt)]
        partials = [e[0] for e in mine if not e[1] and e[0] <= end]
        finals = [e[0] for e in mine if e[1] and e[2]]
        shown = [e[0] for e in mine if e[2] and e[0] > end]
        ref = releases[n] if ptt and n < len(releases) else end
        rows.append({
            "speech_s": b - a,
            "first_partial_ms": (partials[0] - start) * 1000 if partials else None,
            "cadence_ms": statistics.mean(np.diff(partials)) * 1000 if len(partials) > 1 else None,
            "partials": len(partials),
            "finals": len(finals),          # >1 = a mid-sentence pause was split into its own final
            "eos_final_ms": (finals[-1] - ref) * 1000 if finals else None,
            "eos_text_ms": (shown[0] - ref) * 1000 if shown else None,
            "final_rtf": next((e[4] for e in mine if e[1] and e[2]), None),
            "text": " ".join(e[2] for e in mine if e[1]),
        })
    return {"model": orch.transcriber.detail, "rows": rows}


def _fmt(v: float | None) -> str:
    return f"{v:6.0f}" if v is not None else "     -"


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("wav")
    p.add_argument("--model", default="small")
    p.add_argument("--device", default="auto")
    p.add_argument("--ptt", action="store_true", help="push-to-talk: flush on key release")
    p.add_argument("--ref", help="reference transcript (UTF-8 text) to compute WER")
    p.add_argument("--cfg", action="append", default=[], metavar="SECTION.FIELD=VALUE",
                   help="config override, e.g. model.final_beam_size=1 (repeatable)")
    a = p.parse_args()
    res = run(a.wav, a.model, a.device, a.ptt, a.cfg)
    print(f"\n{res['model']}  mode={'ptt' if a.ptt else 'continuous'}  {' '.join(a.cfg)}")
    print("speech_s  1st_partial_ms  cadence_ms  partials  eos->text_ms  eos->final_ms  rtf   text")
    for r in res["rows"]:
        rtf = f"{r['final_rtf']:.2f}" if r["final_rtf"] is not None else "   -"
        print(f"{r['speech_s']:8.1f}  {_fmt(r['first_partial_ms'])}          {_fmt(r['cadence_ms'])}"
              f"      {r['partials']:4d}     {_fmt(r['eos_text_ms'])}         {_fmt(r['eos_final_ms'])}"
              f"  {rtf}  {r['text'][:60]}")
    for key in ("first_partial_ms", "cadence_ms", "eos_text_ms", "eos_final_ms", "final_rtf"):
        vals = [r[key] for r in res["rows"] if r[key] is not None]
        print(f"median {key}: {statistics.median(vals):.2f}" if vals else f"median {key}: -")
    print(f"split finals: {sum(max(0, r['finals'] - 1) for r in res['rows'])}")
    if a.ref:
        hyp = " ".join(r["text"] for r in res["rows"])
        print(f"WER: {wer(Path(a.ref).read_text(encoding='utf-8-sig'), hyp):.3f}")


if __name__ == "__main__":
    main()
