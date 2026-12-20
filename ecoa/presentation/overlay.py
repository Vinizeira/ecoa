"""
Premium floating overlay for Ecoa (PyQt6).

The overlay is a frameless, translucent, always-on-top "card" that shows:

* a status pill (Loading / Ready / Listening / Speaking / Processing / Error),
* a mode badge (OVERLAY / TYPING) and a latency chip (last end-to-end latency),
* a live microphone level meter (24 smoothed bars, 60 fps only while listening),
* the transcript: committed finals in white, the current partial in grey italic,
* short slide-in toasts for info / warnings / errors.

Design rules
------------
* **Never steal focus.** The window is a ``Tool`` window with
  ``WindowDoesNotAcceptFocus`` and ``WA_ShowWithoutActivating``; no child widget
  accepts focus. The user keeps typing into whatever app they were using.
* **GUI-thread only.** Every public slot (``on_transcript``, ``on_level``,
  ``on_state``, ``set_mode``, ``toast``) must run on the Qt GUI thread. ``main``
  connects worker-thread signals to them with queued connections; the slots
  are plain methods so they can be connected that way.
* **No exception escapes into Qt.** PyQt6 aborts the process on an unhandled
  exception inside a slot or virtual override, so every entry point is wrapped
  by :func:`_guarded`, which logs and swallows.
* **Cheap when idle.** Animation timers only run while something animates
  (pulsing pill, meter while listening, decay tail), never permanently.

PyQt6 is imported behind a guard so ``py_compile`` / plain imports work on
machines without it; constructing :class:`OverlayGUI` then raises a clear error.
"""
from __future__ import annotations

import functools
import html
import logging
import math
import sys
import time
from typing import TYPE_CHECKING, Any, Callable

from ecoa.infrastructure.speech_out import SpeechOut

if TYPE_CHECKING:  # type hints only: keeps this module importable without numpy
    from ecoa.application.settings import UIConfig
    from ecoa.application.contracts import StatusEvent, TranscriptEvent

log = logging.getLogger(__name__)

# --------------------------------------------------------------------------- Qt import guard
try:
    from PyQt6.QtCore import (
        QEasingCurve,
        QParallelAnimationGroup,
        QPoint,
        QPointF,
        QPropertyAnimation,
        QRectF,
        QSettings,
        QSize,
        Qt,
        QTimer,
        QVariantAnimation,
        pyqtSignal,
    )
    from PyQt6.QtGui import (
        QAction,
        QBrush,
        QColor,
        QFont,
        QFontMetrics,
        QGuiApplication,
        QIcon,
        QLinearGradient,
        QPainter,
        QPainterPath,
        QPen,
        QPixmap,
    )
    from PyQt6.QtWidgets import (
        QApplication,
        QFrame,
        QGraphicsOpacityEffect,
        QHBoxLayout,
        QLabel,
        QMenu,
        QPushButton,
        QSizePolicy,
        QSystemTrayIcon,
        QTextEdit,
        QVBoxLayout,
        QWidget,
    )

    QT_AVAILABLE = True
except ImportError as _qt_exc:  # pragma: no cover - depends on the environment
    QT_AVAILABLE = False
    _QT_IMPORT_ERROR: Exception | None = _qt_exc

    # Minimal stand-ins so the class bodies below still *define* without Qt.
    # Nothing here is ever executed: OverlayGUI.__init__ refuses to run.
    class QWidget:  # type: ignore[no-redef]
        pass

    class QTextEdit(QWidget):  # type: ignore[no-redef]
        pass

    class QLabel(QWidget):  # type: ignore[no-redef]
        pass

    class QPushButton(QWidget):  # type: ignore[no-redef]
        pass

    def pyqtSignal(*_a: Any, **_k: Any) -> Any:  # type: ignore[no-redef]
        return None
else:
    _QT_IMPORT_ERROR = None


# --------------------------------------------------------------------------- palette
# Colours as RGB tuples so the module-level constants need no Qt.
_RGB = tuple[int, int, int]

GREY: _RGB = (142, 146, 156)
GREEN: _RGB = (48, 209, 88)
RED: _RGB = (255, 69, 58)
AMBER: _RGB = (255, 176, 32)
BLUE: _RGB = (10, 132, 255)
VIOLET: _RGB = (191, 90, 242)

CARD_TOP: _RGB = (32, 32, 40)
CARD_BOTTOM: _RGB = (17, 17, 23)
TEXT_FINAL: _RGB = (245, 245, 247)
TEXT_PARTIAL: _RGB = (142, 142, 152)
TEXT_PLACEHOLDER: _RGB = (98, 98, 110)

#: state value -> (label, colour, animated)
_STATE_STYLE: dict[str, tuple[str, _RGB, bool]] = {
    "loading": ("Carregando", GREY, True),
    "ready": ("Pronto", GREEN, False),
    "listening": ("Ouvindo", RED, True),
    "speaking": ("Falando", AMBER, True),
    "processing": ("Processando", AMBER, True),
    "error": ("Erro", RED, False),
}

_DEFAULT_PLACEHOLDER: dict[str, str] = {
    "loading": "Carregando o modelo de voz…",
    "ready": "Pronto. Comece a ouvir para ditar.",
    "listening": "Ouvindo…",
    "speaking": "Ouvindo…",
    "processing": "Transcrevendo…",
    "error": "Algo deu errado.",
}

_TOAST_COLORS: dict[str, _RGB] = {"info": BLUE, "warn": AMBER, "warning": AMBER, "error": RED}

SHADOW = 14          # px of transparent margin around the card used for the soft shadow
RADIUS = 18.0        # card corner radius
COMPACT_WIDTH = 250  # card width in compact mode (pill + meter)

_SETTINGS_ORG = "Ecoa"
_SETTINGS_APP = "Overlay"


def _qc(rgb: _RGB, alpha: int = 255) -> "QColor":
    """Build a QColor from an RGB tuple and an alpha 0..255."""
    return QColor(rgb[0], rgb[1], rgb[2], max(0, min(255, int(alpha))))


