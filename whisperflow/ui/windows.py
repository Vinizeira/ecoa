"""
Top-level windows of the premium UI: Focus pill, Docked window, Settings dialog.

* :class:`FocusPill`   - "Focus" mode. A small floating always-on-top pill: status
  dot + mini waveform + only the latest sentence (elided). It can never take
  focus (``WindowDoesNotAcceptFocus`` + ``WA_ShowWithoutActivating``), is draggable
  from any empty area and remembers its position.
* :class:`DockedWindow` - "Full" mode. A tall frameless glass window anchored to the
  right (or left) screen edge with the full history, animated scrolling, a header
  with controls, a resizable inner edge and a responsive layout.
* :class:`SettingsDialog` - modal glass dialog: opacity (live preview), theme
  (Dark / Light / Custom accent), model "Performance <-> Precision" slider and
  language. Values are persisted by :class:`~whisperflow.ui.app_window.PremiumUI`.

Every window paints its own glass via :class:`GlassPanel`; colours/sizes come from
``styles.qss`` (objectName / ``role`` / ``variant`` properties) and the active theme.
"""
from __future__ import annotations

import logging
from typing import Any

from .theme import ALT_ACCENT, DEFAULT_ACCENT, MOTION, current_theme, hex_to_rgba, to_hex
from .ui_components import (
    QT_AVAILABLE,
    GlassPanel,
    IconButton,
    StatusDot,
    Toast,
    TranscriptionLabel,
    WaveformVisualizer,
    apply_drop_shadow,
    enable_native_backdrop,
    guarded,
    require_qt,
)

log = logging.getLogger(__name__)

if QT_AVAILABLE:
    from PyQt6.QtCore import (
        QEasingCurve,
        QPoint,
        QPropertyAnimation,
        QRectF,
        QSettings,
        Qt,
        QTimer,
        pyqtSignal,
    )
    from PyQt6.QtGui import QColor, QGuiApplication, QKeySequence, QShortcut
    from PyQt6.QtWidgets import (
        QButtonGroup,
        QColorDialog,
        QComboBox,
        QDialog,
        QFrame,
        QHBoxLayout,
        QLabel,
        QPushButton,
        QScrollArea,
        QSizePolicy,
        QSlider,
        QVBoxLayout,
        QWidget,
    )
else:  # pragma: no cover - stand-ins so the module imports without PyQt6
    class QWidget:  # type: ignore[no-redef]
        pass

    class QDialog(QWidget):  # type: ignore[no-redef]
        pass

    class QScrollArea(QWidget):  # type: ignore[no-redef]
        pass

    def pyqtSignal(*_a: Any, **_k: Any) -> Any:  # type: ignore[no-redef]
        return None


SETTINGS_ORG = "Ecoa"
SETTINGS_APP = "PremiumUI"

#: Performance <-> Precision steps. Figures are approximate for faster-whisper with
#: int8 on a modern 4-8 core CPU (speed = audio seconds per wall second).
MODEL_STEPS: list[tuple[str, str, str]] = [
    ("tiny", "Fastest", "~10x real time on CPU · ~75 MB download · ~0.4 GB RAM. "
                        "Instant feedback, but misses more words and accents."),
    ("base", "Fast", "~7x real time · ~145 MB · ~0.5 GB RAM. Good for quick notes in a quiet room."),
    ("small", "Balanced", "~4x real time · ~480 MB · ~1 GB RAM. Recommended default for dictation."),
    ("medium", "Accurate", "~2x real time · ~1.5 GB · ~2.5 GB RAM. Noticeably better; a GPU helps."),
    ("large-v3", "Max precision", "~1x real time on CPU · ~3 GB · ~4.5 GB RAM (int8). "
                                  "Best accuracy and punctuation; GPU strongly recommended."),
]
MODEL_SIZES = [m[0] for m in MODEL_STEPS]

LANGUAGES: list[tuple[str | None, str]] = [
    (None, "Auto-detect"),
    ("pt", "Português"),
    ("en", "English"),
    ("es", "Español"),
]

