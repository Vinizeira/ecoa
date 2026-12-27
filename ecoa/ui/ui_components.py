"""
Custom painted widgets for the Ecoa premium UI.

Components
----------
* :class:`WaveformVisualizer` - ~40 rounded, vertically mirrored bars driven by the
  mic RMS, with fast-attack / slow-release smoothing, an idle "breathing" wave when
  paused and a smooth ~400 ms decay to flat when speech stops.
* :class:`TranscriptionLabel` - committed finals in the primary text colour, the
  current partial in muted italic with a dotted underline + shimmer (provisional),
  and a "settle" animation for each new final (slide-up + fade-in, then a brief
  accent highlight and a check mark that ease back to normal text).
* :class:`StatusDot` - green listening, amber processing, grey paused, red error;
  soft glow, radar-ring / breathing pulse, animated colour transitions.
* :class:`IconButton` - inline SVG icons rendered with QSvgRenderer; hover / pressed /
  disabled / checked states with colour cross-fades and a drop-shadow glow.
* :class:`GlassPanel` - simulated frosted glass (translucent gradient, aurora accent
  glow, 1 px inner highlight) with optional painted shadow, plus
  :func:`enable_native_backdrop` for a real Windows acrylic backdrop when available.
* :class:`Toast` - slide/fade notification banner painted inside a window.

Rules shared by every component
-------------------------------
* GUI thread only; every Qt override / slot is wrapped in :func:`guarded` because
  PyQt6 aborts the process when an exception escapes into the event loop.
* Animation timers run only while visible *and* animating (60 fps = 16 ms ticks);
  idle widgets cost nothing.
* Colours come from :func:`theme.current_theme`; widgets subscribe weakly to theme
  changes and repaint, so a theme switch never leaks dead widgets.
* PyQt6 is imported behind a guard: this module imports (and ``py_compile``s) without
  Qt, but constructing a widget then raises a clear error.
"""
from __future__ import annotations

import functools
import logging
import math
import os
import sys
import time
import weakref
from typing import Any, Callable

from . import icons
from .theme import MOTION, RGBA, Theme, current_theme, mix, subscribe, to_hex, with_alpha

log = logging.getLogger(__name__)

# --------------------------------------------------------------------------- Qt import guard
try:
    from PyQt6.QtCore import (
        QByteArray,
        QEasingCurve,
        QEvent,
        QObject,
        QPointF,
        QRectF,
        QSize,
        Qt,
        QTimer,
        QVariantAnimation,
        pyqtSignal,
    )
    from PyQt6.QtGui import (
        QBrush,
        QColor,
        QFont,
        QFontMetricsF,
        QImage,
        QLinearGradient,
        QPainter,
        QPainterPath,
        QPen,
        QPixmap,
        QRadialGradient,
        QTextBlockFormat,
        QTextCharFormat,
        QTextCursor,
        QTextDocument,
    )
    from PyQt6.QtSvg import QSvgRenderer
    from PyQt6.QtWidgets import (
        QAbstractButton,
        QApplication,
        QFrame,
        QGraphicsDropShadowEffect,
        QGraphicsEffect,
        QLabel,
        QPushButton,
        QScrollArea,
        QSizePolicy,
        QWidget,
    )

    QT_AVAILABLE = True
    _QT_IMPORT_ERROR: Exception | None = None
except ImportError as _exc:  # pragma: no cover - depends on the environment
    QT_AVAILABLE = False
    _QT_IMPORT_ERROR = _exc

    # Stand-ins so class bodies below can be *defined* without Qt; never executed.
    class QWidget:  # type: ignore[no-redef]
        pass

    class QAbstractButton(QWidget):  # type: ignore[no-redef]
        pass

    class QScrollArea(QWidget):  # type: ignore[no-redef]
        pass

    class QObject:  # type: ignore[no-redef]
        pass

    class QGraphicsEffect(QObject):  # type: ignore[no-redef]
        pass

    def pyqtSignal(*_a: Any, **_k: Any) -> Any:  # type: ignore[no-redef]
        return None


def require_qt() -> None:
    """Raise a clear error when a widget is constructed without PyQt6."""
    if not QT_AVAILABLE:
        raise RuntimeError(f"PyQt6 (with QtSvg) is required for the premium UI: {_QT_IMPORT_ERROR}")


# --------------------------------------------------------------------------- pure helpers
def rms_to_level(rms: float, floor_db: float = -60.0, ceil_db: float = -10.0) -> float:
    """Map linear mic RMS to a perceptual 0..1 level through dBFS.

    Speech RMS is roughly 0.02-0.2 (-34..-14 dBFS). A linear scale would make
    normal speech look tiny and peaks look huge; the ear (and the eye) judge
    loudness logarithmically, so -60 dB -> 0 and -10 dB -> 1, clamped.
    """
    if not rms or rms <= 0.0 or rms != rms:  # 0, negative or NaN
        return 0.0
    db = 20.0 * math.log10(max(float(rms), 1e-9))
    return max(0.0, min(1.0, (db - floor_db) / (ceil_db - floor_db)))


def smooth_step(current: float, target: float, dt: float, attack_s: float, release_s: float) -> float:
    """One-pole envelope follower with direction-dependent time constants.

    ``alpha = 1 - exp(-dt / tau)`` makes the response frame-rate independent: the
    same feel at 60 fps or when frames are dropped. Fast attack makes syllables
    "pop"; slow release lets bars glide down instead of flickering.
    """
    tau = attack_s if target > current else release_s
    if tau <= 0:
        return target
    return current + (target - current) * (1.0 - math.exp(-max(0.0, dt) / tau))


def ease_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1.0 - (1.0 - t) ** 3


# Springs (motion/popmotion style): (stiffness, damping) for unit mass.
SPRING_PRESS = (1600.0, 80.0)     # critically damped (zeta 1.0): ~100 ms squash, no bounce
SPRING_RELEASE = (700.0, 37.0)    # zeta ~0.7 (bounce 0.3): ~4 % overshoot of the travel, settles in ~200 ms


def spring_step(x: float, v: float, target: float, k: float, c: float, dt: float) -> tuple[float, float]:
    """One semi-implicit Euler step of a damped spring; keeps velocity, so retargeting never jumps."""
    v += (-k * (x - target) - c * v) * dt
    return x + v * dt, v


