"""
Speech-to-text inference for Ecoa, built on faster-whisper (CTranslate2).

Responsibilities:

* resolve the compute device ("auto" -> CUDA float16 when CTranslate2 sees a GPU, int8_float16
  on GPUs under 5 GB, otherwise CPU int8) and fall back to CPU int8 when CUDA fails. On Windows
  the usual failure is missing cuDNN / cuBLAS DLLs, which CTranslate2 often
  only reports at the *first inference*, not at model construction, so the
  fallback is applied both in :meth:`Transcriber.load` and around inference;
* run partial (fast, greedy) and final (beam search, internal VAD) passes;
* guard against Whisper's classic hallucinations on silence/noise;
* run any catalogue model (:mod:`ecoa.infrastructure.model_catalog`): faster-whisper models directly,
  sherpa-onnx ones (Parakeet / Nemotron / SenseVoice) through :class:`ecoa.infrastructure.sherpa_backend.SherpaModel`,
  which mimics ``WhisperModel.transcribe``;
* automatic language detection restricted to ``cfg.auto_languages`` (en/pt/es by default):
  Whisper decodes with its own detection first; when the detected language is outside the
  allowed set (e.g. Galician for Portuguese), the best *allowed* language from
  ``info.all_language_probs`` is chosen (:func:`choose_language`, with a bias towards the
  previous utterance's language) and the audio is decoded again with it. Partials reuse the
  last chosen language. With an empty set the old behaviour applies (detect once, then lock);
* custom vocabulary / project hints go into the initial prompt and Whisper ``hotwords``.

The faster-whisper import is guarded so this module can be imported (and
byte-compiled) on machines where the dependency is missing; :meth:`load` then
raises a clear :class:`RuntimeError`.

Threading: CTranslate2 models are not meant to be driven from several threads
at once through one Python object, and the segment generator returned by
``WhisperModel.transcribe`` decodes lazily, so a single :class:`threading.Lock`
covers model construction, the ``transcribe`` call *and* the consumption of
its generator.
"""
from __future__ import annotations

import logging
import os
import re
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from ecoa.infrastructure import gpu_setup, model_catalog
from ecoa.application.settings import ModelConfig
from ecoa.application.contracts import AppState, AudioSegment, StatusEvent, TranscriptEvent

logger = logging.getLogger(__name__)

# The Hugging Face cache falls back to file copies on Windows without Developer Mode;
# the warning about it is noise for end users.
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")


def _register_cuda_dlls() -> None:
    """Make CUDA libraries (cuBLAS / cuDNN 9) loadable by CTranslate2 on Windows.

    CTranslate2 loads cublas64_12.dll / cudnn*.dll lazily with LoadLibrary, which does
    not look inside site-packages. Two sources are registered on the DLL search path
    (and PATH, which LoadLibrary also honours), so no system-wide CUDA install is needed:

    * ``%LOCALAPPDATA%\\Ecoa\\cuda`` - filled on demand by :mod:`ecoa.infrastructure.gpu_setup`
      (installed app);
    * the ``nvidia-cublas-cu12`` / ``nvidia-cudnn-cu12`` wheels (development venv).

    No-op on non-Windows or when neither is present.
    """
    if sys.platform != "win32":
        return
    dirs: list[Path] = []
    if gpu_setup.cuda_installed():
        dirs.append(gpu_setup.cuda_dir())
    try:
        import nvidia  # type: ignore[import-not-found]  # namespace package from the wheels
    except ImportError:
        pass
    else:
        for root in getattr(nvidia, "__path__", []):
            dirs.extend(Path(root).glob("*/bin"))
    for bin_dir in dirs:
        try:
            os.add_dll_directory(str(bin_dir))
        except OSError:
            continue
        os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")


_register_cuda_dlls()


def _cuda_dirs_present() -> bool:
    """True when a CUDA runtime source exists: the on-demand download or the dev-venv wheels."""
    if gpu_setup.cuda_installed():
        return True
    try:
        import nvidia  # type: ignore[import-not-found]
    except ImportError:
        return False
    return any(any(Path(root).glob("cublas/bin/cublas64_*.dll"))
               for root in getattr(nvidia, "__path__", []))


