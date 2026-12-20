"""
Ecoa's bat mascot: ``MascotView`` shows one image per state, crisp at any size.

* Art lives in ``ecoa/ui/assets/mascot/ecoa-bat-<state>.svg`` (``.png`` is accepted as a
  fallback). Resolved with :func:`theme.resource_path`, so it works from source and from
  the PyInstaller build. ``ECOA_MASCOT_DIR`` overrides the folder (handy for trying art
  that has not been copied into the package yet).
* When a state's file is missing, a simple placeholder bat is painted with QPainter
  (round body, two pointed ears with a cyan->purple gradient, two eyes). The placeholder
  also reacts to the state (closed eyes when sleeping, wide when listening...), so the
  mascot already feels alive before the real art arrives.
* :func:`mascot_state_for` maps the app state to a mascot state:
  loading -> processing, ready -> idle (sleeping after 60 s), listening -> listening,
  speaking -> speaking, processing -> processing, error -> error; after a final
  transcript the mascot shows ``success`` for 1.2 s and then goes back.
* Animation: a gentle bob (2.5 px, 3 s period) and a quick scale / opacity cross-fade
  between states. The 30 fps timer runs only while the widget is visible and enabled;
  hidden windows cost nothing.
"""
from __future__ import annotations

import logging
import math
import os
import random
import time
from pathlib import Path
from typing import Any

from .theme import ALT_ACCENT, DEFAULT_ACCENT, MOTION, current_theme, hex_to_rgba, resource_path
from .ui_components import QT_AVAILABLE, guarded, qcolor, require_qt, subscribe_weak

log = logging.getLogger(__name__)

MASCOT_STATES = ("idle", "listening", "speaking", "processing", "success", "error",
                 "sleeping", "waving", "peek", "hanging",
                 # v3 reactions: one-shots via MascotView.react (wink has no clean hook yet)
                 "blink", "celebrate", "laugh", "shy", "cool", "love", "surprised", "confused", "wink")

SLEEP_AFTER_S = 60.0
SUCCESS_FOR_MS = 1200
REACTION_MS = 900
BLINK_MS = 150
BLINK_EVERY_MS = (4000, 7000)
BOB_PX = 2.5
BOB_PERIOD_S = 3.0
FADE_MS = 200

if QT_AVAILABLE:
    from PyQt6.QtCore import QEasingCurve, QPointF, QRectF, QSize, Qt, QTimer, QVariantAnimation
    from PyQt6.QtGui import (
        QBrush,
        QColor,
        QImage,
        QLinearGradient,
        QPainter,
        QPainterPath,
        QPen,
        QPixmap,
        QRadialGradient,
    )
    from PyQt6.QtSvg import QSvgRenderer
    from PyQt6.QtWidgets import QSizePolicy, QWidget
else:  # pragma: no cover
    class QWidget:  # type: ignore[no-redef]
        pass


def mascot_dir() -> Path:
    override = os.environ.get("ECOA_MASCOT_DIR")
    return Path(override) if override else resource_path("ecoa", "ui", "assets", "mascot")


def mascot_file(state: str) -> Path | None:
    """First existing art file for ``state`` (svg preferred), else None."""
    base = mascot_dir()
    for ext in ("svg", "png"):
        p = base / f"ecoa-bat-{state}.{ext}"
        if p.is_file():
            return p
    return None


def mascot_state_for(app_state: str, *, asleep: bool = False, success: bool = False) -> str:
    """Pure mapping AppState key -> mascot state (see module docstring)."""
    key = str(app_state).lower()
    if success and key != "error":
        return "success"
    if key == "ready":
        return "sleeping" if asleep else "idle"
    return {"loading": "processing", "listening": "listening", "speaking": "speaking",
            "processing": "processing", "error": "error"}.get(key, "idle")