def _mix(a: _RGB, b: _RGB, t: float) -> _RGB:
    """Linear blend a -> b (t in 0..1). Used for fades in rich text, which has no alpha."""
    t = max(0.0, min(1.0, t))
    return (round(a[0] + (b[0] - a[0]) * t), round(a[1] + (b[1] - a[1]) * t),
            round(a[2] + (b[2] - a[2]) * t))


def _hex(rgb: _RGB) -> str:
    return "#{:02x}{:02x}{:02x}".format(*rgb)


def _state_key(state: Any) -> str:
    """AppState (str Enum) or plain string -> lowercase key, without importing events."""
    return str(getattr(state, "value", state)).lower()


def _guarded(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Log and swallow exceptions: PyQt6 aborts the process if one escapes a slot."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except Exception:  # noqa: BLE001 - boundary between Python and the Qt event loop
            log.exception("overlay: error in %s", fn.__qualname__)
            return None

    return wrapper


# =========================================================================== helper widgets
class StatusPill(QWidget):
    """Rounded status pill: coloured dot + label, with per-state animation.

    * loading  -> grey; a progress fill when progress is known, otherwise a shimmer
    * listening -> red dot with an expanding "radar" halo
    * speaking / processing -> amber dot that breathes, processing adds a shimmer
    """

    def __init__(self, font: "QFont", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._font = QFont(font)
        self._font.setWeight(QFont.Weight.DemiBold)
        self._font.setPointSizeF(max(8.5, font.pointSizeF() - 3.0))
        self._font.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 104)
        self._key = "loading"
        self._label = "Loading"
        self._rgb: _RGB = GREY
        self._progress: float | None = None
        self._t0 = time.monotonic()
        # ~33 fps is plenty for a slow pulse; runs only while the state animates.
        self._timer = QTimer(self)
        self._timer.setInterval(30)
        self._timer.timeout.connect(self.update)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def set_state(self, key: str, progress: float | None = None) -> None:
        label, rgb, animated = _STATE_STYLE.get(key, (key.title(), GREY, False))
        if key == "loading" and progress is not None:
            label = f"Loading {int(max(0.0, min(1.0, progress)) * 100)}%"
        changed_size = label != self._label
        self._key, self._label, self._rgb, self._progress = key, label, rgb, progress
        if animated and not self._timer.isActive():
            self._t0 = time.monotonic()
            self._timer.start()
        elif not animated:
            self._timer.stop()
        if changed_size:
            self.updateGeometry()
        self.update()

    def sizeHint(self) -> "QSize":  # noqa: N802 - Qt naming
        fm = QFontMetrics(self._font)
        # Reserve width for the widest "Loading 100%" style label so the pill does not jitter.
        text_w = max(fm.horizontalAdvance(self._label), fm.horizontalAdvance("Processando"))
        return QSize(12 + 8 + 8 + text_w + 14, max(24, fm.height() + 10))

    def minimumSizeHint(self) -> "QSize":  # noqa: N802
        return self.sizeHint()

    @_guarded
    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        h = r.height()
        path = QPainterPath()
        path.addRoundedRect(r, h / 2, h / 2)
        t = time.monotonic() - self._t0

        # Tinted glass background + hairline border in the state colour.
        p.fillPath(path, _qc(self._rgb, 34))
        p.save()
        p.setClipPath(path)
        if self._key == "loading" and self._progress is not None:
            fill = QRectF(r.left(), r.top(), r.width() * max(0.0, min(1.0, self._progress)), h)
            p.fillRect(fill, _qc(self._rgb, 60))
        if self._key in ("loading", "processing") and (self._progress is None or self._key == "processing"):
            # Shimmer: a soft white band sweeping left -> right every 1.4 s.
            band = r.width() * 0.45
            x = (t % 1.4) / 1.4 * (r.width() + band) - band
            g = QLinearGradient(QPointF(x, 0), QPointF(x + band, 0))
            g.setColorAt(0.0, QColor(255, 255, 255, 0))
            g.setColorAt(0.5, QColor(255, 255, 255, 38))
            g.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.fillRect(r, QBrush(g))
        p.restore()
        p.setPen(QPen(_qc(self._rgb, 90), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)

        # Status dot (+ halo).
        cx, cy, dot_r = r.left() + 12 + 4, r.center().y(), 4.0
        p.setPen(Qt.PenStyle.NoPen)
        if self._key == "listening":
            phase = (t % 1.3) / 1.3                       # radar ring: grows and fades out
            p.setBrush(_qc(self._rgb, int(150 * (1.0 - phase) ** 1.5)))
            halo = dot_r + 7.0 * phase
            p.drawEllipse(QPointF(cx, cy), halo, halo)
            alpha = 255
        elif self._key in ("speaking", "processing"):
            alpha = int(170 + 85 * (0.5 + 0.5 * math.sin(t * 2 * math.pi / 0.9)))  # breathing
        else:
            alpha = 255
        p.setBrush(_qc(self._rgb, alpha))
        p.drawEllipse(QPointF(cx, cy), dot_r, dot_r)

        # Label, slightly lightened state colour reads better than pure white.
        p.setFont(self._font)
        p.setPen(_qc(_mix(self._rgb, (255, 255, 255), 0.55)))
        text_rect = QRectF(cx + dot_r + 8, r.top(), r.width() - (cx + dot_r + 8), h)
        p.drawText(text_rect, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), self._label)
        p.end()


class LevelMeter(QWidget):
    """Live microphone level meter: ``bars`` rounded bars with envelope smoothing.

    DSP notes
    ---------
    * RMS is mapped to a perceptual 0..1 scale through dBFS (-60 dB -> 0, -10 dB -> 1),
      because linear RMS makes normal speech look tiny and peaks look huge.
    * Each bar follows its target with a one-pole filter whose time constant depends
      on direction: fast attack (~25 ms) so syllables "pop", slow release (~220 ms)
      so the meter decays smoothly instead of flickering.
    * Coefficients are derived from the real frame delta (``1 - exp(-dt/tau)``) so the
      feel is identical whether the timer manages 60 fps or drops frames.
    * A centre-weighted profile plus slow per-bar sine jitter makes a single scalar
      level look like a lively spectrum without doing any FFT.
    * The 60 fps timer runs only while active, plus a short tail until bars decay.
    """

    ATTACK_S = 0.025
    RELEASE_S = 0.22
    STALE_S = 0.30  # no level update for this long -> treat input as silence

    def __init__(self, bars: int = 24, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._n = bars
        self._values = [0.0] * bars
        self._target = 0.0
        self._last_level_t = 0.0
        self._last_frame_t = time.monotonic()
        self._active = False
        self._rgb: _RGB = RED
        c = (bars - 1) / 2.0
        self._profile = [0.35 + 0.65 * math.exp(-((i - c) / (bars * 0.30)) ** 2) for i in range(bars)]
        # Deterministic pseudo-random speeds/phases (no `random` needed, stable across runs).
        self._speed = [2.1 + 1.7 * ((i * 7919) % 13) / 13.0 for i in range(bars)]
        self._phase = [((i * 104729) % 97) / 97.0 * 2 * math.pi for i in range(bars)]
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(16)  # ~60 fps
        self._timer.timeout.connect(self._tick)
        self.setMinimumHeight(26)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    # ---------------------------------------------------------------- API
    def set_color(self, rgb: _RGB) -> None:
        self._rgb = rgb
        self.update()

    def set_active(self, active: bool) -> None:
        """Start/stop animating. Deactivation lets bars fall to zero, then stops the timer."""
        self._active = active
        if active:
            if not self._timer.isActive():
                self._last_frame_t = time.monotonic()
                self._timer.start()
        else:
            self._target = 0.0
        self.update()

    def push_level(self, rms: float) -> None:
        """Feed a new RMS value (0..1, ~20 Hz). Cheap: stores the target, the timer animates."""
        if not self._active:
            return
        try:
            rms = float(rms)
        except (TypeError, ValueError):
            return
        if not math.isfinite(rms):
            rms = 0.0
        # Raw RMS from AudioStreamer: normal speech ~0.02-0.2. dBFS over a 50 dB window
        # (-60 dB -> 0, -10 dB -> 1) fills the meter nicely for ordinary speech.
        db = 20.0 * math.log10(max(rms, 1e-5))
        norm = max(0.0, min(1.0, (db + 60.0) / 50.0))
        self._target = norm
        self._last_level_t = time.monotonic()

    # ---------------------------------------------------------------- animation
    @_guarded
    def _tick(self) -> None:
        now = time.monotonic()
        dt = max(0.001, min(0.1, now - self._last_frame_t))
        self._last_frame_t = now
        target = self._target if (self._active and now - self._last_level_t < self.STALE_S) else 0.0
        a_att = 1.0 - math.exp(-dt / self.ATTACK_S)
        a_rel = 1.0 - math.exp(-dt / self.RELEASE_S)
        peak = 0.0
        for i in range(self._n):
            jitter = 0.72 + 0.28 * math.sin(now * self._speed[i] + self._phase[i])
            goal = target * self._profile[i] * jitter
            v = self._values[i]
            v += (goal - v) * (a_att if goal > v else a_rel)
            self._values[i] = v
            peak = max(peak, v)
        if not self._active and peak < 0.004:
            self._values = [0.0] * self._n
            self._timer.stop()
        self.update()

    @_guarded
    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        w, h = float(self.width()), float(self.height())
        gap = 3.0
        bw = max(2.0, (w - gap * (self._n - 1)) / self._n)
        min_h = 3.0
        live = self._active or self._timer.isActive()
        for i, v in enumerate(self._values):
            bh = min_h + (h - min_h) * max(0.0, min(1.0, v))
            x = i * (bw + gap)
            rect = QRectF(x, (h - bh) / 2.0, bw, bh)
            if live:
                color = _qc(self._rgb, 80 + 175 * min(1.0, v * 1.4))
            else:
                color = _qc(GREY, 70)  # idle: a calm row of dots
            p.setBrush(color)
            p.drawRoundedRect(rect, bw / 2.0, bw / 2.0)
        p.end()


class TranscriptView(QTextEdit):
    """Read-only, focus-less transcript: white finals, grey italic partial tail.

    Rich text has no alpha in Qt's CSS subset, so the fade-in of a new final is done
    by blending its colour from the card background to white while a
    QVariantAnimation runs. Old finals are dropped once the laid-out text exceeds
    ``max_lines`` visual lines, and the view always scrolls to the bottom.
    """

    FADE_MS = 380

    def __init__(self, font: "QFont", max_lines: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._max_lines = max(1, int(max_lines))
        self._finals: list[str] = []
        self._final_uids: list[int] = []
        self._final_times: list[float] = []
        self._correction_pending: dict[int, tuple[Any, str]] = {}
        self._correction_before: dict[tuple[int, float], tuple[str, str]] = {}
        self._last_final_uid = -1
        self._partial = ""
        self._partial_uid = -1
        self._placeholder = ""
        self._fade = 1.0

        self.setReadOnly(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        # Mouse goes to the card so the whole overlay is draggable / right-clickable.
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setStyleSheet("QTextEdit { background: transparent; border: none; }")
        self.viewport().setAutoFillBackground(False)
        self.document().setDefaultFont(font)
        self.document().setDocumentMargin(2)
        self.setFont(font)
        fm = QFontMetrics(font)
        self.setFixedHeight(int(self._max_lines * fm.lineSpacing() + 2 * 2 + 4))

        self._fade_anim = QVariantAnimation(self)
        self._fade_anim.setDuration(self.FADE_MS)
        self._fade_anim.setStartValue(0.0)
        self._fade_anim.setEndValue(1.0)
        self._fade_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade_anim.valueChanged.connect(self._on_fade)

    # ---------------------------------------------------------------- API
    @property
    def last_final(self) -> str:
        return self._finals[-1] if self._finals else ""

    def set_placeholder(self, text: str) -> None:
        if text != self._placeholder:
            self._placeholder = text
            if not self._finals and not self._partial:
                self._render()

    def set_partial(self, uid: int, text: str) -> None:
        if uid <= self._last_final_uid:
            return  # late partial for an utterance already committed (queued signals)
        self._partial, self._partial_uid = text, uid
        self._render()

    def commit_final(self, uid: int, text: str, ts: float | None = None) -> None:
        pending = self._correction_pending.pop(int(uid), None)
        if pending is not None:
            match, prefix = pending
            residual = getattr(match, "current_residual_text", "") or ""
            text = prefix + residual if residual.strip() else ""
        self._last_final_uid = max(self._last_final_uid, uid)
        if self._partial_uid <= uid:
            self._partial, self._partial_uid = "", -1
        if text:
            self._finals.append(text)
            self._final_uids.append(int(uid))
            self._final_times.append(float(ts or 0.0))
            if len(self._finals) > 200:  # hard memory bound; line trimming normally wins
                del self._finals[:-200]
                del self._final_uids[:-200]
                del self._final_times[:-200]
            self._fade = 0.0
            self._fade_anim.stop()
            self._fade_anim.start()
        self._render()

    def apply_correction(self, match: Any) -> bool:
        target = self._find_final(match.previous_utterance_id, match.previous_created_at)
        if target is None:
            return False
        index = target
        original = self._finals[index]
        source = str(match.previous_text or "")
        if not source or original.count(source) != 1:
            return False
        offset = original.index(source)
        start, end = int(match.previous_span_start), int(match.previous_span_end)
        if not 0 <= start <= end <= len(source):
            return False
        prefix = original[:offset]
        speaker_tag = f"{match.speaker}: "
        if not prefix and source.startswith(speaker_tag):
            prefix = speaker_tag
        self._correction_before[(int(match.previous_utterance_id), float(match.previous_created_at))] = (original, prefix)
        self._finals[index] = original[:offset + start] + str(match.corrected_text) + original[offset + end:]
        current = self._find_final(match.current_utterance_id, match.current_created_at)
        current_residual = getattr(match, "current_residual_text", "") or ""
        residual = ((current_residual if not prefix or current_residual.startswith(prefix)
                     else prefix + current_residual) if current_residual.strip() else "")
        if current is None:
            self._correction_pending[int(match.current_utterance_id)] = (match, prefix)
        elif residual.strip():
            self._finals[current] = residual.strip()
        else:
            self._drop_final(current)
        self._render()
        return True

    def undo_correction(self, match: Any) -> None:
        self._correction_pending.pop(int(match.current_utterance_id), None)
        target = self._find_final(match.previous_utterance_id, match.previous_created_at)
        before = self._correction_before.pop(
            (int(match.previous_utterance_id), float(match.previous_created_at)), None)
        prefix = before[1] if before is not None else ""
        if target is not None:
            self._finals[target] = before[0] if before is not None else str(match.previous_text)
        current = self._find_final(match.current_utterance_id, match.current_created_at)
        if current is None:
            current_text = str(match.current_text or "")
            text = current_text if not prefix or current_text.startswith(prefix) else prefix + current_text
            if text.strip():
                self._finals.append(text.strip())
                self._final_uids.append(int(match.current_utterance_id))
                self._final_times.append(float(match.current_created_at))
        else:
            current_text = str(match.current_text or "")
            self._finals[current] = current_text if not prefix or current_text.startswith(prefix) else prefix + current_text
        self._render()

    def _find_final(self, uid: int, ts: float) -> int | None:
        key = int(uid), float(ts)
        return next((i for i, item in enumerate(zip(self._final_uids, self._final_times))
                     if item == key), None)

    def _drop_final(self, index: int) -> None:
        del self._finals[index]
        del self._final_uids[index]
        del self._final_times[index]

    def clear_all(self) -> None:
        self._finals.clear()
        self._final_uids.clear()
        self._final_times.clear()
        self._correction_pending.clear()
        self._correction_before.clear()
        self._partial, self._partial_uid = "", -1
        self._fade_anim.stop()
        self._fade = 1.0
        self._render()

    # ---------------------------------------------------------------- rendering
    @_guarded
    def _on_fade(self, value: Any) -> None:
        self._fade = float(value)
        self._render(trim=False)

    def _html(self) -> str:
        if not self._finals and not self._partial:
            return (f'<span style="color:{_hex(TEXT_PLACEHOLDER)};">'
                    f"{html.escape(self._placeholder)}</span>")
        parts: list[str] = []
        last = len(self._finals) - 1
        for i, text in enumerate(self._finals):
            rgb = _mix(CARD_BOTTOM, TEXT_FINAL, self._fade) if i == last else TEXT_FINAL
            parts.append(f'<span style="color:{_hex(rgb)};">{html.escape(text)}</span>')
        if self._partial:
            parts.append(f'<span style="color:{_hex(TEXT_PARTIAL)}; font-style:italic;">'
                         f"{html.escape(self._partial)}</span>")
        return " ".join(parts)

    def _line_count(self) -> int:
        doc = self.document()
        doc.setTextWidth(self.viewport().width())
        doc.documentLayout().documentSize()  # forces a full layout pass
        lines, block = 0, doc.begin()
        while block.isValid():
            layout = block.layout()
            lines += layout.lineCount() if layout is not None else 1
            block = block.next()
        return lines

    def _render(self, trim: bool = True) -> None:
        self.setHtml(self._html())
        if trim:
            # Drop oldest finals until the text fits in max_lines (keep at least one).
            while len(self._finals) > 1 and self._line_count() > self._max_lines:
                self._drop_final(0)
                self.setHtml(self._html())
        bar = self.verticalScrollBar()
        bar.setValue(bar.maximum())


class _Toast(QLabel):
    """Pill-shaped notification that slides up + fades in inside the card."""

    def __init__(self, font: "QFont", parent: QWidget) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        f = QFont(font)
        f.setPointSizeF(max(8.5, font.pointSizeF() - 2.0))
        f.setWeight(QFont.Weight.Medium)
        self.setFont(f)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._effect = QGraphicsOpacityEffect(self)
        self._effect.setOpacity(0.0)
        self.setGraphicsEffect(self._effect)
        self._group: QParallelAnimationGroup | None = None
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self.dismiss)
        self.hide()

    def popup(self, msg: str, level: str, ms: int, area: "QRectF") -> None:
        rgb = _TOAST_COLORS.get(level.lower(), BLUE)
        self.setStyleSheet(
            "QLabel {"
            f" color: {_hex(_mix(rgb, (255, 255, 255), 0.75))};"
            f" background-color: rgba({rgb[0]}, {rgb[1]}, {rgb[2]}, 58);"
            f" border: 1px solid rgba({rgb[0]}, {rgb[1]}, {rgb[2]}, 120);"
            " border-radius: 13px; padding: 0 14px; }"
        )
        h = 28
        max_w = int(area.width()) - 24
        text = QFontMetrics(self.font()).elidedText(msg, Qt.TextElideMode.ElideRight, max_w - 32)
        self.setText(text)
        w = min(max_w, QFontMetrics(self.font()).horizontalAdvance(text) + 34)
        x = int(area.center().x() - w / 2)
        y_end = int(area.bottom() - h - 10)
        self.setFixedSize(w, h)
        self._animate(QPoint(x, y_end + 14), QPoint(x, y_end), self._effect.opacity(), 1.0, 260)
        self.show()
        self.raise_()
        self._hide_timer.start(max(600, int(ms)))

    @_guarded
    def dismiss(self) -> None:
        if not self.isVisible():
            return
        self._animate(self.pos(), self.pos() + QPoint(0, 10), self._effect.opacity(), 0.0, 220,
                      on_done=self.hide)

    def _animate(self, p0: "QPoint", p1: "QPoint", o0: float, o1: float, ms: int,
                 on_done: Callable[[], None] | None = None) -> None:
        if self._group is not None:
            self._group.stop()
        group = QParallelAnimationGroup(self)
        pos = QPropertyAnimation(self, b"pos", group)
        pos.setStartValue(p0)
        pos.setEndValue(p1)
        pos.setDuration(ms)
        pos.setEasingCurve(QEasingCurve.Type.OutCubic)
        op = QPropertyAnimation(self._effect, b"opacity", group)
        op.setStartValue(o0)
        op.setEndValue(o1)
        op.setDuration(ms)
        group.addAnimation(pos)
        group.addAnimation(op)
        if on_done is not None:
            group.finished.connect(on_done)
        self._group = group
        group.start()


def make_mic_icon(rgb: _RGB, size: int = 64) -> "QIcon":
    """Draw the tray icon programmatically: a white microphone on a state-coloured disc."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    s = size / 64.0
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(_qc(rgb))
    p.drawEllipse(QRectF(2 * s, 2 * s, 60 * s, 60 * s))
    white = QColor(255, 255, 255)
    p.setBrush(white)
    p.drawRoundedRect(QRectF(25 * s, 12 * s, 14 * s, 25 * s), 7 * s, 7 * s)   # capsule
    pen = QPen(white, 3.6 * s)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    # Cradle: lower half of an ellipse (Qt angles are 1/16 degree, counter-clockwise).
    p.drawArc(QRectF(19 * s, 17 * s, 26 * s, 24 * s), 180 * 16, 180 * 16)
    p.drawLine(QPointF(32 * s, 41 * s), QPointF(32 * s, 49 * s))             # stem
    p.drawLine(QPointF(25 * s, 50 * s), QPointF(39 * s, 50 * s))             # base
    p.end()
    return QIcon(pm)


# =========================================================================== main overlay
class OverlayGUI(QWidget):
    """Floating, focus-less transcript overlay. See the module docstring for the rules."""

    requestToggleListen = pyqtSignal()
    requestToggleMode = pyqtSignal()
    requestQuit = pyqtSignal()
    requestCopyLast = pyqtSignal()
    requestClear = pyqtSignal()
    requestCorrectionUndo = pyqtSignal(object)

    def __init__(self, cfg: "UIConfig") -> None:
        if not QT_AVAILABLE:
            raise RuntimeError(f"PyQt6 is required for the overlay GUI: {_QT_IMPORT_ERROR}")
        super().__init__(None)
        self.cfg = cfg
        self._speech = SpeechOut()
        self._state = "loading"
        self._mode = str(getattr(cfg, "start_mode", "typing") or "typing").lower()
        self._compact = False
        self._correction_match: Any = None
        self._drag_offset: QPoint | None = None
        self._drag_moved = False
        self._icon_cache: dict[_RGB, QIcon] = {}
        self._settings = QSettings(_SETTINGS_ORG, _SETTINGS_APP)
        self._bg_alpha = int(255 * max(0.2, min(1.0, float(getattr(cfg, "opacity", 0.88)))))

        # --- window behaviour: floating tool window that can never take focus ----------
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setWindowTitle("Ecoa")

        self._font = QFont(getattr(cfg, "font_family", "Segoe UI"), int(getattr(cfg, "font_size", 13)))
        self._build_ui()
        self._build_menus()
        self._build_tray()

        self.set_mode(self._mode)
        self._apply_state("loading", None, "", "")
        self.set_compact(bool(self._settings.value("compact", False, type=bool)), anchor=False)
        self._restore_position()

        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._on_about_to_quit)

    # ------------------------------------------------------------------ construction
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(SHADOW + 16, SHADOW + 12, SHADOW + 16, SHADOW + 14)
        root.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(8)
        self._pill = StatusPill(self._font, self)
        header.addWidget(self._pill)
        header.addStretch(1)
        self._mode_badge = self._make_chip()
        self._latency_chip = self._make_chip()
        self._latency_chip.setText("— ms")
        self._latency_chip.setToolTip("Time from end of speech to text")
        self._style_chip(self._latency_chip, GREY)
        header.addWidget(self._mode_badge)
        header.addWidget(self._latency_chip)
        self._undo_correction = QPushButton("Undo", self)
        self._undo_correction.setAccessibleName("Undo transcript correction")
        self._undo_correction.setToolTip("Restore the previous and repeated transcript lines")
        self._undo_correction.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self._undo_correction.clicked.connect(self._request_correction_undo)
        self._undo_correction.hide()
        header.addWidget(self._undo_correction)
        root.addLayout(header)

        self._meter = LevelMeter(24, self)
        root.addWidget(self._meter)

        self._view = TranscriptView(self._font, int(getattr(self.cfg, "max_lines", 6)), self)
        root.addWidget(self._view)

        self._toast = _Toast(self._font, self)

    def _make_chip(self) -> "QLabel":
        chip = QLabel(self)
        chip.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        chip.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        f = QFont(self._font)
        f.setPointSizeF(max(8.0, self._font.pointSizeF() - 4.0))
        f.setWeight(QFont.Weight.Bold)
        f.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 110)
        chip.setFont(f)
        chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        chip.setFixedHeight(22)
        return chip

    @staticmethod
    def _style_chip(chip: "QLabel", rgb: _RGB) -> None:
        chip.setStyleSheet(
            "QLabel {"
            f" color: {_hex(_mix(rgb, (255, 255, 255), 0.45))};"
            f" background-color: rgba({rgb[0]}, {rgb[1]}, {rgb[2]}, 36);"
            f" border: 1px solid rgba({rgb[0]}, {rgb[1]}, {rgb[2]}, 85);"
            " border-radius: 11px; padding: 0 9px; }"
        )

    def _build_menus(self) -> None:
        """Actions shared by the tray menu and the right-click menu."""
        self._act_listen = QAction("Start listening", self)
        self._act_listen.triggered.connect(lambda *_: self.requestToggleListen.emit())
        self._act_mode = QAction("Switch to typing mode", self)
        self._act_mode.triggered.connect(lambda *_: self.requestToggleMode.emit())
        self._act_visible = QAction("Hide overlay", self)
        self._act_visible.triggered.connect(lambda *_: self.toggle_visibility())
        self._act_compact = QAction("Compact view", self)
        self._act_compact.setCheckable(True)
        self._act_compact.triggered.connect(lambda checked=False: self.set_compact(bool(checked)))
        self._act_copy = QAction("Copy last", self)
        self._act_copy.triggered.connect(lambda *_: self.requestCopyLast.emit())
        self._act_read = QAction("Ler em voz alta", self)
        self._act_read.triggered.connect(lambda *_: self.read_aloud())
        self._act_clear = QAction("Clear", self)
        self._act_clear.triggered.connect(lambda *_: self._on_clear())
        self._act_quit = QAction("Quit Ecoa", self)
        self._act_quit.triggered.connect(lambda *_: self.requestQuit.emit())

        menu_style = (
            "QMenu { background: #1c1c24; color: #ececf1; border: 1px solid #34343f;"
            " border-radius: 8px; padding: 6px; }"
            "QMenu::item { padding: 6px 18px; border-radius: 5px; }"
            "QMenu::item:selected { background: #2f6fe0; }"
            "QMenu::separator { height: 1px; background: #34343f; margin: 5px 8px; }"
        )
        self._context_menu = QMenu(self)
        self._context_menu.setStyleSheet(menu_style)
        for act in (self._act_listen, self._act_mode, None, self._act_compact, self._act_copy, self._act_read,
                    self._act_clear, self._act_visible, None, self._act_quit):
            self._context_menu.addSeparator() if act is None else self._context_menu.addAction(act)
        self._context_menu.aboutToShow.connect(self._refresh_actions)

        self._tray_menu = QMenu()
        self._tray_menu.setStyleSheet(menu_style)
        for act in (self._act_listen, self._act_mode, self._act_visible, None, self._act_copy, self._act_read,
                    self._act_clear, None, self._act_quit):
            self._tray_menu.addSeparator() if act is None else self._tray_menu.addAction(act)
        self._tray_menu.aboutToShow.connect(self._refresh_actions)

    def _build_tray(self) -> None:
        self._tray: QSystemTrayIcon | None = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            log.info("overlay: no system tray available; tray icon disabled")
            return
        self._tray = QSystemTrayIcon(self._icon_for(GREY), self)
        self._tray.setContextMenu(self._tray_menu)
        self._tray.setToolTip("Ecoa — loading")
        self._tray.activated.connect(self._on_tray_activated)
        self._tray.show()

    def _icon_for(self, rgb: _RGB) -> "QIcon":
        icon = self._icon_cache.get(rgb)
        if icon is None:
            icon = self._icon_cache[rgb] = make_mic_icon(rgb)
        return icon

    # ------------------------------------------------------------------ public slots
    @_guarded
    def on_transcript(self, ev: "TranscriptEvent") -> None:
        """Partial -> grey italic tail (replaced each time); final -> committed white text."""
        text = (getattr(ev, "text", "") or "").strip()
        uid = int(getattr(ev, "utterance_id", 0))
        if not getattr(ev, "is_final", False):
            self._view.set_partial(uid, text)
            return
        self._view.commit_final(uid, text, getattr(ev, "created_at", None))
        ms = float(getattr(ev, "time_to_text_ms", 0.0) or 0.0) or float(getattr(ev, "latency_ms", 0.0) or 0.0)
        if ms > 0 and text:
            self._latency_chip.setText(f"{ms:,.0f} ms" if ms < 10_000 else f"{ms / 1000:.1f} s")
            self._style_chip(self._latency_chip, GREEN if ms < 600 else AMBER if ms < 1500 else RED)
            tip = [f"End-to-end: {ms:.0f} ms"]
            if getattr(ev, "latency_ms", 0):
                tip.append(f"Inference: {ev.latency_ms:.0f} ms")
            if getattr(ev, "rtf", 0):
                tip.append(f"RTF: {ev.rtf:.2f}")
            if getattr(ev, "audio_s", 0):
                tip.append(f"Audio: {ev.audio_s:.1f} s")
            if getattr(ev, "language", None):
                tip.append(f"Language: {ev.language}")
            self._latency_chip.setToolTip("\n".join(tip))

    @_guarded
    def on_correction_applied(self, match: Any) -> None:
        if self._view.apply_correction(match):
            self._correction_match = match
            self._undo_correction.show()

    @_guarded
    def on_correction_undone(self, match: Any) -> None:
        self._view.undo_correction(match)
        if self._correction_match is match:
            self._correction_match = None
            self._undo_correction.hide()

    @_guarded
    def _request_correction_undo(self, *_args: Any) -> None:
        if self._correction_match is not None:
            self.requestCorrectionUndo.emit(self._correction_match)

    @_guarded
    def on_level(self, rms: float) -> None:
        """Feed the mic level meter (RMS 0..1). Ignored unless listening."""
        self._meter.push_level(rms)

    @_guarded
    def on_state(self, st: "StatusEvent") -> None:
        """Update pill, meter, tray icon and placeholder from a StatusEvent."""
        key = _state_key(getattr(st, "state", "ready"))
        self._apply_state(key, getattr(st, "progress", None), getattr(st, "message", "") or "",
                          getattr(st, "detail", "") or "")

    @_guarded
    def set_mode(self, mode: str) -> None:
        """Show the OVERLAY / TYPING badge."""
        self._mode = "typing" if str(mode).lower() == "typing" else "overlay"
        self._mode_badge.setText(self._mode.upper())
        self._style_chip(self._mode_badge, VIOLET if self._mode == "typing" else BLUE)
        self._mode_badge.setToolTip("Text is typed into the focused app" if self._mode == "typing"
                                    else "Text is shown in this overlay only")

    @_guarded
    def toast(self, msg: str, level: str = "info", ms: int = 2500) -> None:
        """Slide-in notification inside the card (info / warn / error)."""
        self._toast.popup(str(msg), str(level or "info"), int(ms), self._card_rect())

    # ------------------------------------------------------------------ extra public API
    @_guarded
    def clear(self) -> None:
        """Clear the transcript locally (does not emit requestClear)."""
        self._view.clear_all()

    @_guarded
    def toggle_visibility(self) -> None:
        if self.isVisible():
            self._save_position()
            self.hide()
        else:
            self.show()  # WA_ShowWithoutActivating: appears without taking focus
            self.raise_()

    @_guarded
    def set_compact(self, compact: bool, anchor: bool = True) -> None:
        """Compact mode shows only the status pill and the level meter."""
        old = self.geometry()
        self._compact = bool(compact)
        for w in (self._mode_badge, self._latency_chip, self._view):
            w.setVisible(not self._compact)
        self._toast.hide()
        self._relayout()
        if anchor and old.isValid():
            # Keep the bottom-centre fixed so the card grows/shrinks "in place".
            self.move(old.center().x() - self.width() // 2, old.bottom() - self.height() + 1)
            self._save_position()
        self._settings.setValue("compact", self._compact)

    def read_aloud(self) -> None:
        """Speak the last final text (toggle: a second call stops the voice)."""
        self._speech.toggle(self.last_text)

    @property
    def last_text(self) -> str:
        """Last committed final (convenience for main's copy-last handler)."""
        return self._view.last_final

    # ------------------------------------------------------------------ state handling
    def _apply_state(self, key: str, progress: float | None, message: str, detail: str) -> None:
        self._state = key
        label, rgb, _ = _STATE_STYLE.get(key, (key.title(), GREY, False))
        self._pill.set_state(key, progress if key == "loading" else None)
        self._pill.setToolTip(" · ".join(x for x in (message, detail) if x) or label)
        listening = key in ("listening", "speaking")
        self._meter.set_color(AMBER if key == "speaking" else RED)
        self._meter.set_active(listening)
        self._view.set_placeholder(message or _DEFAULT_PLACEHOLDER.get(key, ""))
        if self._tray is not None:
            self._tray.setIcon(self._icon_for(rgb))
            self._tray.setToolTip(f"Ecoa — {label}" + (f"\n{message}" if message else ""))
        if key == "error" and message:
            self.toast(message, "error", 4000)

    def _refresh_actions(self) -> None:
        busy = self._state in ("listening", "speaking", "processing")
        self._act_listen.setText("Stop listening" if busy else "Start listening")
        self._act_listen.setEnabled(self._state not in ("loading",))
        self._act_mode.setText("Switch to overlay mode" if self._mode == "typing" else "Switch to typing mode")
        self._act_visible.setText("Hide overlay" if self.isVisible() else "Show overlay")
        self._act_compact.setChecked(self._compact)
        self._act_copy.setEnabled(bool(self._view.last_final))

    def _on_clear(self) -> None:
        self._view.clear_all()
        self.requestClear.emit()

    @_guarded
    def _on_tray_activated(self, reason: Any) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.toggle_visibility()

    # ------------------------------------------------------------------ geometry / settings
    def _card_rect(self) -> "QRectF":
        return QRectF(self.rect()).adjusted(SHADOW, SHADOW, -SHADOW, -SHADOW)

    def _relayout(self) -> None:
        width = (COMPACT_WIDTH if self._compact else int(getattr(self.cfg, "width", 560))) + 2 * SHADOW
        lay = self.layout()
        lay.activate()
        self.setFixedSize(width, lay.sizeHint().height())

    def _restore_position(self) -> None:
        pos = self._settings.value("pos")
        if isinstance(pos, QPoint):
            center = pos + QPoint(self.width() // 2, self.height() // 2)
            if QGuiApplication.screenAt(center) is not None:  # monitor may be gone
                self.move(pos)
                return
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        self.move(area.center().x() - self.width() // 2, area.bottom() - self.height() - 36)

    def _save_position(self) -> None:
        self._settings.setValue("pos", self.pos())

    @_guarded
    def _on_about_to_quit(self) -> None:
        self._save_position()
        self._settings.sync()
        if self._tray is not None:
            self._tray.hide()  # avoids a "ghost" tray icon on Windows

    # ------------------------------------------------------------------ Qt events
    @_guarded
    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        card = self._card_rect()

        # Soft shadow: concentric rounded rings with quadratically falling alpha, offset
        # slightly downward. Much cheaper than QGraphicsDropShadowEffect, which would
        # re-blur the whole card on every 60 fps meter repaint.
        p.setBrush(Qt.BrushStyle.NoBrush)
        for i in range(1, SHADOW + 1):
            a = int(30 * (1.0 - i / (SHADOW + 1)) ** 2)
            if a <= 0:
                continue
            p.setPen(QPen(QColor(0, 0, 0, a), 1.0))
            ring = card.adjusted(-i, -i + 3, i, i + 3)
            p.drawRoundedRect(ring, RADIUS + i, RADIUS + i)

        path = QPainterPath()
        path.addRoundedRect(card, RADIUS, RADIUS)
        grad = QLinearGradient(card.topLeft(), card.bottomLeft())
        grad.setColorAt(0.0, _qc(CARD_TOP, self._bg_alpha))
        grad.setColorAt(1.0, _qc(CARD_BOTTOM, self._bg_alpha))
        p.fillPath(path, QBrush(grad))

        # 1 px hairline border, a touch brighter at the top like lit glass.
        border = QLinearGradient(card.topLeft(), card.bottomLeft())
        border.setColorAt(0.0, QColor(255, 255, 255, 34))
        border.setColorAt(1.0, QColor(255, 255, 255, 14))
        p.setPen(QPen(QBrush(border), 1.0))
        p.drawRoundedRect(card.adjusted(0.5, 0.5, -0.5, -0.5), RADIUS, RADIUS)
        p.end()

    @_guarded
    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self._drag_moved = False
            event.accept()

    @_guarded
    def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            self._drag_moved = True
            event.accept()

    @_guarded
    def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._drag_offset is not None:
            self._drag_offset = None
            if self._drag_moved:
                self._save_position()
            event.accept()

    @_guarded
    def mouseDoubleClickEvent(self, event: Any) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.set_compact(not self._compact)
            event.accept()

    @_guarded
    def contextMenuEvent(self, event: Any) -> None:  # noqa: N802
        self._context_menu.popup(event.globalPos())
        event.accept()

    @_guarded
    def closeEvent(self, event: Any) -> None:  # noqa: N802
        self._save_position()
        if self._tray is not None:
            self._tray.hide()
        super().closeEvent(event)


# =========================================================================== demo
def _demo() -> int:  # pragma: no cover - interactive
    """Fake a live session with timers: loading, partials growing into finals, levels, toasts."""
    import os
    import random
    from types import SimpleNamespace

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    if not QT_AVAILABLE:
        print(f"PyQt6 not installed ({_QT_IMPORT_ERROR}); cannot run the overlay demo.")
        return 1

    # Allow `py -m ecoa.presentation.overlay` for the diagnostic preview.
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    try:
        from ecoa.application.settings import UIConfig as _UIConfig
        cfg: Any = _UIConfig()
    except Exception:  # noqa: BLE001
        cfg = SimpleNamespace(opacity=0.88, width=560, max_lines=6, font_family="Segoe UI",
                              font_size=13, start_mode="overlay")
    try:  # events needs numpy; fall back to look-alike objects so the demo always runs
        from ecoa.application.contracts import AppState, StatusEvent as _SE, TranscriptEvent as _TE

        def status(state: str, message: str = "", progress: float | None = None) -> Any:
            return _SE(AppState(state), message, "small · int8 · cpu", progress)

        def transcript(uid: int, text: str, final: bool, ms: float = 0.0) -> Any:
            return _TE(uid, text, final, "en", latency_ms=ms * 0.7, rtf=0.18, audio_s=2.4,
                       time_to_text_ms=ms)
    except Exception:  # noqa: BLE001
        def status(state: str, message: str = "", progress: float | None = None) -> Any:
            return SimpleNamespace(state=state, message=message, detail="demo", progress=progress)

        def transcript(uid: int, text: str, final: bool, ms: float = 0.0) -> Any:
            return SimpleNamespace(utterance_id=uid, text=text, is_final=final, language="en",
                                   latency_ms=ms * 0.7, rtf=0.18, audio_s=2.4, time_to_text_ms=ms)

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    gui = OverlayGUI(cfg)
    gui.requestQuit.connect(app.quit)
    gui.requestToggleMode.connect(lambda: gui.set_mode("overlay" if gui._mode == "typing" else "typing"))
    gui.requestCopyLast.connect(lambda: (QGuiApplication.clipboard().setText(gui.last_text),
                                         gui.toast("Copied to clipboard")))
    gui.requestToggleListen.connect(lambda: gui.toast("Listen toggled (demo)", "info"))
    gui.show()

    sentences = [
        "Ecoa turns your voice into text in real time.",
        "Partials appear in grey while you are still speaking.",
        "When you pause, the final text is committed in white.",
        "Everything runs locally, so nothing leaves your machine.",
        "Double-click the card to switch to the compact view.",
    ]
    speaking = {"on": False}

    # Level noise: low floor while silent, bursty syllables while "speaking".
    def push_level() -> None:
        if speaking["on"]:
            rms = random.uniform(0.03, 0.22) * (0.5 + 0.5 * abs(math.sin(time.monotonic() * 7)))
        else:
            rms = random.uniform(0.001, 0.006)
        gui.on_level(rms)

    level_timer = QTimer()
    level_timer.timeout.connect(push_level)
    level_timer.start(50)  # ~20 Hz like the real AudioStreamer

    # Timeline as (delay_ms, action) steps executed in sequence with single-shot timers.
    steps: list[tuple[int, Callable[[], None]]] = []
    for i in range(11):
        steps.append((180, lambda i=i: gui.on_state(status("loading", "Loading model small", i / 10))))
    steps.append((300, lambda: gui.on_state(status("ready"))))
    steps.append((10, lambda: gui.toast("Model ready · small · int8 · cpu", "info")))
    steps.append((1200, lambda: gui.on_state(status("listening"))))

    for uid, sentence in enumerate(sentences, start=1):
        words = sentence.rstrip(".").split()
        steps.append((900, lambda: (speaking.update(on=True), gui.on_state(status("speaking")))))
        for n in range(1, len(words) + 1):
            steps.append((260, lambda u=uid, n=n, w=words: gui.on_transcript(
                transcript(u, " ".join(w[:n]).lower(), False))))
        steps.append((500, lambda: (speaking.update(on=False), gui.on_state(status("processing")))))
        steps.append((random.randint(250, 900), lambda u=uid, s=sentence: gui.on_transcript(
            transcript(u, s, True, random.uniform(280, 1700)))))
        steps.append((10, lambda: gui.on_state(status("listening"))))
        if uid == 2:
            steps.append((400, lambda: (gui.set_mode("typing"), gui.toast("Typing mode: text goes to the focused app", "warn"))))
        if uid == 4:
            steps.append((400, lambda: gui.toast("Audio device hiccup, reconnecting…", "error", 2200)))
            steps.append((10, lambda: gui.set_mode("overlay")))
    steps.append((1500, lambda: gui.on_state(status("ready"))))

    def run(idx: int = 0) -> None:
        if idx >= len(steps):
            QTimer.singleShot(2500, lambda: (gui.clear(), run(0)))  # loop the demo forever
            return
        delay, action = steps[idx]

        def fire() -> None:
            try:
                action()
            finally:
                run(idx + 1)

        QTimer.singleShot(delay, fire)

    run()
    return app.exec()


if __name__ == "__main__":
    sys.exit(_demo())