@functools.lru_cache(maxsize=1)
def reduced_motion() -> bool:
    """True when Windows "Show animations in Windows" (client-area animation) is off."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        on = ctypes.c_int(1)
        ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(on), 0)  # SPI_GETCLIENTAREAANIMATION
        return not on.value
    except Exception:  # noqa: BLE001 - unknown means animate
        return False


def ease_in_out_sine(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return -(math.cos(math.pi * t) - 1.0) / 2.0


def guarded(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Log and swallow exceptions at the Python/Qt boundary (PyQt6 aborts otherwise)."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except RuntimeError as exc:
            # "wrapped C/C++ object has been deleted": a late timer/animation callback.
            if "has been deleted" in str(exc):
                return None
            log.exception("ui: error in %s", fn.__qualname__)
        except Exception:  # noqa: BLE001 - boundary between Python and the Qt event loop
            log.exception("ui: error in %s", fn.__qualname__)
        return None

    return wrapper


def subscribe_weak(method: Callable[[Theme], None]) -> None:
    """Subscribe a bound method to theme changes without keeping its widget alive."""
    ref = weakref.WeakMethod(method)  # type: ignore[arg-type]
    holder: dict[str, Callable[[], None]] = {}

    def relay(theme: Theme) -> None:
        m = ref()
        if m is None:
            holder["unsub"]()
            return
        try:
            m(theme)
        except RuntimeError:  # C++ side already deleted
            holder["unsub"]()

    holder["unsub"] = subscribe(relay)


def enum_int(*values: Any) -> int:
    """OR together PyQt6 enum/flag members as a plain int.

    PyQt6 exposes Qt flags as Python ``enum.Flag`` members; mixing different flag
    types (AlignmentFlag | TextFlag) or passing them where Qt wants an ``int``
    is only portable through ``.value``.
    """
    out = 0
    for v in values:
        out |= int(getattr(v, "value", v))
    return out


def qcolor(c: RGBA, alpha: int | None = None) -> "QColor":
    return QColor(c[0], c[1], c[2], c[3] if alpha is None else max(0, min(255, int(alpha))))


def ui_font(px: int, weight: "QFont.Weight | None" = None, italic: bool = False) -> "QFont":
    f = QFont(current_theme().font_family)
    f.setPixelSize(int(px))
    if weight is not None:
        f.setWeight(weight)
    f.setItalic(italic)
    f.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
    return f


_SVG_CACHE: dict[tuple[str, str, int, float], "QPixmap"] = {}


def svg_pixmap(name: str, color_hex: str, size: int, dpr: float = 1.0) -> "QPixmap":
    """Render an inline SVG icon at ``size`` logical px in ``color_hex`` (HiDPI aware, cached)."""
    key = (name, color_hex, int(size), round(float(dpr), 2))
    pm = _SVG_CACHE.get(key)
    if pm is not None:
        return pm
    phys = max(1, int(round(size * dpr)))
    img = QImage(phys, phys, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    renderer = QSvgRenderer(QByteArray(icons.svg_for(name, color_hex)))
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(p, QRectF(0, 0, phys, phys))
    p.end()
    pm = QPixmap.fromImage(img)
    pm.setDevicePixelRatio(dpr)
    if len(_SVG_CACHE) > 512:  # hover cross-fades use 2-3 colours per icon; keep it bounded
        _SVG_CACHE.clear()
    _SVG_CACHE[key] = pm
    return pm


def svg_icon_image(name: str, color_hex: str, size: int = 64) -> "QPixmap":
    """Convenience for tray icons and window icons."""
    return svg_pixmap(name, color_hex, size, 1.0)


def apply_drop_shadow(widget: "QWidget", blur: float = 32.0, dy: float = 8.0,
                      color: RGBA | None = None) -> "QGraphicsDropShadowEffect":
    """Attach a QGraphicsDropShadowEffect (QSS has no box-shadow).

    Use it on *static* surfaces only: the effect re-renders and re-blurs the whole
    widget subtree whenever anything inside repaints, which is too expensive for
    windows hosting a 60 fps waveform (GlassPanel paints those shadows itself).
    """
    eff = QGraphicsDropShadowEffect(widget)
    eff.setBlurRadius(blur)
    eff.setOffset(0, dy)
    eff.setColor(qcolor(color or current_theme().rgba("shadow")))
    widget.setGraphicsEffect(eff)
    return eff


# --------------------------------------------------------------------------- native backdrop
def native_backdrop_wanted(preference: bool = False) -> bool:
    """Is the native backdrop wanted? OFF by default; opt in via Settings or ``ECOA_BACKDROP=1``.

    ``ECOA_BACKDROP`` (``WF_BACKDROP`` legacy) wins over the stored preference in both
    directions (``0`` forces it off).
    """
    env = os.environ.get("ECOA_BACKDROP", os.environ.get("WF_BACKDROP"))
    if env is not None and env.strip() != "":
        return env.strip().lower() in ("1", "true", "yes", "on")
    return bool(preference)


def enable_native_backdrop(widget: "QWidget", dark: bool = True,
                           tint: RGBA = (20, 24, 33, 110), enabled: bool | None = None) -> str:
    """Try to put a real blurred backdrop behind a top-level ``widget``.

    Returns the backend that was accepted, or ``"none"`` (simulated glass only).

    What works where (best effort, failures are silent):

    * **Windows 11 22H2+ (build >= 22621)** - ``DwmSetWindowAttribute(
      DWMWA_SYSTEMBACKDROP_TYPE=38, DWMSBT_TRANSIENTWINDOW=3)`` = system acrylic,
      after ``DwmExtendFrameIntoClientArea(-1)``. DWM also rounds the corners
      (``DWMWA_WINDOW_CORNER_PREFERENCE=33``) and follows dark mode (attr 20).
      Caveat: Qt translucent windows are *layered*; some builds accept the call but
      draw no backdrop. The glass paint therefore keeps enough opacity to stay
      readable either way.
    * **Windows 10 1803+ / Windows 11 21H2** - undocumented
      ``SetWindowCompositionAttribute(WCA_ACCENT_POLICY=19,
      ACCENT_ENABLE_ACRYLICBLURBEHIND=4)`` with a tint colour (AABBGGRR). Works on
      frameless translucent Qt windows; on Windows 10 dragging can lag.
    * **macOS / Linux** - not implemented here (would need NSVisualEffectView via
      PyObjC or compositor-specific hints such as KWin blur); simulated glass is used.

    Disabled by default (it can cause trails / flicker on some GPUs): it only runs when
    ``enabled`` is true, or - if ``enabled`` is None - when ``ECOA_BACKDROP=1`` is set.
    """
    if enabled is None:
        enabled = native_backdrop_wanted(False)
    if sys.platform != "win32" or not enabled:
        return "none"
    try:
        import ctypes
        from ctypes import wintypes

        hwnd = wintypes.HWND(int(widget.winId()))
        build = sys.getwindowsversion().build  # type: ignore[attr-defined]
        dwm = ctypes.windll.dwmapi  # type: ignore[attr-defined]

        def set_attr(attr: int, value: int) -> bool:
            v = ctypes.c_int(value)
            return dwm.DwmSetWindowAttribute(hwnd, wintypes.DWORD(attr), ctypes.byref(v),
                                             ctypes.sizeof(v)) == 0

        set_attr(20, 1 if dark else 0)              # DWMWA_USE_IMMERSIVE_DARK_MODE
        if build >= 22000:
            set_attr(33, 2)                          # DWMWA_WINDOW_CORNER_PREFERENCE = ROUND
        if build >= 22621:
            class MARGINS(ctypes.Structure):
                _fields_ = [("cxLeftWidth", ctypes.c_int), ("cxRightWidth", ctypes.c_int),
                            ("cyTopHeight", ctypes.c_int), ("cyBottomHeight", ctypes.c_int)]

            margins = MARGINS(-1, -1, -1, -1)
            dwm.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(margins))
            if set_attr(38, 3):                      # DWMWA_SYSTEMBACKDROP_TYPE = TRANSIENTWINDOW
                return "dwm-acrylic"

        class ACCENTPOLICY(ctypes.Structure):
            _fields_ = [("AccentState", ctypes.c_int), ("AccentFlags", ctypes.c_int),
                        ("GradientColor", ctypes.c_uint), ("AnimationId", ctypes.c_int)]

        class WINCOMPATTRDATA(ctypes.Structure):
            _fields_ = [("Attribute", ctypes.c_int), ("Data", ctypes.c_void_p),
                        ("SizeOfData", ctypes.c_size_t)]

        r, g, b, a = tint
        abgr = (a << 24) | (b << 16) | (g << 8) | r
        accent = ACCENTPOLICY(4, 2, abgr, 0)         # ACRYLICBLURBEHIND, draw all borders
        data = WINCOMPATTRDATA(19, ctypes.cast(ctypes.pointer(accent), ctypes.c_void_p),
                               ctypes.sizeof(accent))
        fn = ctypes.windll.user32.SetWindowCompositionAttribute  # type: ignore[attr-defined]
        fn.argtypes = [wintypes.HWND, ctypes.POINTER(WINCOMPATTRDATA)]
        fn.restype = wintypes.BOOL
        if fn(hwnd, ctypes.byref(data)):
            return "swca-acrylic"
    except Exception as exc:  # noqa: BLE001 - purely cosmetic, never fatal
        log.debug("ui: native backdrop unavailable: %s", exc)
    return "none"


# =========================================================================== GlassPanel
class GlassPanel(QWidget):
    """Frosted-glass surface painted with QPainter (no noise texture, no images).

    Layers, back to front:
      1. painted soft shadow rings inside ``shadow_margin`` (cheap, unlike a blur effect),
      2. vertical translucent gradient ``glass_top -> glass_bottom`` (alpha follows the
         user's opacity setting via the theme),
      3. "aurora": a faint radial accent glow near the top-left - the brand personality,
      4. top sheen: white -> transparent over the upper third (light hitting glass),
      5. 1 px inner highlight border, brighter at the top edge.

    When a real backdrop blur is active (``backdrop_active``), the gradient alpha is
    reduced so the blur shows through, while staying readable if DWM ignores it.
    """

    def __init__(self, parent: "QWidget | None" = None, radius: float = 20.0,
                 shadow_margin: int = 0, aurora: bool = False) -> None:
        require_qt()
        super().__init__(parent)
        self._radius = float(radius)
        self._margin = int(shadow_margin)
        self._aurora = aurora
        self.backdrop_active = False
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        subscribe_weak(self._on_theme)

    # ------------------------------------------------------------------ API
    def set_radius(self, radius: float) -> None:
        self._radius = float(radius)
        self.update()

    def set_shadow_margin(self, margin: int) -> None:
        self._margin = int(margin)
        self.update()

    @property
    def shadow_margin(self) -> int:
        return self._margin

    def glass_rect(self) -> "QRectF":
        m = self._margin
        return QRectF(self.rect()).adjusted(m, m, -m, -m - (2 if m else 0))

    def _on_theme(self, _theme: Theme) -> None:
        self.update()

    # ------------------------------------------------------------------ painting
    @guarded
    def paintEvent(self, _event: Any) -> None:  # noqa: N802 - Qt naming
        th = current_theme()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.glass_rect()
        r = min(self._radius, rect.height() / 2.0, rect.width() / 2.0)

        if self._margin > 0:
            # Soft shadow: concentric rings with quadratically falling alpha, offset
            # downward (key light from above). ~margin draw calls, no blur pass.
            shadow = th.rgba("shadow")
            p.setBrush(Qt.BrushStyle.NoBrush)
            for i in range(1, self._margin + 1):
                a = int(shadow[3] * 0.32 * (1.0 - i / (self._margin + 1)) ** 2)
                if a <= 0:
                    continue
                p.setPen(QPen(qcolor(shadow, a), 1.0))
                ring = rect.adjusted(-i, -i + 3, i, i + 3)
                p.drawRoundedRect(ring, r + i, r + i)

        path = QPainterPath()
        path.addRoundedRect(rect, r, r)
        factor = 0.8 if self.backdrop_active else 1.0
        top, bottom = th.rgba("glass_top"), th.rgba("glass_bottom")
        grad = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        grad.setColorAt(0.0, qcolor(top, int(top[3] * factor)))
        grad.setColorAt(1.0, qcolor(bottom, int(bottom[3] * factor)))
        p.fillPath(path, QBrush(grad))

        p.save()
        p.setClipPath(path)
        if self._aurora:
            accent = th.rgba("accent")
            glow = QRadialGradient(QPointF(rect.left() + rect.width() * 0.18, rect.top()),
                                   max(rect.width(), rect.height()) * 0.75)
            glow.setColorAt(0.0, qcolor(accent, 30 if th.is_dark else 22))
            glow.setColorAt(1.0, qcolor(accent, 0))
            p.fillRect(rect, QBrush(glow))
        p.restore()                                              # v3.1: no outline, flat fill only
        p.end()


# =========================================================================== WaveformVisualizer
class WaveformVisualizer(QWidget):
    """Mirrored rounded-bar waveform driven by a scalar mic level.

    DSP / animation notes
    ---------------------
    * Input is linear RMS from the mic (~20 Hz); :func:`rms_to_level` maps it via
      dBFS (-60..-10 dB) to 0..1.
    * A single scalar becomes a lively "spectrum" without an FFT: each bar gets a
      centre-weighted gain profile and a slow per-bar sine wobble with its own
      phase, so bars move organically yet stay in sync with the voice.
    * Each bar follows its target with :func:`smooth_step` - attack 25 ms, release
      180 ms - so after speech stops bars glide to flat in ~400 ms (2.2 tau).
    * Level pushes older than 150 ms count as silence: if frames stop arriving the
      waveform still decays instead of freezing mid-air.
    * Paused (not listening): bars glide to a calm static low profile and the timer
      stops - an idle app costs 0 timers (no "breathing" animation).
    * The 16 ms timer runs only while visible and something moves (speech, or the
      ~400 ms decay after it); once settled it stops and the next push restarts it.
    """

    ATTACK_S = 0.025
    RELEASE_S = 0.18
    STALE_S = 0.15

    def __init__(self, bars: int = 40, parent: "QWidget | None" = None, glow: bool = False) -> None:
        require_qt()
        super().__init__(parent)
        self._n = max(8, int(bars))
        c = (self._n - 1) / 2.0
        # Gaussian centre weighting (sigma ~ 42 % of width) with a 30 % floor.
        self._profile = [0.30 + 0.70 * math.exp(-(((i - c) / (0.42 * self._n)) ** 2)) for i in range(self._n)]
        self._phase = [(i * 2.399963) % (2 * math.pi) for i in range(self._n)]   # golden angle
        self._speed = [4.2 + 2.6 * ((i * 0.618034) % 1.0) for i in range(self._n)]
        self._input = 0.0
        self._last_push = 0.0
        self._levels = [0.06 * pr for pr in self._profile]       # starts at the resting profile
        self._mode = "paused"            # "active" | "paused" | "error"
        self._t0 = time.monotonic()
        self._last_tick = self._t0
        self._glow = glow
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumHeight(16)
        subscribe_weak(self._on_theme)

    # ------------------------------------------------------------------ API
    def sizeHint(self) -> "QSize":  # noqa: N802
        return QSize(self._n * 6, 40)

    @guarded
    def push_level(self, rms: float) -> None:
        """Feed raw RMS (0..1). Ignored while paused (the breathing wave owns the bars)."""
        if self._mode != "active":
            return
        self._input = rms_to_level(rms)
        self._last_push = time.monotonic()
        self._ensure_running()

    @guarded
    def set_mode(self, mode: str) -> None:
        """'active' (listening), 'paused' (idle breathing) or 'error' (flat, red)."""
        mode = mode if mode in ("active", "paused", "error") else "paused"
        if mode == self._mode:
            return
        self._mode = mode
        if mode != "active":
            self._input = 0.0
        self._ensure_running()
        self.update()

    @property
    def mode(self) -> str:
        return self._mode

    def _on_theme(self, _theme: Theme) -> None:
        self.update()

    # ------------------------------------------------------------------ animation
    def _ensure_running(self) -> None:
        if self.isVisible() and not self._timer.isActive():
            self._last_tick = time.monotonic()
            self._timer.start()

    @guarded
    def _tick(self) -> None:
        now = time.monotonic()
        dt = max(0.001, min(0.1, now - self._last_tick))
        self._last_tick = now
        t = now - self._t0
        level = self._input if (self._mode == "active" and now - self._last_push < self.STALE_S) else 0.0
        resting = 0.06 if self._mode == "paused" else 0.0   # paused: a calm, *static* low profile

        moving = False
        for i in range(self._n):
            wobble = 0.55 + 0.45 * (0.5 + 0.5 * math.sin(t * self._speed[i] + self._phase[i]))
            target = max(level * self._profile[i] * wobble, resting * self._profile[i])
            new = smooth_step(self._levels[i], target, dt, self.ATTACK_S, self.RELEASE_S)
            if abs(new - target) > 0.002:
                moving = True
            self._levels[i] = new

        if not moving and level == 0.0:
            # Settled (decayed to flat / resting): 0 timers until the next level push or mode change.
            self._levels = [resting * self._profile[i] for i in range(self._n)]
            self._timer.stop()
        self.update()

    # ------------------------------------------------------------------ Qt events
    @guarded
    def showEvent(self, event: Any) -> None:  # noqa: N802
        super().showEvent(event)
        self._ensure_running()

    @guarded
    def hideEvent(self, event: Any) -> None:  # noqa: N802
        super().hideEvent(event)
        self._timer.stop()

    @guarded
    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        th = current_theme()
        w, h = float(self.width()), float(self.height())
        if w <= 0 or h <= 0:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        slot = w / self._n
        bar_w = max(2.0, min(6.0, slot * 0.56))
        cy = h / 2.0
        min_half = bar_w / 2.0
        max_half = h / 2.0 - 1.0

        path = QPainterPath()
        for i, lv in enumerate(self._levels):
            half = min_half + max(0.0, min(1.0, lv)) * (max_half - min_half)
            x = i * slot + (slot - bar_w) / 2.0
            path.addRoundedRect(QRectF(x, cy - half, bar_w, 2 * half), bar_w / 2.0, bar_w / 2.0)

        if self._mode == "error":
            c1 = c2 = th.rgba("danger")
            alpha = 200
        elif self._mode == "paused":
            idle = th.rgba("idle")
            c1, c2 = mix(idle, th.rgba("accent"), 0.25), idle
            alpha = 150
        else:
            c1, c2 = th.rgba("accent"), th.rgba("accent_2")
            alpha = 255
        grad = QLinearGradient(QPointF(0, 0), QPointF(w, 0))
        grad.setColorAt(0.0, qcolor(c1, alpha))
        grad.setColorAt(0.5, qcolor(c2, alpha))
        grad.setColorAt(1.0, qcolor(c1, alpha))

        if self._glow and self._mode == "active":
            # Cheap glow: the same path stroked wide and faint underneath (no blur effect).
            p.setPen(QPen(QBrush(grad), bar_w * 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.setOpacity(0.16)
            p.drawPath(path)
            p.setOpacity(1.0)
        p.setPen(Qt.PenStyle.NoPen)
        p.fillPath(path, QBrush(grad))
        p.end()


# =========================================================================== StatusDot
#: state key -> (palette role, pulse style)
_DOT_STYLE: dict[str, tuple[str, str]] = {
    "listening": ("success", "ring"),
    "speaking": ("success", "ring_fast"),
    "processing": ("warning", "breathe"),
    "loading": ("warning", "breathe"),
    "ready": ("idle", "none"),
    "paused": ("idle", "none"),
    "error": ("danger", "glow"),
}


class StatusDot(QWidget):
    """8 px status dot with soft glow and state-specific pulse.

    * listening: radar ring expanding and fading every 1.6 s (speaking: 0.9 s),
    * processing / loading: breathing glow (0.9 s),
    * paused (ready): static grey, no timer,
    * error: static red with a stronger halo.
    Colour changes cross-fade over ``MOTION['base']`` ms.
    """

    def __init__(self, parent: "QWidget | None" = None, diameter: int = 8,
                 color_role: str | None = None) -> None:
        require_qt()
        super().__init__(parent)
        self._d = float(diameter)
        self._key = "ready"
        self._fixed_role = color_role         # e.g. "on_role" when the dot sits on a filled chip
        self._role, self._pulse = _DOT_STYLE["ready"]
        self._role = color_role or self._role
        self._color = qcolor(current_theme().rgba(self._role))
        self._t0 = time.monotonic()
        self._timer = QTimer(self)
        self._timer.setInterval(33)          # pulses are slow (0.9-1.6 s): 30 fps is plenty
        self._timer.timeout.connect(self.update)
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(MOTION["base"])
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_color)
        side = int(self._d * 2.5 + 4)
        self.setFixedSize(side, side)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        subscribe_weak(self._on_theme)

    @guarded
    def set_state(self, key: str) -> None:
        key = key if key in _DOT_STYLE else "ready"
        self._key = key
        role, pulse = _DOT_STYLE[key]
        role = self._fixed_role or role
        self._pulse = pulse
        if role != self._role:
            self._role = role
            self._anim.stop()
            self._anim.setStartValue(QColor(self._color))
            self._anim.setEndValue(qcolor(current_theme().rgba(role)))
            self._anim.start()
        self._t0 = time.monotonic()
        self._sync_timer()
        self.update()

    @property
    def state(self) -> str:
        return self._key

    def _sync_timer(self) -> None:
        if self._pulse in ("ring", "ring_fast", "breathe") and self.isVisible():
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()

    @guarded
    def _on_color(self, value: Any) -> None:
        if isinstance(value, QColor):
            self._color = value
            self.update()

    def _on_theme(self, theme: Theme) -> None:
        self._color = qcolor(theme.rgba(self._role))
        self.update()

    @guarded
    def showEvent(self, event: Any) -> None:  # noqa: N802
        super().showEvent(event)
        self._sync_timer()

    @guarded
    def hideEvent(self, event: Any) -> None:  # noqa: N802
        super().hideEvent(event)
        self._timer.stop()

    @guarded
    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QPointF(self.width() / 2.0, self.height() / 2.0)
        r = self._d / 2.0
        col = self._color
        t = time.monotonic() - self._t0
        p.setPen(Qt.PenStyle.NoPen)

        dot_alpha = 255
        if self._pulse == "breathe":
            s = 0.5 + 0.5 * math.sin(t * 2 * math.pi / 0.9)
            dot_alpha = int(180 + 75 * s)

        if self._pulse in ("ring", "ring_fast"):
            period = 0.9 if self._pulse == "ring_fast" else 1.6
            ph = (t % period) / period
            ring_r = r + (self.width() / 2.0 - r - 1) * ease_out_cubic(ph)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(col.red(), col.green(), col.blue(), int(170 * (1 - ph) ** 2)), 1.5))
            p.drawEllipse(c, ring_r, ring_r)
            p.setPen(Qt.PenStyle.NoPen)

        p.setBrush(QColor(col.red(), col.green(), col.blue(), dot_alpha))
        p.drawEllipse(c, r, r)
        p.end()


# =========================================================================== button motion
class Spring(QObject):
    """Interruptible spring driver: ``to`` retargets from the current value *and* velocity."""

    REST = 0.02             # of a 0..1 travel: under 0.1 px of lip, under 0.1 % of scale

    def __init__(self, parent: "QObject", value: float, on_value: Callable[[float], None]) -> None:
        super().__init__(parent)
        self.value = self.target = float(value)
        self.velocity = 0.0
        self._params = SPRING_RELEASE
        self._on_value = on_value
        self._last = 0.0
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)

    def to(self, target: float, params: tuple[float, float]) -> None:
        self.target, self._params = float(target), params
        self._run()

    def snap(self, value: float) -> None:
        self._timer.stop()
        self.value = self.target = float(value)
        self.velocity = 0.0
        self._on_value(self.value)

    def _run(self) -> None:
        if reduced_motion():
            self.snap(self.target)
        elif not self._timer.isActive():
            self._last = time.perf_counter()
            self._timer.start()

    @guarded
    def _tick(self) -> None:
        now = time.perf_counter()
        dt, self._last = min(0.05, now - self._last), now
        n = max(1, math.ceil(dt / 0.004))      # 4 ms substeps: Euler stays stable for stiff springs
        x, v = self.value, self.velocity
        for _ in range(n):
            x, v = spring_step(x, v, self.target, *self._params, dt / n)
        if abs(x - self.target) < self.REST and abs(v) < self.REST * 20:
            self._timer.stop()
            x, v = self.target, 0.0
        self.value, self.velocity = x, v
        self._on_value(x)


class _MotionEffect(QGraphicsEffect):
    """Paints a pressed button without touching geometry or layout.

    ``sink`` (px): the face sinks into its lip; the resting silhouette clips it, so the lip
    shrinks and the corners stay round. ``scale``: a lipless button squashes about its centre.
    """

    def __init__(self, parent: "QWidget") -> None:
        super().__init__(parent)
        self.scale = 1.0
        self.sink = 0.0

    def boundingRectFor(self, rect: "QRectF") -> "QRectF":  # noqa: N802 - room for the release overshoot
        return rect.adjusted(-1, -1, 1, 1)

    def draw(self, painter: "QPainter") -> None:
        try:
            pix, offset = self.sourcePixmap(Qt.CoordinateSystem.LogicalCoordinates,
                                            QGraphicsEffect.PixmapPadMode.NoPad)
            if self.sink:
                # pressed faces are opaque (pressed_fill), so the pixmap's alpha is the silhouette
                out = QPixmap(pix.size())
                out.setDevicePixelRatio(pix.devicePixelRatio())
                out.fill(Qt.GlobalColor.transparent)
                q = QPainter(out)
                q.drawPixmap(QPointF(0.0, self.sink), pix)
                q.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
                q.drawPixmap(QPointF(0.0, 0.0), pix)
                q.end()
                painter.drawPixmap(offset, out)
                return
            c = self.sourceBoundingRect(Qt.CoordinateSystem.LogicalCoordinates).center()
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.translate(c)
            painter.scale(self.scale, self.scale)
            painter.translate(-c)
            painter.drawPixmap(offset, pix)
            painter.restore()
        except Exception:  # noqa: BLE001 - never abort the paint
            log.exception("ui: button motion draw failed")


class ButtonMotion(QObject):
    """One press model per button, picked at press time (variant and checked state change at runtime).

    * lipped (default, primary, neutral, chip, hotkey, checked nav/segment, focused-card copy):
      the face sinks into the lip on a spring (lip 3/4 px -> 1 px) and springs back on release.
    * lipless ghost: 97 % squash on the same springs.
    * nav/segment unchecked, swatch, section-header, resting copy: no motion, QSS colour only.

    Keyboard presses never animate; the QSS pressed colour is the feedback. The graphics effect
    is enabled only while the button is off rest and repaints only when a whole device pixel
    changes, so idle buttons (and the settings panel shadow behind them) pay nothing.
    """

    PRESS_SCALE = 0.97

    def __init__(self, button: "QPushButton") -> None:
        super().__init__(button)
        self._btn = button
        self._mode: str | None = None
        self._travel = 2.0
        self._fx = _MotionEffect(button)
        self._fx.setEnabled(False)
        button.setGraphicsEffect(self._fx)
        self._spring = Spring(self, 0.0, self._on_value)
        button.pressed.connect(self._pressed)
        button.released.connect(self._released)
        button.installEventFilter(self)

    def _press_mode(self) -> str | None:
        b = self._btn
        role, variant = b.property("role"), b.property("variant")
        if role in ("nav", "segment"):
            return "lip" if b.isChecked() else None
        if role == "copy":
            card = b.parentWidget()
            while card is not None and card.objectName() != "HistoryCard":
                card = card.parentWidget()
            return "lip" if card is not None and card.property("tone") == "focused" else None
        if role in ("swatch", "section-header"):
            return None
        if variant == "ghost":
            return None if reduced_motion() else "squash"
        return "lip"

    def _pressed(self) -> None:
        if QApplication.mouseButtons() == Qt.MouseButton.NoButton:
            return      # Space/Enter: no spring (emil: never animate keyboard actions)
        self._mode = self._press_mode()
        self._travel = 3.0 if self._btn.property("variant") == "primary" else 2.0
        if self._mode:
            self._spring.to(1.0, SPRING_PRESS)

    def _released(self) -> None:
        if self._spring.target:
            self._spring.to(0.0, SPRING_RELEASE)

    @guarded
    def _on_value(self, p: float) -> None:
        fx, sink, scale = self._fx, 0.0, 1.0
        if self._mode == "lip":
            dpr = self._btn.devicePixelRatioF()
            sink = round(max(0.0, p) * self._travel * dpr) / dpr     # whole device pixels: crisp label
        elif self._mode == "squash":
            scale = 1.0 - (1.0 - self.PRESS_SCALE) * p
        if (sink, scale) == (fx.sink, fx.scale):
            return
        fx.sink, fx.scale = sink, scale
        fx.setEnabled(bool(sink) or abs(scale - 1.0) > 1e-4)
        fx.update()

    @guarded
    def eventFilter(self, obj: Any, event: Any) -> bool:  # noqa: N802
        t = event.type()
        if t == QEvent.Type.Hide or (t == QEvent.Type.EnabledChange and not self._btn.isEnabled()):
            self._spring.snap(0.0)      # disabled buttons do not move; hidden ones reshow at rest
        return False


class _MotionInstaller(QObject):
    @guarded
    def eventFilter(self, obj: Any, event: Any) -> bool:  # noqa: N802
        # Polish arrives once per widget, before its first show.
        if event.type() == QEvent.Type.Polish and isinstance(obj, QPushButton) and obj.graphicsEffect() is None:
            ButtonMotion(obj)
            # Focus ring for keyboard focus only (QSS has no :focus-visible). The hotkey field
            # records on click, so it keeps click focus.
            if obj.focusPolicy() == Qt.FocusPolicy.StrongFocus and obj.property("role") != "hotkey":
                obj.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        return False


_installer: "_MotionInstaller | None" = None


def install_button_motion(app: "QApplication | None" = None) -> None:
    """Give every QPushButton created from now on :class:`ButtonMotion` (idempotent).

    Installed under reduced motion too: the springs then snap, so the lip still collapses.
    """
    global _installer
    if _installer is not None or not QT_AVAILABLE:
        return
    app = app or QApplication.instance()
    if app is None:
        return
    _installer = _MotionInstaller(app)
    app.installEventFilter(_installer)


# =========================================================================== IconButton
class IconButton(QAbstractButton):
    """Round icon button rendering inline SVG via QSvgRenderer.

    Variants
    --------
    * ``ghost`` (default): transparent; hover fills a soft circle, icon brightens.
    * ``primary``: accent gradient fill with ``on_accent`` icon (play / pause).
    * checkable buttons show the accent tint while checked.

    Transitions: hover cross-fades icon colour and background over 160 ms; press
    scales to 94 % on a stiff spring and release springs back with a light overshoot
    (:data:`SPRING_PRESS` / :data:`SPRING_RELEASE`); a QGraphicsDropShadowEffect glow (accent-coloured)
    grows with hover. The effect is disabled while not hovered so idle buttons do
    not pay the offscreen render cost.
    """

    def __init__(self, icon: str, tooltip: str = "", parent: "QWidget | None" = None, *,
                 size: int = 32, icon_size: int = 18, variant: str = "ghost") -> None:
        require_qt()
        super().__init__(parent)
        self._icon = icon
        self._size = int(size)
        self._icon_size = int(icon_size)
        self._variant = variant
        self._hover = 0.0
        self._press = 0.0
        self.setFixedSize(self._size, self._size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)   # never steal focus from the user's app
        if tooltip:
            self.setToolTip(tooltip)
            self.setAccessibleName(tooltip)

        self._hover_anim = QVariantAnimation(self)
        self._hover_anim.setDuration(MOTION["fast"])
        self._hover_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._hover_anim.valueChanged.connect(self._on_hover_value)
        self._press_spring = Spring(self, 0.0, self._on_press_value)
        self.pressed.connect(lambda: self._press_spring.to(1.0, SPRING_PRESS))
        self.released.connect(lambda: self._press_spring.to(0.0, SPRING_RELEASE))

        self._shadow = QGraphicsDropShadowEffect(self)
        self._shadow.setOffset(0, 2)
        self._shadow.setBlurRadius(0)
        self._shadow.setEnabled(False)
        self.setGraphicsEffect(self._shadow)
        subscribe_weak(self._on_theme)

    # ------------------------------------------------------------------ API
    def set_icon(self, name: str, tooltip: str | None = None) -> None:
        if name in icons.ICON_NAMES:
            self._icon = name
        if tooltip is not None:
            self.setToolTip(tooltip)
            self.setAccessibleName(tooltip)
        self.update()

    @property
    def icon_name(self) -> str:
        return self._icon

    def sizeHint(self) -> "QSize":  # noqa: N802
        return QSize(self._size, self._size)

    # ------------------------------------------------------------------ animation plumbing
    def _hover_to(self, end: float) -> None:
        self._hover_anim.stop()
        if reduced_motion():
            self._on_hover_value(end)
            return
        self._hover_anim.setStartValue(float(self._hover))
        self._hover_anim.setEndValue(float(end))
        self._hover_anim.start()

    @guarded
    def _on_hover_value(self, v: Any) -> None:
        self._hover = float(v)
        th = current_theme()
        strength = 130 if self._variant == "primary" else 70
        self._shadow.setEnabled(self._hover > 0.01 and self.isEnabled())
        self._shadow.setBlurRadius(4 + 14 * self._hover)
        self._shadow.setColor(qcolor(th.rgba("accent"), int(strength * self._hover)))
        self.update()

    @guarded
    def _on_press_value(self, v: Any) -> None:
        self._press = float(v)
        self.update()

    def _on_theme(self, _theme: Theme) -> None:
        self.update()

    # ------------------------------------------------------------------ Qt events
    @guarded
    def enterEvent(self, event: Any) -> None:  # noqa: N802
        if self.isEnabled():
            self._hover_to(1.0)
        super().enterEvent(event)

    @guarded
    def leaveEvent(self, event: Any) -> None:  # noqa: N802
        self._hover_to(0.0)
        super().leaveEvent(event)

    @guarded
    def changeEvent(self, event: Any) -> None:  # noqa: N802
        if event.type() == QEvent.Type.EnabledChange and not self.isEnabled():
            self._hover_anim.stop()
            self._hover = 0.0
            self._shadow.setEnabled(False)
        super().changeEvent(event)
        self.update()

    @guarded
    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        th = current_theme()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        enabled = self.isEnabled()
        checked = self.isCheckable() and self.isChecked()
        scale = 1.0 - 0.06 * self._press
        side = self._size * scale
        rect = QRectF((self._size - side) / 2.0, (self._size - side) / 2.0, side, side).adjusted(1, 1, -1, -1)
        radius = rect.height() / 2.0

        if self._variant == "primary":
            if enabled:
                g = QLinearGradient(rect.topLeft(), rect.bottomRight())
                a1 = mix(th.rgba("accent"), th.rgba("accent_hover"), self._hover)
                a2 = mix(th.rgba("accent_2"), th.rgba("accent_hover"), self._hover * 0.5)
                g.setColorAt(0.0, qcolor(a1))
                g.setColorAt(1.0, qcolor(a2))
                p.setBrush(QBrush(g))
            else:
                p.setBrush(qcolor(th.rgba("input_bg")))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(rect)
            base = th.rgba("on_accent") if enabled else th.rgba("text_disabled")
            hover_col = base
        else:
            bg_alpha = 0.0
            if enabled:
                bg = th.rgba("hover_bg")
                bg_alpha = bg[3] * self._hover + th.rgba("pressed_bg")[3] * max(0.0, self._press)
                if checked:
                    bg = th.rgba("accent_soft")
                    bg_alpha = bg[3] + 30 * self._hover
                if bg_alpha > 0.5:
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(qcolor(bg, int(bg_alpha)))
                    p.drawRoundedRect(rect, radius, radius)
            if not enabled:
                base = hover_col = th.rgba("text_disabled")
            elif checked:
                base = hover_col = th.rgba("accent_text")
            else:
                base, hover_col = th.rgba("text_secondary"), th.rgba("text")

        dpr = self.devicePixelRatioF()
        isz = self._icon_size * scale
        ir = QRectF((self._size - isz) / 2.0, (self._size - isz) / 2.0, isz, isz)
        if self._icon == "play" and self._variant == "primary":
            ir.translate(1.0, 0.0)      # optical centring: a triangle looks left-heavy
        p.drawPixmap(ir, svg_pixmap(self._icon, to_hex(base), self._icon_size, dpr), QRectF())
        if hover_col != base and self._hover > 0.01:
            p.setOpacity(self._hover)
            p.drawPixmap(ir, svg_pixmap(self._icon, to_hex(hover_col), self._icon_size, dpr), QRectF())
            p.setOpacity(1.0)
        p.end()


# =========================================================================== TranscriptionLabel
class TranscriptionLabel(QWidget):
    """Live transcript renderer with committed vs provisional styling.

    Multi-line mode (docked history)
    --------------------------------
    Text is laid out in three QTextDocuments stacked vertically:

    * ``old``     - every committed final except the newest, primary text colour;
    * ``fresh``   - the newest final: slides up 8 px + fades in (240 ms, OutCubic),
                    then "settles": accent colour + soft highlight + medium weight +
                    a check mark ease back to plain text over 900 ms (InOutSine);
    * ``partial`` - the provisional hypothesis: muted, italic, dotted underline and
                    a slow shimmer band (33 ms timer, only while a partial exists).

    Each final is its own paragraph (one utterance = one paragraph), which keeps
    reflow local and makes the history easy to scan.

    Single-line mode (focus pill)
    -----------------------------
    Only the latest sentence is drawn, elided on the *left* so the newest words
    stay visible. New finals cross-slide (old text up and out, new text up and
    in); partials update in place.

    The widget reports its natural height through ``minimumHeight`` so a
    ``QScrollArea(widgetResizable=True)`` grows with the text.
    """

    contentHeightChanged = pyqtSignal(int)

    PARA_GAP = 12      # px between paragraphs / sections (8 pt grid: 12 = 1.5 units)

    def __init__(self, parent: "QWidget | None" = None, *, single_line: bool = False,
                 max_finals: int = 400, font_px: int | None = None) -> None:
        require_qt()
        super().__init__(parent)
        self._single = single_line
        self._max_finals = max(10, int(max_finals))
        self._font_px = int(font_px or (14 if single_line else 16))
        self._finals: list[str] = []
        self._final_uids: list[int] = []
        self._final_times: list[float] = []
        self._correction_pending: dict[int, tuple[Any, str]] = {}
        self._correction_before: dict[tuple[int, float], tuple[str, str]] = {}
        self._partial = ""
        self._partial_uid = -1
        self._placeholder = ""
        self._enter = 1.0          # slide/fade progress of the newest final
        self._settle = 1.0         # settle (accent -> text) progress of the newest final
        self._prev_line = ""       # single-line: text sliding out
        self._prev_line_partial = False
        self._t0 = time.monotonic()

        self._docs: dict[str, QTextDocument] = {}
        for name in ("old", "fresh", "partial"):
            d = QTextDocument(self)
            d.setDocumentMargin(0)
            d.setUndoRedoEnabled(False)
            self._docs[name] = d
        self._old_count = 0
        self._apply_fonts()

        self._enter_anim = QVariantAnimation(self)
        self._enter_anim.setDuration(MOTION["base"])
        self._enter_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._enter_anim.setStartValue(0.0)
        self._enter_anim.setEndValue(1.0)
        self._enter_anim.valueChanged.connect(self._on_enter)
        self._enter_anim.finished.connect(self._start_settle)
        self._settle_anim = QVariantAnimation(self)
        self._settle_anim.setDuration(MOTION["settle"])
        self._settle_anim.setEasingCurve(QEasingCurve.Type.Linear)   # eased in code
        self._settle_anim.setStartValue(0.0)
        self._settle_anim.setEndValue(1.0)
        self._settle_anim.valueChanged.connect(self._on_settle)

        self._shimmer = QTimer(self)
        self._shimmer.setInterval(33)       # ~30 fps is plenty for a slow light sweep
        self._shimmer.timeout.connect(self.update)

        if single_line:
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            self.setFixedHeight(int(QFontMetricsF(self._font).height() + 8))
        else:
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        subscribe_weak(self._on_theme)

    # ------------------------------------------------------------------ public API
    @property
    def last_final(self) -> str:
        return self._finals[-1] if self._finals else ""

    @property
    def finals(self) -> list[str]:
        return list(self._finals)

    @guarded
    def set_placeholder(self, text: str) -> None:
        self._placeholder = text or ""
        if not self._finals and not self._partial:
            self.update()

    @guarded
    def set_partial(self, uid: int, text: str) -> None:
        """Replace the provisional hypothesis (cheap: no animation, in place)."""
        text = (text or "").strip()
        if self._single and text and not self._partial and self._finals:
            self._prev_line, self._prev_line_partial = "", False
        self._partial, self._partial_uid = text, int(uid)
        if not self._single:
            self._fill(self._docs["partial"], [text], "partial")
            self._relayout()
        self._sync_shimmer()
        self.update()

    @guarded
    def commit_final(self, uid: int, text: str, ts: float | None = None) -> None:
        """Commit a final: previous fresh -> old, new text becomes fresh and animates in."""
        pending = self._correction_pending.pop(int(uid), None)
        if pending is not None:
            match, prefix = pending
            residual = getattr(match, "current_residual_text", "") or ""
            text = prefix + residual if residual.strip() else ""
        text = (text or "").strip()
        had_partial = bool(self._partial)
        if self._partial_uid == int(uid) or not text:
            self._partial, self._partial_uid = "", -1
        if not text:
            if not self._single:
                self._fill(self._docs["partial"], [""], "partial")
                self._relayout()
            self._sync_shimmer()
            self.update()
            return

        if self._single:
            # Slide the outgoing line only when a *different* sentence replaces it;
            # partial -> final of the same utterance settles in place instead.
            self._prev_line = "" if had_partial else self.last_final
            self._prev_line_partial = False
        self._finals.append(text)
        self._final_uids.append(int(uid))
        self._final_times.append(float(ts or 0.0))
        if not self._single:
            if len(self._finals) > 1:
                self._append_old(self._finals[-2])
            if len(self._finals) > self._max_finals + 50:     # amortised trim
                self._finals = self._finals[-self._max_finals:]
                self._rebuild_old()
            self._fill(self._docs["partial"], [self._partial], "partial")
        self._settle_anim.stop()
        self._settle = 0.0
        self._enter = 0.0
        self._render_fresh()
        self._relayout()
        self._enter_anim.stop()
        if self._single and had_partial:
            self._enter = 1.0             # same sentence: no slide, settle right away
            self._start_settle()
        else:
            self._enter_anim.start()
        self._sync_shimmer()
        self.update()

    @guarded
    def apply_correction(self, match: Any) -> bool:
        target = self._find_final(match.previous_utterance_id, match.previous_created_at)
        if target is None:
            return False
        original = self._finals[target]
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
        self._finals[target] = original[:offset + start] + str(match.corrected_text) + original[offset + end:]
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
        self._refresh_correction_view()
        return True

    @guarded
    def undo_correction(self, match: Any) -> None:
        self._correction_pending.pop(int(match.current_utterance_id), None)
        key = int(match.previous_utterance_id), float(match.previous_created_at)
        target = self._find_final(*key)
        before = self._correction_before.pop(key, None)
        prefix = before[1] if before is not None else ""
        if target is not None:
            self._finals[target] = before[0] if before is not None else str(match.previous_text)
        current = self._find_final(match.current_utterance_id, match.current_created_at)
        current_text = str(match.current_text or "")
        text = current_text if not prefix or current_text.startswith(prefix) else prefix + current_text
        if current is None and text.strip():
            self._finals.append(text.strip())
            self._final_uids.append(int(match.current_utterance_id))
            self._final_times.append(float(match.current_created_at))
        elif current is not None:
            self._finals[current] = text
        self._refresh_correction_view()

    def _find_final(self, uid: int, ts: float) -> int | None:
        key = int(uid), float(ts)
        return next((i for i, item in enumerate(zip(self._final_uids, self._final_times))
                     if item == key), None)

    def _drop_final(self, index: int) -> None:
        del self._finals[index]
        del self._final_uids[index]
        del self._final_times[index]

    def _refresh_correction_view(self) -> None:
        if not self._single:
            self._rebuild_old()
            self._render_fresh()
            self._relayout()
        self._prev_line = ""
        self.update()

    @guarded
    def clear_all(self) -> None:
        self._finals.clear()
        self._final_uids.clear()
        self._final_times.clear()
        self._correction_pending.clear()
        self._correction_before.clear()
        self._partial, self._partial_uid = "", -1
        self._prev_line = ""
        self._enter_anim.stop()
        self._settle_anim.stop()
        self._enter = self._settle = 1.0
        for d in self._docs.values():
            d.clear()
        self._old_count = 0
        self._relayout()
        self._sync_shimmer()
        self.update()

    # ------------------------------------------------------------------ formatting
    def _apply_fonts(self) -> None:
        self._font = ui_font(self._font_px)
        for d in self._docs.values():
            d.setDefaultFont(self._font)

    def _char_format(self, kind: str) -> "QTextCharFormat":
        th = current_theme()
        fmt = QTextCharFormat()
        fmt.setFont(self._font)
        if kind == "partial":
            fmt.setForeground(qcolor(th.rgba("text_muted")))
            fmt.setFontItalic(True)
            fmt.setUnderlineStyle(QTextCharFormat.UnderlineStyle.DotLine)
            fmt.setUnderlineColor(qcolor(th.rgba("text_muted"), 110))
        elif kind == "fresh":
            s = ease_in_out_sine(self._settle)
            fmt.setForeground(qcolor(mix(th.rgba("accent_text"), th.rgba("text"), s)))
            fmt.setFontWeight(enum_int(QFont.Weight.Medium if s < 0.5 else QFont.Weight.Normal))
            hl = th.rgba("accent")
            alpha = int(46 * (1.0 - s))
            if alpha > 0:
                fmt.setBackground(qcolor(hl, alpha))
        else:
            fmt.setForeground(qcolor(th.rgba("text")))
        return fmt

    @staticmethod
    def _block_format() -> "QTextBlockFormat":
        bf = QTextBlockFormat()
        bf.setLineHeight(140.0, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
        bf.setBottomMargin(TranscriptionLabel.PARA_GAP)
        return bf

    def _fill(self, doc: "QTextDocument", paragraphs: list[str], kind: str) -> None:
        doc.clear()
        paragraphs = [p for p in paragraphs if p]
        if not paragraphs:
            return
        cur = QTextCursor(doc)
        bf, fmt = self._block_format(), self._char_format(kind)
        cur.setBlockFormat(bf)
        for i, text in enumerate(paragraphs):
            if i:
                cur.insertBlock(bf, fmt)
            cur.insertText(text, fmt)

    def _append_old(self, text: str) -> None:
        doc = self._docs["old"]
        cur = QTextCursor(doc)
        cur.movePosition(QTextCursor.MoveOperation.End)
        fmt = self._char_format("old")
        if self._old_count == 0:
            cur.setBlockFormat(self._block_format())
        else:
            cur.insertBlock(self._block_format(), fmt)
        cur.insertText(text, fmt)
        self._old_count += 1

    def _rebuild_old(self) -> None:
        older = self._finals[:-1]
        self._fill(self._docs["old"], older, "old")
        self._old_count = len(older)

    def _render_fresh(self) -> None:
        if not self._single:
            self._fill(self._docs["fresh"], [self.last_final], "fresh")

    def _rebuild_all(self) -> None:
        self._apply_fonts()
        if not self._single:
            self._rebuild_old()
            self._render_fresh()
            self._fill(self._docs["partial"], [self._partial], "partial")
        self._relayout()

    # ------------------------------------------------------------------ layout
    def _sections(self) -> list[tuple[str, float]]:
        """(doc name, height) of the non-empty sections, top to bottom."""
        out = []
        for name in ("old", "fresh", "partial"):
            d = self._docs[name]
            if not d.isEmpty():
                out.append((name, d.size().height()))
        return out

    def _relayout(self) -> None:
        if self._single:
            return
        w = max(40, self.width())
        for d in self._docs.values():
            d.setTextWidth(w)
        secs = self._sections()
        if secs:
            total = sum(h for _, h in secs)     # paragraph bottom margins already add the gaps
        else:
            total = QFontMetricsF(self._font).height() * 1.4
        h = int(math.ceil(total)) + 4
        if h != self.minimumHeight():
            self.setMinimumHeight(h)
            self.updateGeometry()
            self.contentHeightChanged.emit(h)

    # ------------------------------------------------------------------ animation callbacks
    @guarded
    def _on_enter(self, v: Any) -> None:
        self._enter = float(v)
        self.update()

    @guarded
    def _start_settle(self) -> None:
        self._settle_anim.stop()
        self._settle_anim.start()

    @guarded
    def _on_settle(self, v: Any) -> None:
        self._settle = float(v)
        self._render_fresh()          # colour/weight/highlight change; geometry stays put
        self.update()

    def _sync_shimmer(self) -> None:
        if self._partial and self.isVisible():
            if not self._shimmer.isActive():
                self._shimmer.start()
        else:
            self._shimmer.stop()

    def _on_theme(self, _theme: Theme) -> None:
        self._rebuild_all()
        self.update()

    # ------------------------------------------------------------------ Qt events
    @guarded
    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._relayout()

    @guarded
    def showEvent(self, event: Any) -> None:  # noqa: N802
        super().showEvent(event)
        self._sync_shimmer()

    @guarded
    def hideEvent(self, event: Any) -> None:  # noqa: N802
        super().hideEvent(event)
        self._shimmer.stop()

    @guarded
    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        if self._single:
            self._paint_single(p)
        else:
            self._paint_multi(p)
        p.end()

    def _paint_placeholder(self, p: "QPainter", rect: "QRectF", align: int) -> None:
        th = current_theme()
        p.setFont(ui_font(self._font_px, italic=False))
        p.setPen(qcolor(th.rgba("text_muted")))
        p.drawText(rect, align, self._placeholder)

    def _paint_multi(self, p: "QPainter") -> None:
        secs = self._sections()
        if not secs:
            if self._placeholder:
                self._paint_placeholder(p, QRectF(self.rect()),
                                        enum_int(Qt.AlignmentFlag.AlignLeft, Qt.AlignmentFlag.AlignTop,
                                                 Qt.TextFlag.TextWordWrap))
            return
        y = 0.0
        enter = ease_out_cubic(self._enter)
        for name, h in secs:
            doc = self._docs[name]
            p.save()
            if name == "fresh":
                p.translate(0, y + (1.0 - enter) * 8.0)      # slide up 8 px
                p.setOpacity(enter)
                doc.drawContents(p)
                self._paint_check(p, doc)
            elif name == "partial":
                p.translate(0, y)
                self._paint_partial(p, doc)
            else:
                p.translate(0, y)
                doc.drawContents(p)
            p.restore()
            y += h

    def _paint_check(self, p: "QPainter", doc: "QTextDocument") -> None:
        """Subtle check mark after the newest final while it settles."""
        if self._enter < 1.0 or self._settle >= 1.0:
            return
        s = self._settle
        alpha = min(1.0, s / 0.15) * (1.0 - max(0.0, (s - 0.6) / 0.4))
        if alpha <= 0.01:
            return
        block = doc.lastBlock()
        layout = block.layout()
        if layout is None or layout.lineCount() == 0:
            return
        line = layout.lineAt(layout.lineCount() - 1)
        pos = layout.position()
        size = 14
        x = min(pos.x() + line.x() + line.naturalTextWidth() + 6, self.width() - size - 2)
        y = pos.y() + line.y() + (line.height() - size) / 2.0
        p.setOpacity(p.opacity() * alpha)
        p.drawPixmap(QRectF(x, y, size, size),
                     svg_pixmap("check", to_hex(current_theme().rgba("success")), size,
                                self.devicePixelRatioF()), QRectF())

    def _paint_partial(self, p: "QPainter", doc: "QTextDocument") -> None:
        """Draw the partial, then sweep a soft light band over its glyphs only.

        The text is rendered into an offscreen ARGB image; the band is composited
        with ``SourceAtop`` so it lights the glyph pixels without painting the
        background - a "this is still being heard" shimmer.
        """
        size = doc.size()
        dpr = self.devicePixelRatioF()
        w, h = int(math.ceil(size.width() * dpr)), int(math.ceil(size.height() * dpr))
        if w <= 0 or h <= 0:
            return
        img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(dpr)
        img.fill(Qt.GlobalColor.transparent)
        ip = QPainter(img)
        ip.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        doc.drawContents(ip)
        t = time.monotonic() - self._t0
        band = max(80.0, size.width() * 0.25)
        x = ((t % 2.2) / 2.2) * (size.width() + 2 * band) - band
        g = QLinearGradient(QPointF(x, 0), QPointF(x + band, 0))
        hl = current_theme().rgba("text")
        g.setColorAt(0.0, qcolor(hl, 0))
        g.setColorAt(0.5, qcolor(hl, 120))
        g.setColorAt(1.0, qcolor(hl, 0))
        ip.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
        ip.fillRect(QRectF(0, 0, size.width(), size.height()), QBrush(g))
        ip.end()
        p.drawImage(QPointF(0, 0), img)

    def _paint_single(self, p: "QPainter") -> None:
        th = current_theme()
        rect = QRectF(self.rect())
        align = enum_int(Qt.AlignmentFlag.AlignVCenter, Qt.AlignmentFlag.AlignLeft)
        if self._partial:
            text, kind = self._partial, "partial"
        elif self._finals:
            text, kind = self._finals[-1], "fresh"
        else:
            if self._placeholder:
                self._paint_placeholder(p, rect, align)
            return

        enter = ease_out_cubic(self._enter)
        dy = (1.0 - enter) * rect.height() * 0.6

        def draw(txt: str, k: str, offset: float, opacity: float) -> None:
            if not txt or opacity <= 0.01:
                return
            if k == "partial":
                font, color = ui_font(self._font_px, italic=True), th.rgba("text_muted")
            else:
                # Finals are plain text colour (white on dark); only the provisional partial is grey italic.
                font = ui_font(self._font_px, QFont.Weight.Normal)
                color = th.rgba("text")
            fm = QFontMetricsF(font)
            elided = fm.elidedText(txt, Qt.TextElideMode.ElideLeft, rect.width())
            p.setFont(font)
            p.setOpacity(opacity)
            p.setPen(qcolor(color))
            p.drawText(rect.translated(0, offset), align, elided)
            p.setOpacity(1.0)

        if self._prev_line and enter < 1.0:
            draw(self._prev_line, "old", -enter * rect.height() * 0.6, 1.0 - enter)
        draw(text, kind, dy, enter if kind == "fresh" else 1.0)

    # ------------------------------------------------------------------ size hints
    def sizeHint(self) -> "QSize":  # noqa: N802
        if self._single:
            return QSize(240, int(QFontMetricsF(self._font).height() + 8))
        return QSize(320, max(self.minimumHeight(), 40))


# =========================================================================== ElidedLabel
class ElidedLabel(QWidget):
    """One-line label that elides with "…" instead of being cut mid-glyph or forcing the window wider."""

    def __init__(self, text: str = "", parent: "QWidget | None" = None, *, px: int = 12,
                 color_role: str = "text_secondary") -> None:
        require_qt()
        super().__init__(parent)
        self._text = text
        self._shorter: tuple[str, ...] = ()
        self._px = px
        self._role = color_role
        self._align = Qt.AlignmentFlag.AlignLeft
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(int(QFontMetricsF(ui_font(px)).height()) + 2)
        subscribe_weak(self._on_theme)

    def setText(self, text: str, *shorter: str) -> None:  # noqa: N802 - QLabel-like API
        """``shorter``: fallbacks, longest first, shown instead of eliding."""
        if (text, shorter) != (self._text, self._shorter):
            self._text, self._shorter = text, shorter
            self.updateGeometry()                  # sizeHint follows the text, or the layout keeps the old width
            self.update()

    SLACK = 2   #: spare px a word needs to count as fitting
    _room: float | None = None

    def set_room(self, width: float) -> None:
        """Widest this label can get, so ``sizeHint`` follows the word that will be shown."""
        if width != self._room:
            self._room = width
            self.updateGeometry()

    def _fitting(self, width: float) -> str:
        fm = QFontMetricsF(ui_font(self._px))
        options = (self._text, *self._shorter)
        return next((t for t in options if fm.horizontalAdvance(t) + self.SLACK <= width), options[-1])

    def shown_text(self) -> str:
        fm = QFontMetricsF(ui_font(self._px))
        return fm.elidedText(self._fitting(self.width()), Qt.TextElideMode.ElideRight, self.width())

    def text(self) -> str:
        return self._text

    def setAlignment(self, align: "Qt.AlignmentFlag") -> None:  # noqa: N802 - QLabel-like API
        self._align = align
        self.update()

    def minimumSizeHint(self) -> "QSize":  # noqa: N802
        return QSize(0, self.height())

    def sizeHint(self) -> "QSize":  # noqa: N802
        text = self._text if self._room is None else self._fitting(self._room)
        width = QFontMetricsF(ui_font(self._px)).horizontalAdvance(text)
        return QSize(math.ceil(width) + self.SLACK, self.height())

    def _on_theme(self, _t: Theme) -> None:
        self.update()

    @guarded
    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        p = QPainter(self)
        font = ui_font(self._px)
        p.setFont(font)
        p.setPen(qcolor(current_theme().rgba(self._role)))
        p.drawText(QRectF(self.rect()), enum_int(Qt.AlignmentFlag.AlignVCenter, self._align), self.shown_text())
        p.end()


class WrapScrollText(QScrollArea):
    """Error message: full height when there is room, scrolls when there is not."""

    def __init__(self, parent: "QWidget", min_lines: int = 2) -> None:
        super().__init__(parent)
        self._min_lines = min_lines          # 0: as low as a plain wrapped label
        self.label = QLabel("")
        self.label.setWordWrap(True)
        self.label.setMinimumWidth(1)       # a long path or URL is clipped, never widens the window
        self.label.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.setWidget(self.label)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.setObjectName("WrapScrollText")          # QSS draws the keyboard focus ring
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.verticalScrollBar().rangeChanged.connect(self._on_range)

    def _on_range(self, _lo: int, hi: int) -> None:
        # a Tab stop only while there is something to scroll, or a plain help line would take the focus
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus if hi > 0 else Qt.FocusPolicy.NoFocus)
        if hi <= 0:
            self.clearFocus()

    def set_message(self, message: str) -> None:
        # zero-width break after each "\", so a long Windows path wraps; screen readers get the original
        self.label.setText(message.replace("\\", "\\\u200b"))
        self.label.setAccessibleName(message)
        self.updateGeometry()

    def sizeHint(self) -> "QSize":  # noqa: N802
        return QSize(0, self.label.heightForWidth(self.viewport().width()) + 2 * self.frameWidth())

    def minimumSizeHint(self) -> "QSize":  # noqa: N802
        lines = self._min_lines * self.label.fontMetrics().lineSpacing()
        return QSize(0, (lines or self.label.minimumSizeHint().height()) + 2 * self.frameWidth())

    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.updateGeometry()               # the wrapped height depends on the width


# =========================================================================== ProgressStrip
class ProgressStrip(QWidget):
    """4 px progress bar: determinate (``set_value(0..1)``) or indeterminate (``set_value(None)``).

    The indeterminate sweep runs a 33 ms timer only while visible *and* indeterminate.
    """

    def __init__(self, parent: "QWidget | None" = None) -> None:
        require_qt()
        super().__init__(parent)
        self._value: float | None = None
        self._t0 = time.monotonic()
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self.update)
        self.setFixedHeight(4)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        subscribe_weak(self._on_theme)

    def set_value(self, value: float | None) -> None:
        self._value = None if value is None else max(0.0, min(1.0, float(value)))
        self._sync()
        self.update()

    @property
    def indeterminate(self) -> bool:
        return self._value is None

    def _sync(self) -> None:
        if self._value is None and self.isVisible():
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()

    def _on_theme(self, _t: Theme) -> None:
        self.update()

    @guarded
    def showEvent(self, event: Any) -> None:  # noqa: N802
        super().showEvent(event)
        self._sync()

    @guarded
    def hideEvent(self, event: Any) -> None:  # noqa: N802
        super().hideEvent(event)
        self._timer.stop()

    @guarded
    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        th = current_theme()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(qcolor(th.rgba("input_border")))
        p.drawRoundedRect(r, 2, 2)
        if self._value is None:
            w = r.width() * 0.3
            x = ((time.monotonic() - self._t0) % 1.4) / 1.4 * (r.width() + w) - w
            bar = QRectF(max(0.0, x), 0, min(w, x + w, r.width() - x) if x < 0 else min(w, r.width() - x), r.height())
        else:
            bar = QRectF(0, 0, r.width() * self._value, r.height())
        if bar.width() > 0:
            p.setBrush(qcolor(th.rgba("live")))              # v3.1: in-progress is yellow
            p.drawRoundedRect(bar, 2, 2)
        p.end()


# =========================================================================== Toast
_TOAST_ROLE = {"info": "accent", "success": "success", "warn": "warning",
               "warning": "warning", "error": "danger"}


class Toast(QWidget):
    """In-window notification banner: slides 8 px down + fades in, waits, fades out.

    Painted (not a QLabel + QGraphicsOpacityEffect) so the fade costs one cheap
    repaint per frame instead of an offscreen effect render. Click to dismiss.
    """

    def __init__(self, parent: "QWidget") -> None:
        require_qt()
        super().__init__(parent)
        self._msg = ""
        self._role = "accent"
        self._p = 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_value)
        self._anim.finished.connect(self._on_finished)
        self._hold = QTimer(self)
        self._hold.setSingleShot(True)
        self._hold.timeout.connect(self.dismiss)
        self.hide()

    @guarded
    def popup(self, msg: str, level: str = "info", ms: int = 2500, rect: "QRectF | None" = None) -> None:
        self._msg = str(msg)
        self._role = _TOAST_ROLE.get(str(level).lower(), "accent")
        if rect is not None:
            self.setGeometry(rect.toRect())
        self.raise_()
        self.show()
        self._anim.stop()
        self._anim.setDuration(MOTION["base"])
        self._anim.setStartValue(self._p)
        self._anim.setEndValue(1.0)
        self._anim.start()
        self._hold.start(max(800, int(ms)))
        self.update()

    @guarded
    def dismiss(self) -> None:
        self._hold.stop()
        self._anim.stop()
        self._anim.setDuration(int(MOTION["base"] * 0.8))
        self._anim.setStartValue(self._p)
        self._anim.setEndValue(0.0)
        self._anim.start()

    @guarded
    def _on_value(self, v: Any) -> None:
        self._p = float(v)
        self.update()

    @guarded
    def _on_finished(self) -> None:
        if self._p <= 0.001:
            self.hide()

    @guarded
    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        self.dismiss()
        event.accept()

    @guarded
    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        th = current_theme()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        e = self._p
        p.setOpacity(e)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1).translated(0, -(1.0 - e) * 8.0)
        r = min(12.0, rect.height() / 2.0)
        surface = th.rgba("surface_alt")
        role = th.rgba(self._role)
        p.setPen(Qt.PenStyle.NoPen)                               # v3.1: no outlines
        p.setBrush(qcolor(with_alpha(mix(surface, role, 0.10), 246)))
        p.drawRoundedRect(rect, r, r)
        # Leading status dot in the level colour.
        cy = rect.center().y()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(qcolor(role))
        p.drawEllipse(QPointF(rect.left() + 16, cy), 4, 4)
        p.setPen(qcolor(th.rgba("text")))
        font = ui_font(13, QFont.Weight.Medium)
        p.setFont(font)
        text_rect = rect.adjusted(30, 0, -12, 0)
        elided = QFontMetricsF(font).elidedText(self._msg, Qt.TextElideMode.ElideRight, text_rect.width())
        p.drawText(text_rect, enum_int(Qt.AlignmentFlag.AlignVCenter, Qt.AlignmentFlag.AlignLeft), elided)
        p.end()


# =========================================================================== self-test (no Qt)
def _self_test() -> int:
    assert rms_to_level(0.0) == 0.0
    assert rms_to_level(float("nan")) == 0.0
    assert rms_to_level(0.001) == 0.0                     # -60 dB floor
    assert abs(rms_to_level(10 ** (-10 / 20)) - 1.0) < 1e-9
    speech = [rms_to_level(x) for x in (0.02, 0.05, 0.1, 0.2)]
    assert all(0.4 < v < 1.0 for v in speech) and speech == sorted(speech), speech
    # Release: after speech stops, a full bar must be < 15 % after 400 ms at 60 fps.
    lv = 1.0
    for _ in range(25):
        lv = smooth_step(lv, 0.0, 0.016, WaveformVisualizer.ATTACK_S, WaveformVisualizer.RELEASE_S)
    assert lv < 0.15, lv
    # Attack: reaches > 90 % within 60 ms.
    lv = 0.0
    for _ in range(4):
        lv = smooth_step(lv, 1.0, 0.016, WaveformVisualizer.ATTACK_S, WaveformVisualizer.RELEASE_S)
    assert lv > 0.9, lv
    print(f"ui_components self-test passed (Qt available: {QT_AVAILABLE}); "
          f"speech levels {', '.join(f'{v:.2f}' for v in speech)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_self_test())
