from __future__ import annotations

import queue

import numpy as np

from ecoa.application.settings import AudioConfig
from ecoa.infrastructure.audio import Segmenter, VoiceActivityDetector, frame_samples


def test_thought_pause_under_three_seconds_keeps_one_utterance() -> None:
    cfg = AudioConfig(vad_backend="energy", silence_to_end_ms=3_000,
                      min_speech_ms=100, partial_interval_s=10)
    sample_count = frame_samples(cfg)
    sample_rate = cfg.sample_rate
    phase = np.arange(sample_count, dtype=np.float32) / sample_rate
    voiced = (0.25 * np.sin(2 * np.pi * 440 * phase)).astype(np.float32)
    silence = np.zeros(sample_count, dtype=np.float32)
    segmenter = Segmenter(cfg, queue.Queue(), queue.Queue(), VoiceActivityDetector(cfg))

    frames = ([voiced] * 20 + [silence] * 90 + [voiced] * 20 + [silence] * 100)
    for frame in frames:
        segmenter.process_frame(frame)

    outputs = []
    while not segmenter.out.empty():
        outputs.append(segmenter.out.get_nowait())
    finals = [segment for segment in outputs if segment.is_final]

    assert len(finals) == 1
    assert finals[0].duration_s > 1.0
    assert finals[0].utterance_id == outputs[0].utterance_id


def test_default_live_preview_starts_before_400ms() -> None:
    cfg = AudioConfig(vad_backend="energy", min_speech_ms=100, pre_roll_ms=0)
    sample_count = frame_samples(cfg)
    phase = np.arange(sample_count, dtype=np.float32) / cfg.sample_rate
    voiced = (0.25 * np.sin(2 * np.pi * 440 * phase)).astype(np.float32)
    segmenter = Segmenter(cfg, queue.Queue(), queue.Queue(), VoiceActivityDetector(cfg))

    for _ in range(12):  # 360 ms of speech
        segmenter.process_frame(voiced)

    outputs = []
    while not segmenter.out.empty():
        outputs.append(segmenter.out.get_nowait())
    assert any(not segment.is_final for segment in outputs)