def cuda_runtime_loadable() -> bool:
    """Cheap, quiet probe: can the CUDA runtime CTranslate2 needs actually be loaded?

    ``device="auto"`` uses this so a PC with an NVIDIA GPU but without the optional CUDA DLLs
    goes straight to CPU instead of trying CUDA and failing at warm-up. Needs a runtime source
    (see :func:`_cuda_dirs_present`) AND ``cublas64_12.dll`` loading for real (the DLL folders
    were registered at import / by :func:`_register_cuda_dlls`). Never raises.
    """
    if sys.platform != "win32":
        return True       # Linux/macOS: leave detection to CTranslate2 itself
    try:
        if not _cuda_dirs_present():
            return False
        import ctypes
        ctypes.WinDLL("cublas64_12.dll")
        return True
    except Exception:  # OSError (missing/broken DLL), AttributeError off Windows, ...
        return False


def _cuda_vram_mib() -> int | None:
    """Total memory of the first NVIDIA GPU in MiB (via the driver's nvidia-smi), None if unknown."""
    try:
        import subprocess
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=5,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return int(out.stdout.split()[0]) if out.returncode == 0 else None
    except Exception:  # no driver tool, timeout, unexpected output
        return None


try:  # heavy optional dependency: keep the module importable without it
    from faster_whisper import WhisperModel  # type: ignore[import-not-found]
except Exception as _exc:  # ImportError, or a broken native install (OSError)
    WhisperModel = None  # type: ignore[assignment,misc]
    _FW_IMPORT_ERROR: Exception | None = _exc
else:
    _FW_IMPORT_ERROR = None

try:
    import ctranslate2  # type: ignore[import-not-found]
except Exception:
    ctranslate2 = None  # type: ignore[assignment]

# --------------------------------------------------------------------------- tuning

WHISPER_SAMPLE_RATE = 16_000
#: Windows shorter than this are not worth an inference pass.
MIN_AUDIO_S = 0.2
#: Minimum final duration before trusting language detection enough to lock it.
LANG_DETECT_MIN_AUDIO_S = 1.5
#: Minimum detection probability required to lock the language.
LANG_LOCK_MIN_PROB = 0.5
#: Max characters of the initial prompt (Whisper allows ~224 tokens; staying
#: short keeps the decoder from copying the prompt into the output).
MAX_PROMPT_CHARS = 200

# Per-segment hallucination guards (same spirit as openai-whisper's defaults).
NO_SPEECH_PROB_MAX = 0.6
AVG_LOGPROB_MIN = -1.0
COMPRESSION_RATIO_MAX = 2.4
#: Audio RMS below which a "phantom phrase" is assumed to be hallucinated.
LOW_RMS = 0.02

#: Phrases Whisper is known to invent on silence/noise (training data was full
#: of subtitled videos). Compared after lowercasing and stripping punctuation.
PHANTOM_EXACT: frozenset[str] = frozenset({
    # pt
    "obrigado", "obrigada", "obrigado por assistir", "obrigada por assistir",
    "tchau", "tchau tchau", "até a próxima", "até mais", "valeu",
    "e aí", "legendas pela comunidade amaraorg", "inscrevase no canal",
    # en
    "thank you", "thanks", "thank you very much", "thank you for watching",
    "thanks for watching", "bye", "you", "okay", "so", "please subscribe",
})
#: Prefixes that mark a phantom phrase regardless of what follows.
PHANTOM_PREFIXES: tuple[str, ...] = (
    "legendas pela comunidade", "legenda por", "legendado por", "inscrevase",
    "subtitles by", "subtitle by", "transcription by", "transcribed by",
    "captions by", "please subscribe", "like and subscribe",
)
_MUSIC_OR_SYMBOLS_RE = re.compile(r"^[\W_♪♫]*$", re.UNICODE)
_PHANTOM_NORM_RE = re.compile(r"[^\w\s]", re.UNICODE)

#: Final-pass beam when ModelConfig.final_beam_size is 0 (auto). On CPU (small, int8) beam 2
#: kept the beam-5 WER (EN 1.8%, PT 1.4%) with a faster final; greedy lost 1.3 points on PT.
CPU_FINAL_BEAM = 2
CUDA_FINAL_BEAM = 5

#: GPUs with less memory than this (4 GB cards and smaller) get int8_float16 instead of float16.
LOW_VRAM_MIB = 5_000

#: Compute types valid on each device (subset we choose from).
_CUDA_COMPUTE = ("float16", "int8_float16", "int8", "float32", "bfloat16", "int8_bfloat16")
_CPU_COMPUTE = ("int8", "int8_float32", "float32", "int16")


