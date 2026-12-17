
"""
Speaker identification for meeting mode (system-loopback audio of other people).

Combines two signals:
- voice: sherpa-onnx speaker embeddings clustered online (cosine to running centroids);
- screen: the active speaker name read from the meeting app's UI via Windows UI Automation.

Everything heavy (model download, sherpa-onnx, comtypes/UIA) is imported lazily so this
module is cheap to import and safe to use in tests with fakes.
"""
from __future__ import annotations

import logging
import pathlib
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, Optional, Sequence

import numpy as np

from ecoa.infrastructure.model_catalog import ModelFile, ModelSpec, models_dir
from ecoa.infrastructure.model_download import download_model

log = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
MIN_DURATION_S = 0.6  # segments shorter than this are too unreliable to embed
SIMILARITY_THRESHOLD = 0.45  # cosine similarity; below => new speaker cluster
SCREEN_LOOKUP_BUDGET_S = 0.15

# Small, language-independent 3D-Speaker CAM++ model (~28 MB). Downloaded on first use.
SPEAKER_MODEL = ModelSpec(
    id="speaker-campplus-en-voxceleb",
    name="CAM++ speaker embedding (en-voxceleb)",
    backend="speaker",
    repo="k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models",
    revision="",
    files=(
        ModelFile(
            "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx",
            29596979,
            "98daf9bcf1c8abf3db374fec4c27a5eda7c58705bb3f180d057b085a72a88bb5",
        ),
    ),
    languages="independente de idioma",
    quality="Boa",
    speed="R?pido",
    description="Embedding de locutor CAM++ (3D-Speaker) para diariza??o local.",
    license="Apache-2.0",
    kind="speaker_embedding",
)

# The model is hosted as a direct release asset (not a HF repo tree). We override the URL.
SPEAKER_MODEL_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
    "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx"
)


def _speaker_model_path(model_dir: pathlib.Path | None) -> pathlib.Path:
    base = pathlib.Path(model_dir) if model_dir is not None else models_dir()
    return base / SPEAKER_MODEL.id


def _ensure_speaker_model(model_dir: pathlib.Path | None) -> pathlib.Path:
    """Download the speaker embedding model if missing. Returns the model directory."""
    root = _speaker_model_path(model_dir)
    root.mkdir(parents=True, exist_ok=True)
    target = root / SPEAKER_MODEL.files[0].name
    if target.is_file() and target.stat().st_size == SPEAKER_MODEL.files[0].size:
        return root
    # Direct download (release asset URL, not a HF repo/resolve path).
    _download_direct(SPEAKER_MODEL.files[0], SPEAKER_MODEL_URL, root)
    return root