# --------------------------------------------------------------------------- placeholder art
def paint_placeholder(p: "QPainter", rect: "QRectF", state: str = "idle", t: float = 0.0) -> None:
    """Draw the stand-in bat into ``rect`` (square, any size). ``t`` = seconds, for blinks."""
    s = min(rect.width(), rect.height())
    cx, cy = rect.center().x(), rect.center().y() + s * 0.04
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    c1, c2 = qcolor(hex_to_rgba(DEFAULT_ACCENT)), qcolor(hex_to_rgba(ALT_ACCENT))
    dark = QColor(22, 26, 40)

    # ears: two tall pointed triangles with a gradient, behind the head
    grad = QLinearGradient(QPointF(cx - s * 0.4, cy - s * 0.45), QPointF(cx + s * 0.4, cy - s * 0.1))
    grad.setColorAt(0.0, c1)
    grad.setColorAt(1.0, c2)
    for side in (-1, 1):
        ear = QPainterPath()
        ear.moveTo(cx + side * s * 0.10, cy - s * 0.12)
        ear.quadTo(cx + side * s * 0.26, cy - s * 0.30, cx + side * s * 0.30, cy - s * 0.46)   # tip
        ear.quadTo(cx + side * s * 0.43, cy - s * 0.20, cx + side * s * 0.40, cy + s * 0.04)
        ear.closeSubpath()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(grad))
        p.drawPath(ear)

    # wings folded at the sides (listening: spread a little)
    spread = s * (0.05 if state in ("listening", "speaking", "waving") else 0.0)
    for side in (-1, 1):
        wing = QPainterPath()
        wing.moveTo(cx + side * s * 0.30, cy + s * 0.02)
        wing.quadTo(cx + side * (s * 0.50 + spread), cy + s * 0.10, cx + side * (s * 0.44 + spread), cy + s * 0.34)
        wing.quadTo(cx + side * s * 0.36, cy + s * 0.26, cx + side * s * 0.26, cy + s * 0.30)
        wing.closeSubpath()
        p.setBrush(QColor(c2.red(), c2.green(), c2.blue(), 150))
        p.drawPath(wing)

    # body: a round, slightly flattened head/torso
    body = QRadialGradient(QPointF(cx, cy - s * 0.10), s * 0.46)
    body.setColorAt(0.0, QColor(46, 52, 78))
    body.setColorAt(1.0, dark)
    p.setBrush(QBrush(body))
    p.setPen(QPen(QColor(255, 255, 255, 40), max(1.0, s * 0.012)))
    p.drawEllipse(QPointF(cx, cy + s * 0.02), s * 0.31, s * 0.29)

    # eyes
    eye_y = cy - s * 0.01
    asleep = state == "sleeping"
    blink = (t % 4.0) > 3.85 and not asleep
    for side in (-1, 1):
        ex = cx + side * s * 0.12
        if asleep or blink:
            p.setPen(QPen(QColor(235, 245, 255), max(1.5, s * 0.025), Qt.PenStyle.SolidLine,
                          Qt.PenCapStyle.RoundCap))
            p.drawArc(QRectF(ex - s * 0.06, eye_y - s * 0.03, s * 0.12, s * 0.08), 200 * 16, 140 * 16)
            continue
        r = s * (0.085 if state in ("listening", "speaking", "error") else 0.07)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(245, 250, 255))
        p.drawEllipse(QPointF(ex, eye_y), r, r * 1.1)
        look = {"processing": 0.35, "speaking": 0.0}.get(state, 0.0) * r
        p.setBrush(QColor(15, 20, 35))
        p.drawEllipse(QPointF(ex + look, eye_y + r * 0.1), r * 0.5, r * 0.6)
        p.setBrush(QColor(255, 255, 255, 230))
        p.drawEllipse(QPointF(ex + look - r * 0.15, eye_y - r * 0.15), r * 0.16, r * 0.16)

    # mouth / extras per state
    p.setPen(QPen(QColor(235, 245, 255, 200), max(1.2, s * 0.018), Qt.PenStyle.SolidLine,
                  Qt.PenCapStyle.RoundCap))
    p.setBrush(Qt.BrushStyle.NoBrush)
    my = cy + s * 0.12
    if state == "speaking":
        p.setBrush(QColor(15, 20, 35))
        p.drawEllipse(QPointF(cx, my + s * 0.01), s * 0.04, s * 0.03 + s * 0.015 * (0.5 + 0.5 * math.sin(t * 14)))
    elif state == "error":
        p.drawArc(QRectF(cx - s * 0.05, my, s * 0.10, s * 0.06), 20 * 16, 140 * 16)
    elif state == "success":
        p.drawArc(QRectF(cx - s * 0.07, my - s * 0.04, s * 0.14, s * 0.09), 200 * 16, 140 * 16)
    elif state != "sleeping":
        p.drawArc(QRectF(cx - s * 0.04, my - s * 0.01, s * 0.08, s * 0.04), 200 * 16, 140 * 16)
    if state == "sleeping":
        p.setPen(QColor(200, 215, 255, 190))
        f = p.font()
        f.setPixelSize(max(8, int(s * 0.16)))
        f.setBold(True)
        p.setFont(f)
        p.drawText(QPointF(cx + s * 0.30, cy - s * 0.18), "z")
        f.setPixelSize(max(6, int(s * 0.11)))
        p.setFont(f)
        p.drawText(QPointF(cx + s * 0.40, cy - s * 0.30), "z")
    p.restore()