def choose_language(probs: list[tuple[str, float]] | None, allowed: list[str] | tuple[str, ...],
                    previous: str | None = None, sticky: float = 1.3) -> str | None:
    """Most probable language among ``allowed`` (``previous`` gets a ``sticky`` boost).

    ``probs`` is Whisper's ``all_language_probs`` ([(code, p), ...]). Returns ``previous`` (or
    the first allowed language) when none of the allowed languages appears in ``probs``.
    """
    allowed = [a for a in allowed if a]
    if not allowed:
        return None
    scores = {lang: float(p) for lang, p in (probs or []) if lang in allowed}
    if not scores:
        return previous if previous in allowed else allowed[0]
    if previous in scores:
        scores[previous] *= sticky
    return max(scores.items(), key=lambda kv: kv[1])[0]


def _reuse_encoder_output(model: Any) -> Any:
    """Make ``model.encode`` return its last output again for the same 30 s window.

    With ``language=None`` faster-whisper encodes the window once in ``detect_language`` and
    again in the decode loop, and a re-decode with the chosen language (``transcribe``) encodes
    it a third time. The encoder is most of the cost on CPU, so this turns 2-3 passes into 1.
    The detection input carries one extra real frame where the decode input has zero padding
    (end of the audio), hence the one-frame tolerance; any other difference re-encodes.
    """
    encode = model.encode
    last: list[Any] = [None, None]

    def cached(features: np.ndarray) -> Any:
        prev, out = last
        if (prev is not None and prev.shape == features.shape
                and int((prev != features).any(axis=-2).sum()) <= 1):
            return out
        out = encode(features)
        last[:] = [features, out]
        return out

    model.encode = cached
    return model


def _normalize_phrase(text: str) -> str:
    return " ".join(_PHANTOM_NORM_RE.sub("", text.lower()).split())


def is_phantom_phrase(text: str) -> bool:
    """True if ``text`` is one of Whisper's well-known silence hallucinations."""
    if _MUSIC_OR_SYMBOLS_RE.match(text):
        return True
    norm = _normalize_phrase(text)
    return norm in PHANTOM_EXACT or norm.startswith(PHANTOM_PREFIXES)