def _download_direct(f: ModelFile, url: str, root: pathlib.Path) -> pathlib.Path:
    """Download a single file with the same resume/verify semantics as model_download."""
    import hashlib
    import os
    import urllib.request

    final = root / f.name
    part = root / (f.name + ".part")
    have = part.stat().st_size if part.exists() else 0
    if have > f.size:
        part.unlink()
        have = 0
    if have != f.size:
        req = urllib.request.Request(url, headers={"User-Agent": "Ecoa-speaker-model/1.0"})
        if have:
            req.add_header("Range", f"bytes={have}-")
        with urllib.request.urlopen(req, timeout=30) as resp:
            status = getattr(resp, "status", 200)
            mode = "ab"
            if have and status != 206:
                have, mode = 0, "wb"
            with part.open(mode) as out:
                while True:
                    block = resp.read(1 << 20)
                    if not block:
                        break
                    out.write(block)
                    have += len(block)
        if have != f.size:
            raise OSError(f"{f.name}: download incompleto ({have} de {f.size} bytes)")
    size = part.stat().st_size
    if size != f.size:
        part.unlink(missing_ok=True)
        raise OSError(f"{f.name}: tamanho {size} != {f.size} bytes")
    if f.sha256:
        h = hashlib.sha256()
        with part.open("rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                h.update(block)
        if h.hexdigest() != f.sha256:
            part.unlink(missing_ok=True)
            raise OSError(f"{f.name}: sha256 nao confere")
    os.replace(part, final)
    return final


def _cosine(a: np.ndarray, b: np.ndarray) -> float:
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na == 0.0 or nb == 0.0:
        return -1.0
    return float(np.dot(a, b) / (na * nb))


def _normalize(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    if n == 0.0:
        return v
    return (v / n).astype(np.float32)


@dataclass
class _Cluster:
    index: int  # 1-based, used for "Pessoa N"
    centroid: np.ndarray
    count: int = 0
    name_votes: Counter = field(default_factory=Counter)

    @property
    def fallback_name(self) -> str:
        return f"Pessoa {self.index}"

    def display_name(self) -> str:
        if not self.name_votes:
            return self.fallback_name
        name, votes = self.name_votes.most_common(1)[0]
        # require a real vote; ties/empty handled by fallback
        if name and votes > 0:
            return name
        return self.fallback_name

    def record_name(self, name: Optional[str]) -> None:
        if name:
            self.name_votes[name] += 1

    def update_centroid(self, embedding: np.ndarray) -> None:
        # running mean then renormalize
        self.count += 1
        self.centroid = _normalize(self.centroid + (embedding - self.centroid) / self.count)


class _SherpaEmbeddingBackend:
    """Real sherpa-onnx embedding backend. Created lazily."""

    def __init__(self, model_dir: pathlib.Path) -> None:
        import sherpa_onnx

        model_file = model_dir / SPEAKER_MODEL.files[0].name
        cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(model_file), num_threads=1, debug=False, provider="cpu"
        )
        if not cfg.validate():
            raise RuntimeError(f"invalid speaker embedding model config: {model_file}")
        self._extractor = sherpa_onnx.SpeakerEmbeddingExtractor(config=cfg)

    @property
    def dim(self) -> int:
        return int(self._extractor.dim)

    def embed(self, samples: np.ndarray) -> np.ndarray:
        stream = self._extractor.create_stream()
        stream.accept_waveform(SAMPLE_RATE, np.asarray(samples, dtype=np.float32))
        # Some models need input_finished; safe to call if available.
        if hasattr(stream, "input_finished"):
            stream.input_finished()
        if not self._extractor.is_ready(stream):
            raise ValueError("segment too short for speaker embedding")
        vec = np.asarray(self._extractor.compute(stream), dtype=np.float32)
        return _normalize(vec)


# --------------------------- screen name readers ---------------------------

def _safe_text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    # collapse whitespace and drop obvious UI noise
    text = " ".join(value.split())
    return text.strip()


def _looks_like_person_name(text: str) -> bool:
    if not text:
        return False
    if len(text) < 2 or len(text) > 80:
        return False
    lower = text.lower()
    # filter common UI chrome
    noise = {
        "mute", "unmute", "camera", "turn on camera", "turn off camera",
        "present now", "options", "more options", "settings", "chat", "people",
        "raise hand", "reactions", "leave call", "end call", "share screen",
        "microphone", "mic", "ativar microfone", "desativar microfone",
        "apresentar agora", "sair da chamada", "mais opcoes", "mais op??es",
        "configuracoes", "configura??es", "bate-papo", "participantes",
        "levantar a mao", "levantar a m?o", "rea??es", "reacoes",
        "silenciar", "ativar som", "compartilhar tela", "voc?", "voce", "you",
    }
    if lower in noise:
        return False
    # avoid strings that are mostly punctuation/digits
    letters = sum(ch.isalpha() for ch in text)
    return letters >= 2


def _name_from_text(text: str) -> Optional[str]:
    t = _safe_text(text)
    if not t:
        return None
    # common patterns: "Fulano (Apresentando)", "Fulano is speaking", "Falando: Fulano"
    lowered = t.lower()
    for marker in (" is speaking", " est? falando", " esta falando", " speaking", " falando"):
        if marker in lowered:
            # take the part before/around marker
            idx = lowered.find(marker)
            candidate = _safe_text(t[:idx]) or _safe_text(t[idx + len(marker):])
            if _looks_like_person_name(candidate):
                return candidate
    # strip trailing status in parens
    if "(" in t and t.endswith(")"):
        candidate = _safe_text(t[: t.rfind("(")])
        if _looks_like_person_name(candidate) and any(
            k in lowered for k in ("falando", "speaking", "apresent", "present")
        ):
            return candidate
    return None


class _UIAReader:
    """Base for Windows UI Automation screen readers. Fails silently to None."""

    app_name = "unknown"
    window_title_markers: Sequence[str] = ()

    def read_active_speaker(self, deadline: float) -> Optional[str]:
        try:
            return self._read(deadline)
        except Exception:
            log.debug("%s screen reader failed", self.app_name, exc_info=True)
            return None

    def _read(self, deadline: float) -> Optional[str]:
        raise NotImplementedError

    def _uia(self):
        import comtypes.client  # type: ignore

        return comtypes.client.CreateObject("UIAutomationClient.CUIAutomation")

    def _iter_windows(self, root, deadline: float):
        # children of desktop are top-level windows
        import comtypes  # type: ignore

        walker = self._uia_walk(root)
        child = walker.GetFirstChildElement(root)
        while child is not None:
            if time.monotonic() > deadline:
                return
            yield child
            child = walker.GetNextSiblingElement(child)

    def _uia_walk(self, root):
        # root is actually uia; keep signature simple by passing uia
        return root.RawViewWalker

    def _window_matches(self, name: str) -> bool:
        lower = (name or "").lower()
        return any(m in lower for m in self.window_title_markers)

    def _find_matching_window(self, uia, deadline: float):
        root = uia.GetRootElement()
        walker = uia.RawViewWalker
        child = walker.GetFirstChildElement(root)
        while child is not None:
            if time.monotonic() > deadline:
                return None
            try:
                name = _safe_text(child.CurrentName)
                if self._window_matches(name):
                    return child
            except Exception:
                pass
            child = walker.GetNextSiblingElement(child)
        return None

    def _scan_elements(self, uia, window, deadline: float, max_nodes: int = 250):
        """Breadth-ish scan of elements yielding (name, automation_id, control_type)."""
        walker = uia.ControlViewWalker
        queue = [window]
        seen = 0
        while queue and seen < max_nodes:
            if time.monotonic() > deadline:
                return
            node = queue.pop(0)
            seen += 1
            try:
                name = _safe_text(node.CurrentName)
                aid = _safe_text(getattr(node, "CurrentAutomationId", ""))
                ctype = getattr(node, "CurrentControlType", 0)
            except Exception:
                name, aid, ctype = "", "", 0
            yield node, name, aid, ctype
            # add children
            try:
                child = walker.GetFirstChildElement(node)
                # limit fanout per node
                added = 0
                while child is not None and added < 30 and seen + len(queue) < max_nodes:
                    if time.monotonic() > deadline:
                        return
                    queue.append(child)
                    added += 1
                    child = walker.GetNextSiblingElement(child)
            except Exception:
                continue


class GoogleMeetReader(_UIAReader):
    app_name = "google_meet"
    window_title_markers = ("meet", "google meet")

    def _read(self, deadline: float) -> Optional[str]:
        uia = self._uia()
        window = self._find_matching_window(uia, deadline)
        if window is None:
            return None
        # Meet marks the active speaker tile; look for speaking indicators.
        for _node, name, aid, _ctype in self._scan_elements(uia, window, deadline):
            lower = name.lower()
            aid_lower = aid.lower()
            if "speaking" in aid_lower or "falando" in aid_lower:
                candidate = _name_from_text(name)
                if candidate:
                    return candidate
            # common aria/tooltip patterns surfaced as names
            for marker in ("is speaking", "est? falando", "esta falando"):
                if marker in lower:
                    candidate = _name_from_text(name)
                    if candidate:
                        return candidate
            # tiles sometimes expose "Currently speaking" as name near participant
            if lower in ("speaking", "falando"):
                # the participant name is often a sibling/nearby; handled by name patterns above
                continue
        # second pass: look for "(presentation)" / speaking badge text forms
        for _node, name, _aid, _ctype in self._scan_elements(uia, window, deadline, max_nodes=120):
            candidate = _name_from_text(name)
            if candidate and candidate.lower() not in ("google meet", "meet"):
                # only accept if it came from an explicit speaking marker (handled above)
                # avoid false positives from random visible names
                pass
        return None


class TeamsReader(_UIAReader):
    app_name = "teams"
    window_title_markers = ("microsoft teams", "| meeting", "teams")

    def _read(self, deadline: float) -> Optional[str]:
        uia = self._uia()
        window = self._find_matching_window(uia, deadline)
        if window is None:
            return None
        for _node, name, aid, _ctype in self._scan_elements(uia, window, deadline):
            lower = name.lower()
            aid_lower = aid.lower()
            if any(m in lower for m in ("speaking", "falando", "a falar")):
                candidate = _name_from_text(name)
                if candidate:
                    return candidate
            if any(m in aid_lower for m in ("speaking", "activespeaker", "mic-on-speaking")):
                candidate = _name_from_text(name)
                if candidate:
                    return candidate
        return None


class ZoomReader(_UIAReader):
    app_name = "zoom"
    window_title_markers = ("zoom meeting", "zoom workplace", "meeting")

    def _read(self, deadline: float) -> Optional[str]:
        uia = self._uia()
        window = self._find_matching_window(uia, deadline)
        if window is None:
            return None
        for _node, name, aid, _ctype in self._scan_elements(uia, window, deadline):
            lower = name.lower()
            aid_lower = aid.lower()
            if "speaking" in lower or "falando" in lower:
                candidate = _name_from_text(name)
                if candidate:
                    return candidate
            if "speaking" in aid_lower or "active" in aid_lower:
                candidate = _name_from_text(name)
                if candidate:
                    return candidate
        return None


class DiscordReader(_UIAReader):
    app_name = "discord"
    window_title_markers = ("discord",)

    def _read(self, deadline: float) -> Optional[str]:
        uia = self._uia()
        window = self._find_matching_window(uia, deadline)
        if window is None:
            return None
        # Discord voice channel highlights speaking users; the speaking state is often
        # exposed as a selected/highlighted list item or via name patterns.
        for _node, name, aid, _ctype in self._scan_elements(uia, window, deadline):
            lower = name.lower()
            aid_lower = aid.lower()
            if "speaking" in lower or "falando" in lower:
                candidate = _name_from_text(name)
                if candidate:
                    return candidate
            if "speaking" in aid_lower or "voiceuser" in aid_lower and "speaking" in lower:
                candidate = _name_from_text(name)
                if candidate:
                    return candidate
        return None


def default_screen_readers() -> list[_UIAReader]:
    # Order: most common meeting apps first.
    return [GoogleMeetReader(), TeamsReader(), ZoomReader(), DiscordReader()]


def read_active_speaker_name(
    readers: Sequence[_UIAReader] | None = None,
    budget_s: float = SCREEN_LOOKUP_BUDGET_S,
    now: Callable[[], float] | None = None,
) -> Optional[str]:
    """Return the active speaker name from the first reader that finds one, else None."""
    clock = now or time.monotonic
    deadline = clock() + max(0.0, budget_s)
    for reader in (readers if readers is not None else default_screen_readers()):
        if clock() > deadline:
            break
        try:
            name = reader.read_active_speaker(deadline)
        except Exception:
            log.debug("screen reader %s errored", getattr(reader, "app_name", "?"), exc_info=True)
            name = None
        if name:
            return name
    return None


# ------------------------------ SpeakerTracker -----------------------------

class SpeakerTracker:
    def __init__(
        self,
        model_dir: pathlib.Path | None = None,
        *,
        embedder: object | None = None,
        screen_reader: Callable[[], Optional[str]] | None = None,
        screen_readers: Sequence[_UIAReader] | None = None,
        similarity_threshold: float = SIMILARITY_THRESHOLD,
        min_duration_s: float = MIN_DURATION_S,
    ) -> None:
        self._model_dir = pathlib.Path(model_dir) if model_dir is not None else None
        self._embedder = embedder  # may be injected for tests; else lazy-loaded
        self._screen_reader = screen_reader
        self._screen_readers = list(screen_readers) if screen_readers is not None else None
        self._similarity_threshold = float(similarity_threshold)
        self._min_duration_s = float(min_duration_s)
        self._clusters: list[_Cluster] = []
        self._last_label: str = "Participante"
        self._lock = threading.Lock()
        self._embedder_ready = embedder is not None
        self._preload: threading.Thread | None = None
        self._load_lock = threading.Lock()

    def _ensure_embedder(self):
        if self._embedder is not None:
            return self._embedder
        with self._load_lock:   # not self._lock: reset() must not wait behind a download
            if self._embedder is not None:
                return self._embedder
            model_root = _ensure_speaker_model(self._model_dir)
            self._embedder = _SherpaEmbeddingBackend(model_root)
            self._embedder_ready = True
            return self._embedder

    def preload(self) -> None:
        """Download/load the voice model once, in the background (never on the transcription path)."""
        if self._embedder is not None or self._preload is not None:
            return

        def run() -> None:
            try:
                self._ensure_embedder()
            except Exception:  # one try per app run: a failed download must not retry on every segment
                log.warning("speaker embedder unavailable; meeting speakers fall back to 'Participante'",
                            exc_info=True)

        self._preload = threading.Thread(target=run, name="speaker-model", daemon=True)
        self._preload.start()

    def _embed(self, samples: np.ndarray) -> Optional[np.ndarray]:
        if self._embedder is None:
            self.preload()
            return None
        embedder = self._embedder
        try:
            return embedder.embed(samples)
        except Exception:
            log.debug("speaker embedding failed for segment", exc_info=True)
            return None

    def _match_cluster(self, embedding: np.ndarray) -> _Cluster:
        best: tuple[float, _Cluster] | None = None
        for cluster in self._clusters:
            sim = _cosine(embedding, cluster.centroid)
            if best is None or sim > best[0]:
                best = (sim, cluster)
        if best is not None and best[0] >= self._similarity_threshold:
            cluster = best[1]
            cluster.update_centroid(embedding)
            return cluster
        # new cluster
        cluster = _Cluster(index=len(self._clusters) + 1, centroid=_normalize(embedding), count=1)
        self._clusters.append(cluster)
        return cluster

    def _read_screen_name(self) -> Optional[str]:
        if self._screen_reader is not None:
            try:
                return self._screen_reader() or None
            except Exception:
                log.debug("screen reader callback failed", exc_info=True)
                return None
        return read_active_speaker_name(self._screen_readers)

    def label(self, samples: np.ndarray, started_at: float) -> str:
        del started_at  # reserved for future alignment; screen lookup is best-effort "now"
        audio = np.asarray(samples, dtype=np.float32).reshape(-1)
        duration_s = audio.shape[0] / float(SAMPLE_RATE)
        if duration_s < self._min_duration_s:
            return self._last_label

        embedding = self._embed(audio)
        if embedding is None:
            return self._last_label

        screen_name = self._read_screen_name()

        with self._lock:
            cluster = self._match_cluster(embedding)
            cluster.record_name(screen_name)
            label = cluster.display_name()
            self._last_label = label
            return label

    def reset(self) -> None:
        self.preload()
        with self._lock:
            self._clusters.clear()
            self._last_label = "Participante"