ACCENT_SWATCHES = [DEFAULT_ACCENT, ALT_ACCENT, "#34D399", "#F59E0B", "#F472B6"]

SHADOW = 12            # painted shadow margin around floating glass (px)


def _set_role(widget: "QWidget", role: str, **props: str) -> "QWidget":
    """Tag a widget for QSS ([role="..."] / [variant="..."] / [tone="..."] selectors)."""
    widget.setProperty("role", role)
    for k, v in props.items():
        widget.setProperty(k, v)
    return widget


def _repolish(widget: "QWidget") -> None:
    """Re-evaluate QSS after a dynamic property change."""
    st = widget.style()
    st.unpolish(widget)
    st.polish(widget)
    widget.update()


def _clamp_to_screens(pos: "QPoint", size: Any) -> "QPoint":
    """Keep a saved position on a connected monitor (monitors can disappear)."""
    center = pos + QPoint(size.width() // 2, size.height() // 2)
    if QGuiApplication.screenAt(center) is not None:
        return pos
    screen = QGuiApplication.primaryScreen()
    if screen is None:
        return pos
    area = screen.availableGeometry()
    return QPoint(area.center().x() - size.width() // 2, area.bottom() - size.height() - 48)


# =========================================================================== FocusPill
class FocusPill(QWidget):
    """Floating pill for Focus mode (never takes focus, draggable, position persisted)."""

    requestToggleListen = pyqtSignal()
    requestDock = pyqtSignal()
    requestContextMenu = pyqtSignal(object)      # QPoint (global)

    WIDTH = 440        # glass width; 8 pt grid
    HEIGHT = 48

    def __init__(self, settings: "QSettings | None" = None) -> None:
        require_qt()
        super().__init__(None)
        self._settings = settings or QSettings(SETTINGS_ORG, SETTINGS_APP)
        self._drag_offset: QPoint | None = None
        self._dragged = False
        self.setObjectName("FocusPill")
        self.setWindowTitle("Ecoa")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.panel = GlassPanel(self, radius=self.HEIGHT / 2, shadow_margin=SHADOW)
        outer.addWidget(self.panel)

        row = QHBoxLayout(self.panel)
        row.setContentsMargins(SHADOW + 12, SHADOW + 8, SHADOW + 8, SHADOW + 8 + 2)
        row.setSpacing(12)
        self.dot = StatusDot(self.panel)
        self.wave = WaveformVisualizer(18, self.panel, glow=False)
        self.wave.setFixedSize(72, 24)
        self.sentence = TranscriptionLabel(self.panel, single_line=True, font_px=14)
        self.sentence.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.btn_listen = IconButton("play", "Start listening", self.panel, size=32, icon_size=14,
                                     variant="primary")
        self.btn_dock = IconButton("dock", "Open full view", self.panel, size=32, icon_size=18)
        row.addWidget(self.dot)
        row.addWidget(self.wave)
        row.addWidget(self.sentence, 1)
        row.addWidget(self.btn_listen)
        row.addWidget(self.btn_dock)
        self.btn_listen.clicked.connect(lambda *_: self.requestToggleListen.emit())
        self.btn_dock.clicked.connect(lambda *_: self.requestDock.emit())

        self.toast_view = Toast(self.panel)
        self.setFixedSize(self.WIDTH + 2 * SHADOW, self.HEIGHT + 2 * SHADOW + 2)
        self._restore_position()

    # ------------------------------------------------------------------ API
    def set_listening(self, listening: bool) -> None:
        self.btn_listen.set_icon("pause" if listening else "play",
                                 "Pause listening" if listening else "Start listening")

    def toast(self, msg: str, level: str = "info", ms: int = 2500) -> None:
        rect = self.panel.glass_rect().adjusted(6, 6, -6, -6)
        self.toast_view.popup(msg, level, ms, rect)

    def save_position(self) -> None:
        self._settings.setValue("focus/pos", self.pos())

    def _restore_position(self) -> None:
        pos = self._settings.value("focus/pos")
        if isinstance(pos, QPoint):
            self.move(_clamp_to_screens(pos, self.size()))
            return
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            self.move(area.center().x() - self.width() // 2, area.bottom() - self.height() - 48)

    # ------------------------------------------------------------------ dragging
    @guarded
    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self._dragged = False
            event.accept()

    @guarded
    def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            self._dragged = True
            event.accept()

    @guarded
    def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._drag_offset is not None:
            self._drag_offset = None
            if self._dragged:
                self.save_position()
            event.accept()

    @guarded
    def mouseDoubleClickEvent(self, event: Any) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.requestDock.emit()
            event.accept()

    @guarded
    def contextMenuEvent(self, event: Any) -> None:  # noqa: N802
        self.requestContextMenu.emit(event.globalPos())
        event.accept()

    @guarded
    def closeEvent(self, event: Any) -> None:  # noqa: N802
        self.save_position()
        super().closeEvent(event)


# =========================================================================== smooth scrolling
class SmoothScrollArea(QScrollArea):
    """QScrollArea with animated wheel scrolling and stick-to-bottom auto-follow.

    Wheel deltas accumulate into a target value that the scrollbar eases to
    (220 ms OutCubic), so trackpads and wheels both glide instead of jumping.
    When new text arrives and the user was already at (or near) the bottom, the
    view follows it smoothly; if they scrolled up to read, it stays put.
    """

    STEP_PX = 64

    def __init__(self, parent: "QWidget | None" = None) -> None:
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        bar = self.verticalScrollBar()
        self._anim = QPropertyAnimation(bar, b"value", self)
        self._anim.setDuration(220)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._target = bar.value()
        self._follow = True
        bar.rangeChanged.connect(self._on_range_changed)
        bar.valueChanged.connect(self._on_value_changed)

    def scroll_to(self, value: int, duration: int = 220) -> None:
        bar = self.verticalScrollBar()
        value = max(bar.minimum(), min(bar.maximum(), int(value)))
        self._target = value
        self._anim.stop()
        self._anim.setDuration(duration)
        self._anim.setStartValue(bar.value())
        self._anim.setEndValue(value)
        self._anim.start()

    def scroll_to_bottom(self) -> None:
        self.scroll_to(self.verticalScrollBar().maximum(), int(MOTION["slow"]))

    @guarded
    def wheelEvent(self, event: Any) -> None:  # noqa: N802
        bar = self.verticalScrollBar()
        pixel = event.pixelDelta().y()
        delta = pixel if pixel else event.angleDelta().y() / 120.0 * self.STEP_PX
        if not delta:
            event.ignore()
            return
        base = self._target if self._anim.state() == QPropertyAnimation.State.Running else bar.value()
        self.scroll_to(int(base - delta))
        event.accept()

    @guarded
    def _on_value_changed(self, value: int) -> None:
        if self._anim.state() != QPropertyAnimation.State.Running:
            self._target = value
        bar = self.verticalScrollBar()
        self._follow = value >= bar.maximum() - 24

    @guarded
    def _on_range_changed(self, _lo: int, hi: int) -> None:
        if self._follow:
            # Defer one tick so the layout settles before we aim at the new bottom.
            QTimer.singleShot(0, self.scroll_to_bottom)


# =========================================================================== DockedWindow
class DockedWindow(QWidget):
    """Full mode: tall glass window docked to a screen edge with the whole history."""

    requestToggleListen = pyqtSignal()
    requestFocusView = pyqtSignal()
    requestSettings = pyqtSignal()
    requestCopy = pyqtSignal()
    requestClear = pyqtSignal()
    requestHide = pyqtSignal()
    requestToggleMode = pyqtSignal()
    requestContextMenu = pyqtSignal(object)      # QPoint (global)

    MIN_W, MAX_W, DEFAULT_W = 320, 720, 400
    EDGE_GAP = 12      # distance from the screen edge (px)
    GRIP = 8           # resize hot zone width (px)
    COMPACT_BELOW = 380

    def __init__(self, settings: "QSettings | None" = None) -> None:
        require_qt()
        super().__init__(None)
        self._settings = settings or QSettings(SETTINGS_ORG, SETTINGS_APP)
        self._side = str(self._settings.value("dock/side", "right") or "right")
        self._side = self._side if self._side in ("left", "right") else "right"
        try:
            self._width = int(self._settings.value("dock/width", self.DEFAULT_W))
        except (TypeError, ValueError):
            self._width = self.DEFAULT_W
        self._width = max(self.MIN_W, min(self.MAX_W, self._width))
        self._resizing = False
        self._resize_origin = (0, 0)
        self._backdrop_tried = False
        self._margin = SHADOW + 4

        self.setObjectName("DockedWindow")
        self.setWindowTitle("Ecoa")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        # Appears without stealing focus; a click still focuses it (needed for Ctrl+,).
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setMouseTracking(True)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.panel = GlassPanel(self, radius=20, shadow_margin=self._margin)
        self.panel.setMouseTracking(True)
        outer.addWidget(self.panel)
        self._build()

        QShortcut(QKeySequence("Ctrl+,"), self, activated=self.requestSettings.emit,
                  context=Qt.ShortcutContext.WindowShortcut)
        self.reanchor()

    # ------------------------------------------------------------------ construction
    def _build(self) -> None:
        self._root = QVBoxLayout(self.panel)
        self._root.setSpacing(12)
        self._apply_margins()

        # Header: status + title on the left, controls on the right.
        header = QHBoxLayout()
        header.setSpacing(8)
        self.dot = StatusDot(self.panel)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        self.title = _set_role(QLabel("Ecoa"), "title")
        self.state_label = _set_role(QLabel("Loading…"), "caption")
        titles.addWidget(self.title)
        titles.addWidget(self.state_label)
        header.addWidget(self.dot)
        header.addLayout(titles)
        header.addStretch(1)
        self.btn_listen = IconButton("play", "Start listening", self.panel, size=36, icon_size=16,
                                     variant="primary")
        self.btn_copy = IconButton("copy", "Copy last transcript", self.panel)
        self.btn_clear = IconButton("clear", "Clear history", self.panel)
        self.btn_focus = IconButton("focus", "Switch to Focus pill", self.panel)
        self.btn_settings = IconButton("settings", "Settings (Ctrl+,)", self.panel)
        self.btn_close = IconButton("close", "Hide", self.panel)
        for b in (self.btn_listen, self.btn_copy, self.btn_clear, self.btn_focus,
                  self.btn_settings, self.btn_close):
            header.addWidget(b)
        self._root.addLayout(header)

        self.btn_listen.clicked.connect(lambda *_: self.requestToggleListen.emit())
        self.btn_copy.clicked.connect(lambda *_: self.requestCopy.emit())
        self.btn_clear.clicked.connect(lambda *_: self.requestClear.emit())
        self.btn_focus.clicked.connect(lambda *_: self.requestFocusView.emit())
        self.btn_settings.clicked.connect(lambda *_: self.requestSettings.emit())
        self.btn_close.clicked.connect(lambda *_: self.requestHide.emit())

        self.wave = WaveformVisualizer(40, self.panel)
        self.wave.setFixedHeight(44)
        self._root.addWidget(self.wave)

        sep = _set_role(QFrame(self.panel), "separator")
        sep.setFixedHeight(1)
        self._root.addWidget(sep)

        self.scroll = SmoothScrollArea(self.panel)
        content = QWidget()
        content.setObjectName("HistoryContent")
        col = QVBoxLayout(content)
        col.setContentsMargins(0, 4, 12, 4)    # right gap keeps text clear of the scrollbar
        col.setSpacing(0)
        self.history = TranscriptionLabel(content, single_line=False, font_px=16)
        col.addWidget(self.history)
        col.addStretch(1)
        self.scroll.setWidget(content)
        self._root.addWidget(self.scroll, 1)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.mode_chip = _set_role(QPushButton("OVERLAY"), "chip")
        self.mode_chip.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mode_chip.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.mode_chip.clicked.connect(lambda *_: self.requestToggleMode.emit())
        self.lang_chip = _set_role(QLabel("AUTO"), "chip", tone="neutral")
        self.lang_chip.setToolTip("Detected language")
        self.latency = _set_role(QLabel("—"), "muted")
        self.latency.setToolTip("Time from end of speech to text")
        footer.addWidget(self.mode_chip)
        footer.addWidget(self.lang_chip)
        footer.addStretch(1)
        footer.addWidget(self.latency)
        self._root.addLayout(footer)

        self.toast_view = Toast(self.panel)

    def _apply_margins(self) -> None:
        m = self.panel.shadow_margin
        self._root.setContentsMargins(m + 16, m + 16, m + 16, m + 12)

    # ------------------------------------------------------------------ API
    @property
    def side(self) -> str:
        return self._side

    def set_side(self, side: str) -> None:
        self._side = "left" if side == "left" else "right"
        self._settings.setValue("dock/side", self._side)
        self.reanchor()

    def set_listening(self, listening: bool) -> None:
        self.btn_listen.set_icon("pause" if listening else "play",
                                 "Pause listening" if listening else "Start listening")

    def set_mode(self, mode: str) -> None:
        typing = mode == "typing"
        self.mode_chip.setText("TYPING" if typing else "OVERLAY")
        self.mode_chip.setToolTip("Text is typed into the focused app — click to switch" if typing
                                  else "Text stays in Ecoa — click to switch to typing")

    def set_latency(self, ms: float) -> None:
        if ms <= 0:
            self.latency.setText("—")
            return
        self.latency.setText(f"{ms:,.0f} ms" if ms < 10_000 else f"{ms / 1000:.1f} s")

    def set_language(self, lang: str | None) -> None:
        self.lang_chip.setText((lang or "auto").upper())

    def toast(self, msg: str, level: str = "info", ms: int = 2500) -> None:
        g = self.panel.glass_rect()
        rect = QRectF(g.left() + 16, g.top() + 64, g.width() - 32, 40)
        self.toast_view.popup(msg, level, ms, rect)

    def reanchor(self) -> None:
        """Snap to the configured edge of the current screen (full available height)."""
        screen = self.screen() if self.isVisible() else None
        screen = screen or QGuiApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        m = self.panel.shadow_margin
        gap = max(0, self.EDGE_GAP - m)            # shadow margin already spaces it out
        w = self._width + 2 * m
        h = area.height() - 2 * gap
        x = area.left() + gap if self._side == "left" else area.right() - w - gap + 1
        self.setGeometry(x, area.top() + gap, w, h)
        self._update_responsive()

    # ------------------------------------------------------------------ responsive layout
    def _update_responsive(self) -> None:
        compact = self._width < self.COMPACT_BELOW
        self.state_label.setVisible(not compact)
        self.btn_copy.setVisible(not compact)
        self.lang_chip.setVisible(not compact)

    # ------------------------------------------------------------------ edge resize
    def _on_grip(self, x: float) -> bool:
        g = self.panel.glass_rect()
        edge = g.left() if self._side == "right" else g.right()
        return abs(x - edge) <= self.GRIP

    @guarded
    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._on_grip(event.position().x()):
            self._resizing = True
            self._resize_origin = (int(event.globalPosition().x()), self._width)
            event.accept()
            return
        super().mousePressEvent(event)

    @guarded
    def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802
        if self._resizing:
            dx = int(event.globalPosition().x()) - self._resize_origin[0]
            if self._side == "right":
                dx = -dx                               # dragging the left edge leftwards grows it
            self._width = max(self.MIN_W, min(self.MAX_W, self._resize_origin[1] + dx))
            self.reanchor()
            event.accept()
            return
        grip = self._on_grip(event.position().x())
        self.setCursor(Qt.CursorShape.SizeHorCursor if grip else Qt.CursorShape.ArrowCursor)
        super().mouseMoveEvent(event)

    @guarded
    def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802
        if self._resizing:
            self._resizing = False
            self._settings.setValue("dock/width", self._width)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    @guarded
    def contextMenuEvent(self, event: Any) -> None:  # noqa: N802
        self.requestContextMenu.emit(event.globalPos())
        event.accept()

    @guarded
    def showEvent(self, event: Any) -> None:  # noqa: N802
        super().showEvent(event)
        if not self._backdrop_tried:
            self._backdrop_tried = True
            self._try_backdrop()
        self.reanchor()

    def _try_backdrop(self) -> None:
        """Real acrylic behind the glass when Windows allows it (see enable_native_backdrop).

        The blur covers the whole window rectangle, so with a backdrop the painted
        shadow margin is dropped and the glass radius matches DWM's 8 px corners.
        """
        if not bool(self._settings.value("ui/native_backdrop", True, type=bool)):
            return
        th = current_theme()
        tint = th.rgba("surface")
        backend = enable_native_backdrop(self, th.is_dark, (tint[0], tint[1], tint[2], 90))
        if backend == "none":
            return
        log.info("ui: docked window backdrop = %s", backend)
        self.panel.backdrop_active = True
        self.panel.set_shadow_margin(0)
        self.panel.set_radius(8)
        self._apply_margins()


# =========================================================================== SettingsDialog
class SettingsDialog(QDialog):
    """Modal glass settings dialog.

    Signals
    -------
    previewChanged(dict)  - live preview while editing ({"opacity", "theme", "accent"});
                            re-emitted with the original values on Cancel/Esc.
    saved(dict)           - full values on Save ({"model_size", "language", "opacity",
                            "theme", "accent"}); ``language`` is None for auto-detect.
    """

    previewChanged = pyqtSignal(object)
    saved = pyqtSignal(object)

    WIDTH = 440

    def __init__(self, values: dict[str, Any], parent: "QWidget | None" = None) -> None:
        require_qt()
        super().__init__(parent)
        self._orig = dict(values)
        self._accent = str(values.get("accent") or DEFAULT_ACCENT)
        self._drag: QPoint | None = None
        self.setObjectName("SettingsDialog")
        self.setWindowTitle("Ecoa settings")
        self.setModal(True)
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint
                            | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 24, 24, 32)       # room for the drop shadow
        self.panel = GlassPanel(self, radius=20, shadow_margin=0)
        # Static content -> a real QGraphicsDropShadowEffect is affordable here.
        apply_drop_shadow(self.panel, blur=40, dy=12)
        outer.addWidget(self.panel)
        self._build(values)
        self.setFixedWidth(self.WIDTH + 48)
        self.adjustSize()

    # ------------------------------------------------------------------ construction
    def _build(self, values: dict[str, Any]) -> None:
        lay = QVBoxLayout(self.panel)
        lay.setContentsMargins(24, 20, 24, 24)
        lay.setSpacing(16)

        head = QHBoxLayout()
        head.addWidget(_set_role(QLabel("Settings"), "title"))
        head.addStretch(1)
        close = IconButton("close", "Close (Esc)", self.panel)
        close.clicked.connect(lambda *_: self.reject())
        head.addWidget(close)
        lay.addLayout(head)

        # --- Appearance -------------------------------------------------------
        lay.addWidget(_set_role(QLabel("APPEARANCE"), "heading"))
        op_row = QHBoxLayout()
        op_row.addWidget(QLabel("Opacity"))
        op_row.addStretch(1)
        self.opacity_value = _set_role(QLabel(), "value")
        op_row.addWidget(self.opacity_value)
        lay.addLayout(op_row)
        self.opacity = QSlider(Qt.Orientation.Horizontal)
        self.opacity.setRange(40, 100)
        self.opacity.setPageStep(5)
        self.opacity.setValue(int(round(float(values.get("opacity", 0.92)) * 100)))
        self.opacity.setAccessibleName("Window opacity")
        lay.addWidget(self.opacity)

        lay.addWidget(QLabel("Theme"))
        seg = _set_role(QFrame(), "segmented")
        seg_lay = QHBoxLayout(seg)
        seg_lay.setContentsMargins(4, 4, 4, 4)
        seg_lay.setSpacing(4)
        self.theme_group = QButtonGroup(self)
        self.theme_group.setExclusive(True)
        self._theme_buttons: dict[str, QPushButton] = {}
        for key, label in (("dark", "Dark"), ("light", "Light"), ("custom", "Custom")):
            b = _set_role(QPushButton(label), "segment")
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            self.theme_group.addButton(b)
            seg_lay.addWidget(b, 1)
            self._theme_buttons[key] = b
        theme = str(values.get("theme") or "dark")
        self._theme_buttons.get(theme, self._theme_buttons["dark"]).setChecked(True)
        lay.addWidget(seg)

        self.accent_row = QWidget()
        acc = QHBoxLayout(self.accent_row)
        acc.setContentsMargins(0, 0, 0, 0)
        acc.setSpacing(8)
        acc.addWidget(_set_role(QLabel("Accent"), "caption"))
        acc.addStretch(1)
        self.swatch_group = QButtonGroup(self)
        self.swatch_group.setExclusive(True)
        self._swatches: dict[str, QPushButton] = {}
        for hx in ACCENT_SWATCHES:
            sw = _set_role(QPushButton(), "swatch")
            sw.setCheckable(True)
            sw.setCursor(Qt.CursorShape.PointingHandCursor)
            sw.setToolTip(hx)
            # Dynamic, data-driven fill (the swatch's own colour); frame lives in QSS.
            sw.setStyleSheet(f"QPushButton[role=\"swatch\"] {{ background: {hx}; }}")
            sw.clicked.connect(lambda _c=False, h=hx: self._set_accent(h))
            self.swatch_group.addButton(sw)
            acc.addWidget(sw)
            self._swatches[hx.upper()] = sw
        pick = _set_role(QPushButton("Pick…"), "segment")
        pick.setProperty("variant", "ghost")
        pick.setCursor(Qt.CursorShape.PointingHandCursor)
        pick.clicked.connect(lambda *_: self._pick_accent())
        acc.addWidget(pick)
        lay.addWidget(self.accent_row)

        # --- Transcription ----------------------------------------------------
        sep = _set_role(QFrame(), "separator")
        sep.setFixedHeight(1)
        lay.addWidget(sep)
        lay.addWidget(_set_role(QLabel("TRANSCRIPTION"), "heading"))
        model_row = QHBoxLayout()
        model_row.addWidget(QLabel("Model"))
        model_row.addStretch(1)
        self.model_value = _set_role(QLabel(), "value")
        model_row.addWidget(self.model_value)
        lay.addLayout(model_row)
        self.model = QSlider(Qt.Orientation.Horizontal)
        self.model.setRange(0, len(MODEL_STEPS) - 1)
        self.model.setPageStep(1)
        self.model.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.model.setTickInterval(1)
        self.model.setAccessibleName("Performance to precision")
        size = str(values.get("model_size") or "small")
        self.model.setValue(MODEL_SIZES.index(size) if size in MODEL_SIZES else 2)
        lay.addWidget(self.model)
        ends = QHBoxLayout()
        ends.addWidget(_set_role(QLabel("⚡ Performance"), "muted"))
        ends.addStretch(1)
        ends.addWidget(_set_role(QLabel("Precision ◎"), "muted"))
        lay.addLayout(ends)
        self.model_desc = _set_role(QLabel(), "description")
        self.model_desc.setWordWrap(True)
        self.model_desc.setMinimumHeight(36)
        lay.addWidget(self.model_desc)

        lang_row = QHBoxLayout()
        lang_row.addWidget(QLabel("Language"))
        lang_row.addStretch(1)
        self.language = QComboBox()
        self.language.setMinimumWidth(180)
        for code, label in LANGUAGES:
            self.language.addItem(label, code)
        cur_lang = values.get("language")
        cur_lang = None if cur_lang in (None, "", "auto") else str(cur_lang)
        idx = next((i for i, (c, _l) in enumerate(LANGUAGES) if c == cur_lang), 0)
        self.language.setCurrentIndex(idx)
        lang_row.addWidget(self.language)
        lay.addLayout(lang_row)

        # --- Footer -------------------------------------------------------------
        foot = QHBoxLayout()
        foot.setSpacing(8)
        foot.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.setProperty("variant", "ghost")
        cancel.clicked.connect(lambda *_: self.reject())
        save = QPushButton("Save")
        save.setProperty("variant", "primary")
        save.setDefault(True)
        save.setAutoDefault(True)
        save.clicked.connect(lambda *_: self._save())
        foot.addWidget(cancel)
        foot.addWidget(save)
        lay.addLayout(foot)

        self.opacity.valueChanged.connect(lambda *_: self._on_preview())
        self.theme_group.buttonClicked.connect(lambda *_: self._on_theme_clicked())
        self.model.valueChanged.connect(lambda *_: self._update_model_label())
        self._sync_swatches()
        self._update_model_label()
        self._update_opacity_label()
        self.accent_row.setVisible(self.theme_key() == "custom")

    # ------------------------------------------------------------------ values
    def theme_key(self) -> str:
        for key, b in self._theme_buttons.items():
            if b.isChecked():
                return key
        return "dark"

    def values(self) -> dict[str, Any]:
        theme = self.theme_key()
        return {
            "model_size": MODEL_SIZES[self.model.value()],
            "language": self.language.currentData(),
            "opacity": round(self.opacity.value() / 100.0, 2),
            "theme": theme,
            # Dark / Light ship with the signature cyan; Custom = dark glass + picked accent.
            "accent": self._accent if theme == "custom" else DEFAULT_ACCENT,
        }

    def _preview_values(self) -> dict[str, Any]:
        v = self.values()
        return {"opacity": v["opacity"], "theme": v["theme"], "accent": v["accent"]}

    # ------------------------------------------------------------------ handlers
    @guarded
    def _on_preview(self) -> None:
        self._update_opacity_label()
        self.previewChanged.emit(self._preview_values())

    @guarded
    def _on_theme_clicked(self) -> None:
        custom = self.theme_key() == "custom"
        self.accent_row.setVisible(custom)
        self.adjustSize()
        self._on_preview()

    @guarded
    def _set_accent(self, hx: str) -> None:
        try:
            hex_to_rgba(hx)
        except ValueError:
            return
        self._accent = hx.upper()
        self._sync_swatches()
        self._on_preview()

    @guarded
    def _pick_accent(self) -> None:
        initial = QColor(self._accent)
        color = QColorDialog.getColor(initial, self, "Accent colour")
        if color.isValid():
            self._set_accent(to_hex((color.red(), color.green(), color.blue())))

    def _sync_swatches(self) -> None:
        sw = self._swatches.get(self._accent.upper())
        if sw is not None:
            sw.setChecked(True)
        else:  # a picked colour: uncheck all preset swatches
            self.swatch_group.setExclusive(False)
            for b in self._swatches.values():
                b.setChecked(False)
            self.swatch_group.setExclusive(True)

    def _update_model_label(self) -> None:
        name, tag, desc = MODEL_STEPS[self.model.value()]
        self.model_value.setText(f"{name} · {tag}")
        self.model_desc.setText(desc)

    def _update_opacity_label(self) -> None:
        self.opacity_value.setText(f"{self.opacity.value()}%")

    @guarded
    def _save(self) -> None:
        self.saved.emit(self.values())
        self.accept()

    @guarded
    def reject(self) -> None:
        """Esc / Cancel / close: revert any live preview, then close."""
        self.previewChanged.emit({k: self._orig.get(k) for k in ("opacity", "theme", "accent")})
        super().reject()

    # ------------------------------------------------------------------ dragging (frameless)
    @guarded
    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    @guarded
    def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802
        if self._drag is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag)
            event.accept()

    @guarded
    def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802
        self._drag = None

    def center_on(self, widget: "QWidget | None") -> None:
        """Centre over ``widget`` if visible, else over the primary screen."""
        self.adjustSize()
        if widget is not None and widget.isVisible():
            c = widget.frameGeometry().center()
        else:
            screen = QGuiApplication.primaryScreen()
            if screen is None:
                return
            c = screen.availableGeometry().center()
        self.move(c.x() - self.width() // 2, c.y() - self.height() // 2)