class Transcriber:
    """faster-whisper wrapper producing :class:`TranscriptEvent` objects.

    Args:
        cfg: model configuration.
        on_status: optional callback receiving :class:`StatusEvent` updates
            (loading / ready / fallback / error). Called from whatever thread
            invokes :meth:`load` / :meth:`transcribe`; the receiver must marshal
            to the GUI thread itself (main.py uses a Qt signal).

    Text in returned events is RAW model output; ``main`` applies TextCleaner.
    """

    def __init__(self, cfg: ModelConfig, on_status: Callable[[StatusEvent], None] | None = None) -> None:
        self.cfg = cfg
        self._on_status = on_status
        #: fraction 0..1 of the weights download (set by the orchestrator before load())
        self.progress_cb: Callable[[float], None] | None = None
        #: True while the weights are being downloaded (first use of a model)
        self.downloading = False
        self._lock = threading.Lock()
        self._model: Any = None
        self._device: str | None = None
        self.cuda_fallback = False        # True once a real CUDA failure forced CPU int8
        self._compute_type: str | None = None
        # Language handling: a configured language is locked from the start.
        self._language: str | None = cfg.language or None
        self._language_locked: bool = self._language is not None
        #: catalogue entry (None for ids unknown to the catalogue, e.g. "distil-large-v3")
        self.spec = model_catalog.find_spec(cfg.model_size)
        #: last language chosen by restricted auto-detection (partials reuse it)
        self._auto_language: str | None = None
        #: utterance whose own audio decided _auto_language (its final skips detection)
        self._lang_utt: int | None = None
        #: language of the last final, whose text is fed back as the next final's prompt
        self._tail_lang: str | None = None
        #: vocabulary phrases / project name hinted to the model (set by the orchestrator)
        self.hint_terms: list[str] = []

    # ------------------------------------------------------------------ properties
    @property
    def loaded(self) -> bool:
        return self._model is not None

    @property
    def device(self) -> str | None:
        return self._device

    @property
    def final_beam_size(self) -> int:
        """Configured final beam, or the device default when it is 0 (auto)."""
        if int(self.cfg.final_beam_size or 0) > 0:
            return int(self.cfg.final_beam_size)
        return CUDA_FINAL_BEAM if self._device == "cuda" else CPU_FINAL_BEAM

    @property
    def compute_type(self) -> str | None:
        return self._compute_type

    @property
    def language(self) -> str | None:
        """Locked (or configured) language, None while still auto-detecting."""
        return self._language if self._language_locked else None

    @property
    def detail(self) -> str:
        """Human-readable model summary, e.g. ``"small · int8 · cpu"``."""
        return f"{self.cfg.model_size} · {self._compute_type or '?'} · {self._device or '?'}"

    @property
    def label(self) -> str:
        """Short chip text, e.g. ``"small · cuda"``."""
        return f"{self.cfg.model_size} · {self._device or '?'}"

    @property
    def backend(self) -> str:
        return self.spec.backend if self.spec is not None else "whisper"

    @property
    def _restricted_auto(self) -> bool:
        """Auto-detect among cfg.auto_languages (instead of detect-once-and-lock)."""
        return bool(self.cfg.auto_languages) and self.backend == "whisper"

    def set_language(self, language: str | None) -> None:
        """Change the language without reloading the model (``None`` = auto-detect)."""
        self.cfg.language = language or None
        self._language = self.cfg.language
        self._language_locked = self._language is not None
        self._auto_language = None
        self._lang_utt = None

    def unload(self) -> None:
        """Free the model (waits for an inference in flight). Safe to call twice."""
        with self._lock:
            model, self._model = self._model, None
        del model
        import gc
        gc.collect()

    def reset_language(self) -> None:
        """Forget an auto-detected language (configured languages stay locked)."""
        if not self.cfg.language:
            self._language = None
            self._language_locked = False

    # ------------------------------------------------------------------ status
    def _emit(self, state: AppState, message: str = "", detail: str = "") -> None:
        if self._on_status is None:
            return
        try:
            self._on_status(StatusEvent(state=state, message=message, detail=detail))
        except Exception:  # a broken listener must never break inference
            logger.exception("on_status callback raised")

    # ------------------------------------------------------------------ loading
    def _resolve_device(self) -> tuple[str, str]:
        """Pick (device, compute_type) from the config and the hardware."""
        want = (self.cfg.device or "auto").lower()
        if self.backend == "sherpa":
            return "cpu", "int8"          # the sherpa-onnx wheel is CPU-only
        device = want
        if want == "auto":
            device = "cpu"
            if ctranslate2 is not None:
                try:
                    if ctranslate2.get_cuda_device_count() > 0:
                        if cuda_runtime_loadable():
                            device = "cuda"
                        else:
                            logger.info("NVIDIA GPU found but the CUDA runtime is not "
                                        "installed; using CPU int8")
                except Exception:  # broken CUDA runtime -> CPU
                    logger.info("CUDA probe failed; using CPU", exc_info=True)
        if device not in ("cpu", "cuda"):
            logger.warning("Unknown device %r; using CPU", device)
            device = "cpu"

        ct = (self.cfg.compute_type or "").lower()
        if device == "cuda":
            # The config default "int8" is a CPU-oriented choice; on GPU float16
            # is both faster and more accurate. Explicit GPU types are kept.
            if ct not in _CUDA_COMPUTE or ct == "int8":
                ct = self._best_cuda_compute()
        elif ct not in _CPU_COMPUTE:
            ct = "int8"
        return device, ct

    @staticmethod
    def _best_cuda_compute() -> str:
        supported: set[str] = set()
        if ctranslate2 is not None:
            try:
                supported = set(ctranslate2.get_supported_compute_types("cuda"))
            except Exception:
                supported = set()
        # int8_float16 needs ~45% less VRAM than float16 (large-v3-turbo 1.0 vs 1.8 GB on an
        # RTX 4060) at the same accuracy, so a 2-4 GB card does not run out of memory and drop
        # to the much slower CPU path.
        vram = _cuda_vram_mib()
        low_vram = vram is not None and vram < LOW_VRAM_MIB
        for ct in (("int8_float16", "float16") if low_vram else ("float16", "int8_float16")):
            if not supported or ct in supported:
                return ct
        return "int8"

    def _ensure_files(self) -> str | None:
        """Local folder of the catalogue model, downloading it (verified, resumable) if needed."""
        spec = self.spec
        if spec is None:
            return None
        path = model_catalog.installed_path(spec)
        if path is not None:
            return str(path)
        from ecoa.infrastructure.model_download import download_model
        logger.info("model %s not installed; downloading %s", spec.id, spec.size_label)
        cb = self.progress_cb
        self.downloading = True
        try:
            return str(download_model(spec, (lambda f, _m: cb(f)) if cb else None))
        finally:
            self.downloading = False

    def _create_model(self, device: str, compute_type: str) -> Any:
        if self.backend == "sherpa":
            from ecoa.infrastructure.sherpa_backend import SherpaModel
            assert self.spec is not None
            return SherpaModel(Path(self._ensure_files() or ""), self.spec.kind, self.spec.id)
        assert WhisperModel is not None
        local = self._ensure_files()
        if local:
            return _reuse_encoder_output(WhisperModel(
                local, device=device, compute_type=compute_type,
                cpu_threads=max(0, int(self.cfg.cpu_threads or 0))))
        # Cached models load straight from disk: asking the Hugging Face hub first costs
        # network round-trips on *every* load and model switch. Uncached ones are downloaded
        # with a progress callback so the UI can show a real percentage.
        source: str = self.cfg.model_size
        try:
            from faster_whisper.utils import download_model
            source = download_model(self.cfg.model_size, local_files_only=True)
        except Exception:
            logger.info("model %s not cached; downloading", self.cfg.model_size)
            source = self._download_with_progress() or self.cfg.model_size
        return _reuse_encoder_output(WhisperModel(
            source,
            device=device,
            compute_type=compute_type,
            cpu_threads=max(0, int(self.cfg.cpu_threads or 0)),
        ))

    def _download_with_progress(self) -> str | None:
        """Download the model snapshot reporting 0..1 through ``self.progress_cb``.

        Returns the local path, or None to let faster-whisper download it the old way.
        """
        try:
            from faster_whisper.utils import _MODELS  # type: ignore[attr-defined]
            from huggingface_hub import snapshot_download
            from huggingface_hub.utils import tqdm as hf_tqdm
        except Exception:
            return None
        repo = _MODELS.get(self.cfg.model_size)
        if not repo:
            return None
        cb = self.progress_cb

        class _Bar(hf_tqdm):  # type: ignore[misc,valid-type]
            def update(self, n: float | None = 1) -> Any:
                out = super().update(n)
                try:
                    if cb is not None and self.total and self.total > 5_000_000:   # the weights file
                        cb(min(1.0, float(self.n) / float(self.total)))
                except Exception:
                    pass
                return out

        self.downloading = True
        try:
            return snapshot_download(repo, allow_patterns=["config.json", "preprocessor_config.json",
                                                           "model.bin", "tokenizer.json", "vocabulary.*"],
                                     tqdm_class=_Bar)
        except Exception:
            logger.warning("progress download failed; retrying the default way", exc_info=True)
            return None
        finally:
            self.downloading = False

    def load(self) -> None:
        """Load the model (blocking; first run may download it).

        Raises:
            RuntimeError: faster-whisper is missing, or the model cannot be
                loaded even on CPU.
        """
        if self.backend == "sherpa":
            from ecoa import sherpa_backend
            if not sherpa_backend.available():
                msg = f"sherpa-onnx is not installed: {sherpa_backend.SHERPA_IMPORT_ERROR}"
                self._emit(AppState.ERROR, "sherpa-onnx missing", msg)
                raise RuntimeError(msg)
        elif WhisperModel is None:
            msg = ("faster-whisper is not installed (or failed to import: "
                   f"{_FW_IMPORT_ERROR}). Install it with: pip install faster-whisper")
            self._emit(AppState.ERROR, "faster-whisper missing", msg)
            raise RuntimeError(msg)

        device, compute = self._resolve_device()
        self._emit(AppState.LOADING, f"Loading model '{self.cfg.model_size}'…",
                   f"{self.cfg.model_size} · {compute} · {device}")
        logger.info("Loading %s model=%s device=%s compute=%s", self.backend,
                    self.cfg.model_size, device, compute)
        t0 = time.perf_counter()
        with self._lock:
            try:
                model = self._create_model(device, compute)
            except Exception as exc:
                if device != "cuda":
                    self._emit(AppState.ERROR, "Failed to load model", str(exc))
                    raise RuntimeError(f"Could not load Whisper model "
                                       f"'{self.cfg.model_size}': {exc}") from exc
                model, device, compute = self._fallback_to_cpu_locked(exc)
            self._model, self._device, self._compute_type = model, device, compute
        logger.info("Model ready in %.1f s (%s)", time.perf_counter() - t0, self.detail)
        self._emit(AppState.READY, "Model ready", self.detail)

    def _fallback_to_cpu_locked(self, exc: BaseException) -> tuple[Any, str, str]:
        """Replace a failing CUDA model with a CPU int8 one. Caller holds the lock."""
        logger.warning("CUDA unavailable (%s); falling back to CPU int8. On Windows this "
                       "usually means cuDNN/cuBLAS DLLs are missing from PATH.", exc)
        self.cuda_fallback = True
        self._emit(AppState.LOADING, "CUDA failed — falling back to CPU",
                   f"{self.cfg.model_size} · int8 · cpu ({type(exc).__name__}: {exc})")
        self._model = None
        try:
            model = self._create_model("cpu", "int8")
        except Exception as cpu_exc:
            self._emit(AppState.ERROR, "Failed to load model", str(cpu_exc))
            raise RuntimeError(f"Could not load Whisper model '{self.cfg.model_size}' "
                               f"on CUDA ({exc}) nor CPU ({cpu_exc})") from cpu_exc
        return model, "cpu", "int8"

    # ------------------------------------------------------------------ inference core
    def _run_locked(self, audio: np.ndarray, kwargs: dict[str, Any]) -> tuple[list[Any], Any]:
        """Run one inference pass, fully consuming the lazy segment generator.

        On a CUDA runtime error (typically missing cuDNN/cuBLAS discovered at
        first use) the model is reloaded on CPU int8 and the pass retried once.
        Caller holds ``self._lock``.
        """
        if self._model is None:
            raise RuntimeError("Transcriber.load() must be called before transcribing")
        try:
            segments, info = self._model.transcribe(audio, **kwargs)
            return list(segments), info
        except Exception as exc:
            if self._device != "cuda":
                raise
            model, device, compute = self._fallback_to_cpu_locked(exc)
            self._model, self._device, self._compute_type = model, device, compute
            self._emit(AppState.READY, "Running on CPU", self.detail)
            segments, info = self._model.transcribe(audio, **kwargs)
            return list(segments), info

    def warmup(self) -> None:
        """Push 1 s of silence through the model to pay first-call costs up front.

        Failures are logged, not raised: warm-up is an optimisation only.
        """
        silence = np.zeros(WHISPER_SAMPLE_RATE, dtype=np.float32)
        t0 = time.perf_counter()
        try:
            with self._lock:
                self._run_locked(silence, {
                    "language": self._language or self._auto_language or "en",  # skip detection
                    "beam_size": 1,
                    "without_timestamps": True,
                    "vad_filter": False,
                    "condition_on_previous_text": False,
                    "temperature": 0.0,
                })
            logger.info("Warm-up done in %.0f ms", (time.perf_counter() - t0) * 1000)
        except Exception:
            logger.warning("Warm-up failed", exc_info=True)

    def _build_prompt(self, tail: str | None) -> str | None:
        """cfg.initial_prompt (vocabulary, kept first) + the end of ``tail``.

        Total length is capped at :data:`MAX_PROMPT_CHARS`. The tail is cut on
        a word boundary from its *end*, since the most recent words are the
        most useful context for continuity.
        """
        base = (self.cfg.initial_prompt or "").strip()
        terms = ", ".join(t for t in self.hint_terms if t.lower() not in base.lower())
        vocab = " ".join(x for x in (base, (terms + ".") if terms else "") if x)
        if len(vocab) > MAX_PROMPT_CHARS:      # keep whole terms
            vocab = vocab[:MAX_PROMPT_CHARS].rsplit(",", 1)[0].rstrip(" ,.") + "."
        tail = " ".join((tail or "").split())
        room = MAX_PROMPT_CHARS - len(vocab) - (1 if vocab else 0)
        if tail and room > 0:
            if len(tail) > room:
                tail = tail[-room:]
                space = tail.find(" ")
                tail = tail[space + 1:] if 0 <= space < len(tail) - 1 else tail
            parts = [p for p in (vocab, tail) if p]
        else:
            parts = [vocab] if vocab else []
        prompt = " ".join(parts)
        return prompt or None

    @staticmethod
    def _prepare_audio(seg: AudioSegment) -> np.ndarray:
        audio = np.asarray(seg.audio, dtype=np.float32).reshape(-1)
        if seg.sample_rate != WHISPER_SAMPLE_RATE and audio.size:
            # Linear-interpolation resample: adequate for speech and avoids a
            # scipy dependency. The pipeline normally already runs at 16 kHz.
            n_out = int(round(audio.size * WHISPER_SAMPLE_RATE / float(seg.sample_rate)))
            x_old = np.linspace(0.0, 1.0, num=audio.size, endpoint=False)
            x_new = np.linspace(0.0, 1.0, num=max(n_out, 1), endpoint=False)
            audio = np.interp(x_new, x_old, audio).astype(np.float32)
        return np.clip(audio, -1.0, 1.0)

    # ------------------------------------------------------------------ public inference
    def transcribe(self, seg: AudioSegment, prompt: str | None = None) -> TranscriptEvent:
        """Transcribe one segment and return a :class:`TranscriptEvent` with raw text.

        Args:
            seg: audio from the Segmenter (partial or final).
            prompt: recent committed text used as context for finals only
                (combined with ``cfg.initial_prompt``).

        Errors during inference are logged and reported via ``on_status``; an
        event with empty text is returned so the pipeline keeps flowing.

        Raises:
            RuntimeError: if called before :meth:`load`.
        """
        if self._model is None:
            raise RuntimeError("Transcriber.load() must be called before transcribing")

        audio = self._prepare_audio(seg)
        audio_s = audio.size / float(WHISPER_SAMPLE_RATE)
        event = TranscriptEvent(utterance_id=seg.utterance_id, text="", is_final=seg.is_final,
                                language=self.language, audio_s=audio_s)
        if audio_s < MIN_AUDIO_S:
            return event

        rms = float(np.sqrt(np.mean(np.square(audio, dtype=np.float64)))) if audio.size else 0.0
        kwargs = self._decode_options(seg.is_final, prompt)
        if self._restricted_auto and not self._language_locked:
            # Detection is a separate encoder pass: do it on a partial while the user still
            # speaks, so the final (the latency that matters) reuses it.
            if seg.is_final and self._lang_utt == seg.utterance_id:
                kwargs["language"] = self._auto_language
            elif not seg.is_final and self._lang_utt != seg.utterance_id and audio_s >= LANG_DETECT_MIN_AUDIO_S:
                kwargs["language"] = None
        # A previous final in another language would bias this one towards it (the error feeds itself).
        if seg.is_final and kwargs.get("language") and self._tail_lang not in (None, kwargs["language"]):
            kwargs["initial_prompt"] = self._build_prompt(None)

        t0 = time.perf_counter()
        try:
            with self._lock:
                segments, info = self._run_locked(audio, kwargs)
                if self._restricted_auto and not self._language_locked and kwargs.get("language") is None:
                    chosen = choose_language(getattr(info, "all_language_probs", None),
                                             self.cfg.auto_languages, self._auto_language)
                    detected = getattr(info, "language", None)
                    drop_tail = (seg.is_final and self._tail_lang is not None and chosen != self._tail_lang)
                    if chosen and (chosen != detected or drop_tail):
                        logger.debug("language %s not allowed/likely; re-decoding as %s", detected, chosen)
                        redo = dict(kwargs, language=chosen)
                        if drop_tail:
                            redo["initial_prompt"] = self._build_prompt(None)
                        segments, info = self._run_locked(audio, redo)
                    if chosen and (seg.is_final or self._auto_language is None
                                   or audio_s >= LANG_DETECT_MIN_AUDIO_S):
                        self._auto_language = chosen
                        if audio_s >= LANG_DETECT_MIN_AUDIO_S:
                            self._lang_utt = seg.utterance_id
        except RuntimeError as exc:
            if "load()" in str(exc):
                raise
            return self._inference_failed(event, exc)
        except Exception as exc:
            return self._inference_failed(event, exc)
        inference_s = time.perf_counter() - t0

        text = self._filter_segments(segments, rms)
        # faster-whisper exposes segment-level decoding diagnostics. Flag a final for
        # human review when retained speech has weak log probability; do not alter text.
        event.uncertain = bool(seg.is_final and self._has_uncertain_segments(segments))
        self._maybe_lock_language(seg, info, audio_s)

        event.text = text
        event.language = (self._language if self._language_locked
                          else getattr(info, "language", None) or self._auto_language)
        if seg.is_final and text:
            self._tail_lang = event.language
        event.latency_ms = inference_s * 1000.0
        event.rtf = inference_s / audio_s if audio_s > 0 else 0.0
        logger.debug("utt=%d final=%s audio=%.2fs infer=%.0fms rtf=%.2f lang=%s text=%r",
                     seg.utterance_id, seg.is_final, audio_s, event.latency_ms, event.rtf,
                     event.language, text)
        return event

    def _inference_failed(self, event: TranscriptEvent, exc: BaseException) -> TranscriptEvent:
        logger.exception("Inference failed for utterance %d", event.utterance_id)
        self._emit(AppState.ERROR, "Transcription failed", f"{type(exc).__name__}: {exc}")
        return event

    def _decode_options(self, is_final: bool, prompt: str | None) -> dict[str, Any]:
        """faster-whisper decoding options for a partial or a final pass.

        Partials favour latency: greedy, a single temperature (no fallback
        re-decoding), no internal VAD. They still get ``cfg.initial_prompt`` so
        custom vocabulary shows up consistently in the live preview, but the
        rolling context tail is reserved for finals as specified.
        Finals favour accuracy: beam search, temperature fallback when the
        compression/log-prob checks fail, and optional Silero VAD to trim
        leading/trailing noise.
        """
        if self._language_locked:
            language = self._language
        elif self._restricted_auto and not is_final:
            language = self._auto_language       # partials: reuse the last decided language
        else:
            language = None                      # finals: detect, then restrict (transcribe())
        opts: dict[str, Any] = {
            "language": language,
            "task": "transcribe",
            "without_timestamps": True,
            "condition_on_previous_text": False,
            "compression_ratio_threshold": COMPRESSION_RATIO_MAX,
            "log_prob_threshold": AVG_LOGPROB_MIN,
            "no_speech_threshold": NO_SPEECH_PROB_MAX,
        }
        if self.hint_terms and self.backend == "whisper":
            opts["hotwords"] = ", ".join(self.hint_terms)[:MAX_PROMPT_CHARS]
        if is_final:
            opts.update(
                beam_size=self.final_beam_size,
                vad_filter=bool(self.cfg.use_internal_vad),
                temperature=(0.0, 0.2, 0.4, 0.6),
                initial_prompt=self._build_prompt(prompt),
            )
        else:
            opts.update(
                beam_size=max(1, int(self.cfg.beam_size)),
                vad_filter=False,
                temperature=0.0,
                initial_prompt=self._build_prompt(None),
            )
        return opts

    @staticmethod
    def _has_uncertain_segments(segments: list[Any]) -> bool:
        """Whether any decoded words have weak acoustic likelihood."""
        return any(
            (getattr(s, "text", "") or "").strip()
            and float(getattr(s, "avg_logprob", 0.0) or 0.0) < -1.0
            for s in segments
        )

    @staticmethod
    def _filter_segments(segments: list[Any], rms: float) -> str:
        """Join segment texts, dropping likely hallucinations."""
        kept: list[str] = []
        for s in segments:
            text = (getattr(s, "text", "") or "").strip()
            if not text:
                continue
            no_speech = float(getattr(s, "no_speech_prob", 0.0) or 0.0)
            avg_lp = float(getattr(s, "avg_logprob", 0.0) or 0.0)
            comp = float(getattr(s, "compression_ratio", 0.0) or 0.0)
            if no_speech > NO_SPEECH_PROB_MAX and avg_lp < AVG_LOGPROB_MIN:
                logger.debug("drop (no speech %.2f, logprob %.2f): %r", no_speech, avg_lp, text)
                continue
            if comp > COMPRESSION_RATIO_MAX:
                logger.debug("drop (compression %.2f): %r", comp, text)
                continue
            if _MUSIC_OR_SYMBOLS_RE.match(text):
                logger.debug("drop (symbols only): %r", text)
                continue
            if rms < LOW_RMS and is_phantom_phrase(text):
                logger.debug("drop (phantom phrase at rms %.4f): %r", rms, text)
                continue
            kept.append(text)
        joined = " ".join(kept).strip()
        # A whole utterance that is nothing but a phantom phrase on quiet audio
        # (possibly split over several segments) is dropped as well.
        if joined and rms < LOW_RMS and is_phantom_phrase(joined):
            logger.debug("drop utterance (phantom at rms %.4f): %r", rms, joined)
            return ""
        return joined

    def _maybe_lock_language(self, seg: AudioSegment, info: Any, audio_s: float) -> None:
        """Lock the language after the first confident detection on a final."""
        if (self._language_locked or self._restricted_auto or self.backend == "sherpa" or not seg.is_final
                or audio_s < LANG_DETECT_MIN_AUDIO_S):
            return
        lang = getattr(info, "language", None)
        prob = float(getattr(info, "language_probability", 0.0) or 0.0)
        if lang and prob >= LANG_LOCK_MIN_PROB:
            self._language = lang
            self._language_locked = True
            logger.info("Language locked to %r (p=%.2f)", lang, prob)