# --------------------------------------------------------------------------- widget
class MascotView(QWidget):
    """Square widget that shows the mascot for a state (see module docstring)."""

    def __init__(self, size: int = 96, parent: "QWidget | None" = None, *, bob: bool = True,
                 idle_pose: str = "idle", halo: bool = False, interactive: bool = False) -> None:
        require_qt()
        super().__init__(parent)
        self._size = int(size)
        self._idle_pose = idle_pose if idle_pose in MASCOT_STATES else "idle"   # e.g. peek / hanging
        self._halo = halo
        self._standby = False
        self._state = self._idle_pose
        self._prev = ""
        self._fade = 1.0                       # 0 -> 1 cross-fade progress
        self._bob_on = bob
        self._t0 = time.monotonic()
        self._asleep = False
        self._app_state = "ready"
        self._reaction = ""                   # one-shot pose shown over the base pose ("" = none)
        self._cool = False                     # GPU transcription: idle pose wears sunglasses
        self._audio_level = 0.0
        self._renderers: dict[str, Any] = {}   # state -> QSvgRenderer | QPixmap | None
        self._cache: dict[tuple[str, int, float], "QPixmap"] = {}
        self.setFixedSize(self._size, self._size)
        # interactive: hover -> shy, click -> laugh (events still reach the parent, e.g. drags)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, not interactive)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(FADE_MS)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.valueChanged.connect(self._on_fade)
        self._timer = QTimer(self)
        self._timer.setInterval(33)            # ~30 fps: a 2.5 px bob needs no more
        self._timer.timeout.connect(self.update)
        self._sleep_timer = QTimer(self)
        self._sleep_timer.setSingleShot(True)
        self._sleep_timer.setInterval(int(SLEEP_AFTER_S * 1000))
        self._sleep_timer.timeout.connect(self._fall_asleep)
        self._reaction_timer = QTimer(self)
        self._reaction_timer.setSingleShot(True)
        self._reaction_timer.timeout.connect(self._end_reaction)
        self._blink_timer = QTimer(self)
        self._blink_timer.setSingleShot(True)
        self._blink_timer.timeout.connect(self._blink)
        subscribe_weak(self._on_theme)

    # ------------------------------------------------------------------ API
    @property
    def state(self) -> str:
        return self._state

    def sizeHint(self) -> "QSize":  # noqa: N802
        return QSize(self._size, self._size)

    @guarded
    def set_state(self, state: str) -> None:
        """Show ``state`` (one of MASCOT_STATES) with a quick cross-fade."""
        state = state if state in MASCOT_STATES else "idle"
        if state == self._state:
            return
        self._prev, self._state = self._state, state
        self._fade = 0.0
        self._anim.stop()
        if self.isVisible() and "blink" not in (state, self._prev):   # a 150 ms blink must snap
            self._anim.start()
        else:
            self._fade = 1.0
        self._sync_timer()
        self.update()

    @guarded
    def apply_app_state(self, app_state: str) -> None:
        """Feed the AppState key; handles the 60 s sleep timer."""
        was = self._app_state
        self._app_state = str(app_state).lower()
        if self._app_state not in ("listening", "speaking"):
            self._audio_level = 0.0
        if self._app_state in ("listening", "speaking"):      # never keep a happy flash over listening
            self._reaction = ""
            self._reaction_timer.stop()
        if self._app_state == "ready":
            if self.isVisible() and not self._asleep:
                self._sleep_timer.start()
        else:
            self._sleep_timer.stop()
            self._asleep = False
        self._refresh()
        if self._app_state == "listening" and was not in ("listening", "speaking", "processing"):
            self.react("surprised")

    @guarded
    def celebrate(self) -> None:
        """A final transcript arrived: ``success`` for 1.2 s, then back to the mapped state."""
        self.react("success", SUCCESS_FOR_MS)

    @guarded
    def react(self, pose: str, ms: int = REACTION_MS) -> None:
        """Show ``pose`` over the base pose for ``ms`` (0 = until :meth:`end_reaction`), then go back.

        Never shown over ``error``; entering listening clears it, so it can't stick there either."""
        self._reaction = pose
        self._asleep = False
        if ms:
            self._reaction_timer.start(int(ms))
        else:
            self._reaction_timer.stop()
        self._refresh()

    @guarded
    def end_reaction(self, pose: str) -> None:
        """End a held reaction (e.g. ``shy`` on hover leave) if it is still the one showing."""
        if self._reaction == pose:
            self._reaction_timer.stop()
            self._end_reaction()

    @guarded
    def set_gpu(self, on: bool) -> None:
        """Transcribing on the GPU: the plain idle pose becomes ``cool``."""
        if on != self._cool:
            self._cool = on
            self._refresh()

    @guarded
    def set_standby(self, standby: bool) -> None:
        """Model unloaded / waiting: show the sleeping Eco while ready."""
        if standby != self._standby:
            self._standby = standby
            self._refresh()

    def _refresh(self) -> None:
        state = mascot_state_for(self._app_state, asleep=self._asleep or self._standby)
        if state == "idle":
            state = "cool" if self._cool and self._idle_pose == "idle" else self._idle_pose
        if self._reaction and self._app_state != "error":
            state = self._reaction
        self.set_state(state)

    @guarded
    def _fall_asleep(self) -> None:
        if self._app_state == "ready":
            self._asleep = True
            self._refresh()

    @guarded
    def _end_reaction(self) -> None:
        ended, self._reaction = self._reaction, ""
        self._refresh()
        if self._app_state == "ready" and self.isVisible() and ended != "blink":   # blinks don't delay sleep
            self._sleep_timer.start()

    @guarded
    def _blink(self) -> None:
        if self._state == "idle" and not self._reaction:   # only the plain idle pose has a matching blink
            self.react("blink", BLINK_MS)
        self._blink_timer.start(random.randint(*BLINK_EVERY_MS))

    # ------------------------------------------------------------------ rendering
    def _source(self, state: str) -> Any:
        if state not in self._renderers:
            src: Any = None
            path = mascot_file(state)
            if path is not None:
                try:
                    if path.suffix == ".svg":
                        r = QSvgRenderer(str(path))
                        src = r if r.isValid() else None
                    else:
                        pm = QPixmap(str(path))
                        src = pm if not pm.isNull() else None
                except Exception:  # noqa: BLE001 - a broken asset must not break the UI
                    log.warning("mascot: cannot load %s", path, exc_info=True)
            self._renderers[state] = src
        return self._renderers[state]

    def has_art(self, state: str) -> bool:
        return self._source(state) is not None

    def _pixmap(self, state: str) -> "QPixmap | None":
        """State art rasterised at the physical size (cached): crisp on HiDPI."""
        dpr = self.devicePixelRatioF()
        key = (state, self._size, round(dpr, 2))
        pm = self._cache.get(key)
        if pm is not None:
            return pm
        src = self._source(state)
        if src is None:
            return None
        phys = max(1, int(round(self._size * dpr)))
        img = QImage(phys, phys, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if isinstance(src, QSvgRenderer):
            view = src.viewBoxF()
            side = max(view.width(), view.height()) or 1.0
            scale = phys / side                     # keep aspect, centred
            w, h = view.width() * scale, view.height() * scale
            src.render(p, QRectF((phys - w) / 2, (phys - h) / 2, w, h))
        else:
            scaled = src.scaled(phys, phys, Qt.AspectRatioMode.KeepAspectRatio,
                                Qt.TransformationMode.SmoothTransformation)
            p.drawPixmap((phys - scaled.width()) // 2, (phys - scaled.height()) // 2, scaled)
        p.end()
        pm = QPixmap.fromImage(img)
        pm.setDevicePixelRatio(dpr)
        if len(self._cache) > 24:
            self._cache.clear()
        self._cache[key] = pm
        return pm

    def _draw_state(self, p: "QPainter", state: str, rect: "QRectF", t: float) -> None:
        pm = self._pixmap(state)
        if pm is not None:
            p.drawPixmap(rect.toRect().topLeft(), pm)
        else:
            paint_placeholder(p, rect, state, t)

    # ------------------------------------------------------------------ animation plumbing
    @guarded
    def _on_fade(self, v: Any) -> None:
        self._fade = float(v)
        self.update()

    @guarded
    def set_audio_level(self, level: float) -> None:
        """Set the listening echo size (perceptual level, 0..1)."""
        if self._app_state not in ("listening", "speaking"):
            return
        self._audio_level = max(0.0, min(1.0, float(level)))
        self.update()

    def _animating(self) -> bool:
        return self.isVisible() and self.isEnabled()

    def _sync_timer(self) -> None:
        # The placeholder blinks / "talks", so it needs the timer even without bob;
        # real art only needs it for the bob.
        if self._animating() and (self._bob_on or not self.has_art(self._state)):
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()

    def _on_theme(self, _theme: Any) -> None:
        self.update()

    @guarded
    def showEvent(self, event: Any) -> None:  # noqa: N802
        super().showEvent(event)
        self._sync_timer()
        self._blink_timer.start(random.randint(*BLINK_EVERY_MS))
        if self._app_state == "ready" and not self._asleep and not self._reaction:
            self._sleep_timer.start()

    @guarded
    def hideEvent(self, event: Any) -> None:  # noqa: N802
        super().hideEvent(event)
        self._timer.stop()
        self._sleep_timer.stop()
        self._blink_timer.stop()
        self._anim.stop()
        self._fade = 1.0

    @guarded
    def enterEvent(self, event: Any) -> None:  # noqa: N802
        super().enterEvent(event)
        self.react("shy", 0)

    @guarded
    def leaveEvent(self, event: Any) -> None:  # noqa: N802
        super().leaveEvent(event)
        self.end_reaction("shy")

    @guarded
    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        self.react("laugh")
        super().mousePressEvent(event)                  # ignored -> the parent still gets it (drag)

    @guarded
    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        t = time.monotonic() - self._t0
        bob = BOB_PX * (self._size / 96.0 if self._size < 96 else 1.0) * math.sin(2 * math.pi * t / BOB_PERIOD_S) \
            if self._bob_on else 0.0
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        full = QRectF(0, 0, self._size, self._size)
        if self._app_state in ("ready", "listening", "speaking") and not self._standby:
            self._paint_echo(p)
        if self._halo:
            self._paint_halo(p)
        p.translate(0, bob)
        if self._state == "speaking" and self._fade >= 1.0:
            self._scaled(p, 1.0 + 0.025 * math.sin(2 * math.pi * t / 0.7))   # the art is static: pulse it
        f = self._fade
        if f < 1.0 and self._prev:
            # outgoing: shrinks and fades; incoming: grows from 92 % and fades in
            p.save()
            p.setOpacity(max(0.0, 1.0 - f))
            self._scaled(p, 1.0 - 0.06 * f)
            self._draw_state(p, self._prev, full, t)
            p.restore()
            p.save()
            p.setOpacity(f)
            self._scaled(p, 0.92 + 0.08 * f)
            self._draw_state(p, self._state, full, t)
            p.restore()
        else:
            self._draw_state(p, self._state, full, t)
        p.end()

    def _paint_echo(self, p: "QPainter") -> None:
        """Bold split echo arcs behind Eco; audio level gently opens them."""
        th = current_theme()
        cx, cy = self._size / 2.0, self._size * 0.52
        active = self._app_state in ("listening", "speaking")
        # MOTION['base'] is the smoothing reference used by the listening waveform;
        # there is no idle timer or independent pulse, so reduced-motion stays still.
        response = self._audio_level if active and MOTION["base"] > 0 else 0.0
        for i, role in enumerate(("accent", "success", "accent")):
            base = (0.22, 0.34, 0.46)[i]
            radius = self._size * (base + response * (0.06 + i * 0.025))
            key = role if th.is_dark or role == "success" else "accent_lip"
            rgba = th.rgba(key)
            color = QColor(rgba[0], rgba[1], rgba[2], 255)
            p.setBrush(Qt.BrushStyle.NoBrush)
            pen = QPen(color, max(4.0, self._size * 0.052))
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            rect = QRectF(cx - radius, cy - radius, radius * 2, radius * 2)
            p.drawArc(rect, 130 * 16, 100 * 16)
            p.drawArc(rect, -50 * 16, 100 * 16)

    def _paint_halo(self, p: "QPainter") -> None:
        """Soft light disc behind the art: the navy body would otherwise vanish on dark glass."""
        th = current_theme()
        c = QPointF(self._size / 2.0, self._size * 0.52)
        r = self._size * 0.5
        g = QRadialGradient(c, r)
        base = th.rgba("accent")
        g.setColorAt(0.0, QColor(base[0], base[1], base[2], 58 if th.is_dark else 40))
        g.setColorAt(0.65, QColor(base[0], base[1], base[2], 26 if th.is_dark else 18))
        g.setColorAt(1.0, QColor(base[0], base[1], base[2], 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(g))
        p.drawEllipse(c, r, r)

    def _scaled(self, p: "QPainter", k: float) -> None:
        c = self._size / 2.0
        p.translate(c, c)
        p.scale(k, k)
        p.translate(-c, -c)


# --------------------------------------------------------------------------- self-test (no Qt needed)
def _self_test() -> int:
    assert mascot_state_for("loading") == "processing"
    assert mascot_state_for("ready") == "idle"
    assert mascot_state_for("ready", asleep=True) == "sleeping"
    assert mascot_state_for("ready", success=True) == "success"
    assert mascot_state_for("listening") == "listening"
    assert mascot_state_for("speaking") == "speaking"
    assert mascot_state_for("error") == "error"
    found = [s for s in MASCOT_STATES if mascot_file(s)]
    print(f"mascot self-test passed; art found for {len(found)}/{len(MASCOT_STATES)} states in {mascot_dir()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_self_test())
