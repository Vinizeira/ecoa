"""
Top-level windows of the premium UI: Focus pill and Docked window.

* :class:`FocusPill`   - "Focus" mode, shown like an island: a small always-on-top pill
  (mascot + mini waveform + the live sentence or a compact keycap hint) that PremiumUI shows
  only while dictating and briefly after. It can never take focus
  (``WindowDoesNotAcceptFocus`` + ``WA_ShowWithoutActivating``). It always sits top-centre of
  the screen under the cursor; its width is free (drag a side edge) and persisted.
* :class:`DockedWindow` - "Full" mode. A tall frameless glass window with the whole history
  (cards), the mascot, an empty state, a footer with latency + model chip.

  Position model (``anchor``): ``float`` (free; geometry persisted), ``left`` / ``right``
  (snapped to a screen edge, full height) or one of the four corners. Drag it from the
  header or any empty area: released within ~24 px of a screen's left/right edge it snaps
  and docks there, otherwise it floats where dropped. All eight edges/corners resize it
  (within what the current anchor allows). A saved position that ends up off-screen
  (monitor unplugged) is moved back onto a connected screen.

The settings dialog lives in :mod:`ecoa.ui.settings_dialog` (re-exported here).
Every window paints its own glass via :class:`GlassPanel`; colours/sizes come from
``styles.qss`` (objectName / ``role`` / ``variant`` properties) and the active theme.
"""
from __future__ import annotations

import logging
import os
from typing import Any

from .empty_state import CompactHint, EmptyState
from .history import HistoryList, SmoothScrollArea  # noqa: F401  (SmoothScrollArea re-exported)
from .mascot import MascotView
from .settings_dialog import (  # noqa: F401  (re-exported for callers of the old module)
    ACCENT_SWATCHES,
    ISLAND_POSITIONS,
    SettingsDialog,
)
from .theme import current_theme
from .ui_components import (
    QT_AVAILABLE,
    ElidedLabel,
    GlassPanel,
    IconButton,
    StatusDot,
    Toast,
    TranscriptionLabel,
    WaveformVisualizer,
    enable_native_backdrop,
    guarded,
    native_backdrop_wanted,
    require_qt,
    ui_font,
)

log = logging.getLogger(__name__)

if QT_AVAILABLE:
    from PyQt6.QtCore import QPoint, QRect, QRectF, QSettings, QSize, Qt, pyqtSignal
    from PyQt6.QtGui import QAction, QCursor, QFontMetricsF, QGuiApplication, QKeySequence, QShortcut
    from PyQt6.QtWidgets import (
        QFrame,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QPushButton,
        QScrollArea,
        QSizePolicy,
        QStackedLayout,
        QVBoxLayout,
        QWidget,
    )
else:  # pragma: no cover - stand-ins so the module imports without PyQt6
    class QWidget:  # type: ignore[no-redef]
        pass

    QScrollArea = QWidget

    def pyqtSignal(*_a: Any, **_k: Any) -> Any:  # type: ignore[no-redef]
        return None


SETTINGS_ORG = "Ecoa"
SETTINGS_APP = os.environ.get("ECOA_SETTINGS_APP", "PremiumUI")   # tests use an isolated store

SHADOW = 12            # painted shadow margin around floating glass (px)
SNAP_PX = 24           # release this close to a screen's left/right edge -> dock there
ANCHORS = ("float", "left", "right", "top-left", "top-right", "bottom-left", "bottom-right")
ANCHOR_LABELS = {
    "float": "Flutuante", "left": "Ancorar à esquerda", "right": "Ancorar à direita",
    "top-left": "Canto superior esquerdo", "top-right": "Canto superior direito",
    "bottom-left": "Canto inferior esquerdo", "bottom-right": "Canto inferior direito",
}

ISLAND_MIN_W, ISLAND_MAX_W, ISLAND_DEFAULT_W = 360, 760, 520    # glass width (px)
ISLAND_FULL_W = 440        # below this the state label is hidden (the dot tells the state)
ISLAND_GRIP_W = 10         # width of the draggable strip on each side edge


def clamp_island_width(width: int) -> int:
    return max(ISLAND_MIN_W, min(ISLAND_MAX_W, int(width)))


def island_origin(area: "QRect", width: int, margin: int = 8) -> "QPoint":
    """Top-left of a horizontal island at the selected screen edge."""
    return QPoint(area.left() + (area.width() - width) // 2, area.top() + margin)


def island_position_origin(area: "QRect", width: int, height: int,
                           position: str, margin: int = 8) -> "QPoint":
    """Place the island centered along its selected screen edge."""
    if position == "bottom":
        return QPoint(area.left() + (area.width() - width) // 2,
                      area.bottom() - height + 1 - margin)
    if position == "left":
        return QPoint(area.left() + margin, area.top() + (area.height() - height) // 2)
    if position == "right":
        return QPoint(area.right() - width + 1 - margin, area.top() + (area.height() - height) // 2)
    return island_origin(area, width, margin)


class _IslandGrip(QWidget):
    """Invisible strip on a side edge of the island: drag to resize (the island stays centred)."""

    def __init__(self, pill: "FocusPill", sign: int) -> None:
        super().__init__(pill)
        self._pill, self._sign, self._origin = pill, sign, None
        self.setCursor(Qt.CursorShape.SizeHorCursor)

    @guarded
    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._origin = (event.globalPosition().x(), self._pill.glass_width)
            event.accept()

    @guarded
    def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802
        if self._origin is not None:
            x0, w0 = self._origin       # centred island: each edge moves half the width change
            self._pill.set_island_width(w0 + 2 * self._sign * (event.globalPosition().x() - x0), save=False)
            event.accept()

    @guarded
    def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802
        if self._origin is not None:
            self._origin = None
            self._pill.set_island_width(self._pill.glass_width)     # persist
            event.accept()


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


def _screen_areas() -> list["QRect"]:
    return [s.availableGeometry() for s in QGuiApplication.screens()]


def clamp_rect_to_screens(rect: "QRect") -> "QRect":
    """Return ``rect`` unchanged if enough of it is on a connected screen, else move/shrink it.

    "Enough" = at least 96x48 px of the rectangle (its title area) is visible on some screen.
    """
    areas = _screen_areas()
    if not areas:
        return rect
    best = max(areas, key=lambda a: max(0, a.intersected(rect).width()) * max(0, a.intersected(rect).height()))
    vis = best.intersected(rect)
    if vis.width() >= 96 and vis.height() >= 48:
        return rect
    primary = QGuiApplication.primaryScreen()
    area = primary.availableGeometry() if primary is not None else areas[0]
    w = min(rect.width(), area.width() - 24)
    h = min(rect.height(), area.height() - 24)
    return QRect(area.center().x() - w // 2, area.center().y() - h // 2, w, h)


def screen_for(point: "QPoint", name: str = "") -> Any:
    """Screen containing ``point``; else the screen called ``name``; else the primary one."""
    scr = QGuiApplication.screenAt(point)
    if scr is not None:
        return scr
    for s in QGuiApplication.screens():
        if name and s.name() == name:
            return s
    return QGuiApplication.primaryScreen()


# =========================================================================== FocusPill
class FocusPill(QWidget):
    """Island pill for Focus mode (never takes focus; edge position and width persisted)."""

    requestToggleListen = pyqtSignal()
    requestDock = pyqtSignal()
    requestHide = pyqtSignal()
    requestContextMenu = pyqtSignal(object)      # QPoint (global)

    HEIGHT = 48
    PEEK = 32          # transparent strip above the glass where Eco peeks out
    VERTICAL_PEEK = 28
    VERTICAL_WIDTH = 184
    VERTICAL_MIN_HEIGHT = 220

    def __init__(self, settings: "QSettings | None" = None) -> None:
        require_qt()
        super().__init__(None)
        self._settings = settings or QSettings(SETTINGS_ORG, SETTINGS_APP)
        self._has_text = False
        self._state = "loading"
        self.glass_width = ISLAND_DEFAULT_W
        position = str(self._settings.value("island/position", "top") or "top")
        self._position = position if position in {key for key, _ in ISLAND_POSITIONS} else "top"
        self._vertical = False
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
        self._outer = outer
        outer.setContentsMargins(0, self.PEEK, 0, 0)
        self.panel = GlassPanel(self, radius=self.HEIGHT / 2, shadow_margin=SHADOW)
        outer.addWidget(self.panel)

        row = QHBoxLayout(self.panel)
        self._row = row
        row.setContentsMargins(SHADOW + 14, SHADOW + 6, SHADOW + 8, SHADOW + 6 + 2)
        row.setSpacing(8)
        self.dot = StatusDot(self.panel, diameter=8)
        self.dot.setFixedSize(16, 16)
        self.wave = WaveformVisualizer(18, self.panel, glow=False)
        self.wave.setFixedSize(64, 24)
        self._status_row = QWidget(self.panel)
        status_layout = QHBoxLayout(self._status_row)
        status_layout.setContentsMargins(0, 0, 0, 0)
        status_layout.setSpacing(8)
        status_layout.addStretch(1)
        status_layout.addWidget(self.dot)
        status_layout.addWidget(self.wave)
        status_layout.addStretch(1)
        self.sentence = TranscriptionLabel(self.panel, single_line=True, font_px=14)
        self.sentence.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.hint = CompactHint(self.panel)
        self.state_label = ElidedLabel("Carregando", self.panel, px=12)
        self.state_label.setFixedWidth(72)
        self.state_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.btn_listen = IconButton("play", "Começar a ouvir", self.panel, size=32, icon_size=14,
                                     variant="primary")
        self.btn_dock = IconButton("dock", "Abrir a visão completa", self.panel, size=32, icon_size=18)
        self.btn_hide = IconButton("close", "Ocultar (reabra pela bandeja)", self.panel, size=28,
                                   icon_size=14)
        self._actions_row = QWidget(self.panel)
        actions_layout = QHBoxLayout(self._actions_row)
        actions_layout.setContentsMargins(0, 0, 0, 0)
        actions_layout.setSpacing(4)
        actions_layout.addWidget(self.btn_listen)
        actions_layout.addWidget(self.btn_dock)
        actions_layout.addWidget(self.btn_hide)
        row.addWidget(self._status_row)
        row.addWidget(self.hint, 1)
        row.addWidget(self.sentence, 1)
        row.addWidget(self.state_label)
        row.addWidget(self._actions_row)
        self.sentence.hide()
        self.btn_listen.clicked.connect(lambda *_: self.requestToggleListen.emit())
        self.btn_dock.clicked.connect(lambda *_: self.requestDock.emit())
        self.btn_hide.clicked.connect(lambda *_: self.requestHide.emit())

        self.toast_view = Toast(self.panel)
        self.setFixedHeight(self.PEEK + self.HEIGHT + 2 * SHADOW + 2)
        # Eco peeks over the top-left edge of the glass at a readable size (56 px). A child of
        # the window (not the panel) so it can overlap the strip above the glass.
        self.mascot = MascotView(56, self, idle_pose="peek", halo=False)
        self.mascot.move(SHADOW + 14, self.PEEK + SHADOW - 44)
        self.mascot.raise_()
        self._grips = (_IslandGrip(self, -1), _IslandGrip(self, 1))
        try:
            saved = int(self._settings.value("island/width", ISLAND_DEFAULT_W))
        except (TypeError, ValueError):
            saved = ISLAND_DEFAULT_W
        self.set_island_width(saved, save=False)
        self.set_position(self._position, save=False)

    # ------------------------------------------------------------------ API
    def set_listening(self, listening: bool) -> None:
        self.btn_listen.set_icon("pause" if listening else "play",
                                 "Pausar" if listening else "Começar a ouvir")

    def set_has_text(self, has_text: bool) -> None:
        """Text (partial or final) replaces the keycap hint; empty brings the hint back."""
        self._has_text = bool(has_text)
        self._sync_text()

    def _sync_text(self) -> None:
        show = self._has_text and self._state not in ("loading", "error")
        self.sentence.setVisible(show)
        self.hint.setVisible(not show)
        # The side pill's height was fixed for the old content; taller content squeezed the buttons onto the edge.
        if self._vertical and self._fit_vertical_height():
            self.place()

    def apply_state(self, key: str, *, label: str = "", model_ready: bool = True,
                    progress: float | None = None) -> None:
        self._state = key
        self.dot.set_state(key if key in ("loading", "ready", "listening", "speaking", "processing",
                                          "error") else "ready")
        self.state_label.setText(label)
        self.hint.set_state(key, model_ready=model_ready, progress=progress)
        self.mascot.apply_app_state(key)
        self.mascot.set_standby(key == "ready" and not model_ready)
        self._sync_text()

    def toast(self, msg: str, level: str = "info", ms: int = 2500) -> None:
        rect = self.panel.glass_rect().adjusted(6, 6, -6, -6)
        self.toast_view.popup(msg, level, ms, rect)

    def set_island_width(self, width: int, save: bool = True) -> None:
        """Set the glass width (clamped to the min/max), stay centred at the top; optionally persist."""
        self.glass_width = clamp_island_width(width)
        if save:
            self._settings.setValue("island/width", self.glass_width)
        self.state_label.setVisible(self._vertical or self.glass_width >= ISLAND_FULL_W)
        self.setFixedWidth(self._window_width())
        for grip, x in zip(self._grips, (SHADOW, self.width() - SHADOW - ISLAND_GRIP_W)):
            grip.setGeometry(x, self.PEEK + SHADOW, ISLAND_GRIP_W, self.HEIGHT)
            grip.setVisible(not self._vertical)
            grip.raise_()
        if self._vertical:
            self._fit_vertical_height()
        else:
            self.setFixedHeight(self.PEEK + self.HEIGHT + 2 * SHADOW + 2)
        self.place()

    def _fit_vertical_height(self) -> bool:
        """Size the side pill to its content (which changes with the state); True if it changed."""
        self._row.invalidate()
        h = max(self.VERTICAL_MIN_HEIGHT, self.VERTICAL_PEEK + self._row.sizeHint().height())
        if h == self.height():
            return False
        self.setFixedHeight(h)
        return True

    def _window_width(self) -> int:
        return self.VERTICAL_WIDTH if self._vertical else self.glass_width + 2 * SHADOW

    def _apply_position_layout(self) -> None:
        self._vertical = self._position in ("left", "right")
        if self._vertical:
            self._row.setDirection(QVBoxLayout.Direction.TopToBottom)
            # The glass ends SHADOW + 2 px (lip) above the panel's bottom: pad from there.
            self._row.setContentsMargins(14, 36, 14, SHADOW + 2 + 14)
            self._row.setSpacing(10)
            self._row.setStretch(1, 0)
            self._row.setStretch(2, 0)
            self._row.setAlignment(self._status_row, Qt.AlignmentFlag.AlignHCenter)
            self._row.setAlignment(self.state_label, Qt.AlignmentFlag.AlignHCenter)
            self._row.setAlignment(self._actions_row, Qt.AlignmentFlag.AlignHCenter)
            self._outer.setContentsMargins(0, self.VERTICAL_PEEK, 0, 0)
            self.state_label.setVisible(True)
            self.state_label.setFixedWidth(self.VERTICAL_WIDTH - 2 * (SHADOW + 14))
            self.state_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            self.mascot.move((self._window_width() - self.mascot.width()) // 2, 0)
        else:
            self._row.setDirection(QVBoxLayout.Direction.LeftToRight)
            self._row.setContentsMargins(SHADOW + 14, SHADOW + 6, SHADOW + 8, SHADOW + 8)
            self._row.setSpacing(8)
            self._row.setStretch(1, 1)
            self._row.setStretch(2, 1)
            self._outer.setContentsMargins(0, self.PEEK, 0, 0)
            self.state_label.setVisible(self.glass_width >= ISLAND_FULL_W)
            self.state_label.setFixedWidth(72)
            self.state_label.setAlignment(Qt.AlignmentFlag.AlignLeft)
            self.mascot.move(SHADOW + 14, self.PEEK + SHADOW - 44)
        self.hint.set_stacked(self._vertical)
        self._sync_text()

    def set_position(self, position: str, save: bool = True) -> None:
        """Set the pill's screen edge, using a vertical layout on the sides."""
        if position not in {key for key, _ in ISLAND_POSITIONS}:
            position = "top"
        self._position = position
        self._apply_position_layout()
        if save:
            self._settings.setValue("island/position", position)
        self.set_island_width(self.glass_width, save=False)

    def reset_island_width(self) -> None:
        self._settings.remove("island/width")
        self.set_island_width(ISLAND_DEFAULT_W, save=False)

    def place(self) -> None:
        """Move to the selected edge of the screen under the mouse pointer."""
        screen = screen_for(QCursor.pos())
        if screen is not None:
            self.move(island_position_origin(screen.availableGeometry(), self.width(), self.height(),
                                              self._position))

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
        """Alt+F4 only hides: Ecoa keeps running in the tray."""
        event.ignore()
        self.requestHide.emit()


# =========================================================================== DockedWindow
_EDGE_L, _EDGE_R, _EDGE_T, _EDGE_B = 1, 2, 4, 8
_ALLOWED_EDGES = {
    "float": _EDGE_L | _EDGE_R | _EDGE_T | _EDGE_B,
    "left": _EDGE_R, "right": _EDGE_L,
    "top-left": _EDGE_R | _EDGE_B, "top-right": _EDGE_L | _EDGE_B,
    "bottom-left": _EDGE_R | _EDGE_T, "bottom-right": _EDGE_L | _EDGE_T,
}


class _BannerText(QScrollArea):
    """Error message: full height when there is room, scrolls when there is not."""

    def __init__(self, parent: "QWidget") -> None:
        super().__init__(parent)
        self.label = QLabel("")
        self.label.setWordWrap(True)
        self.label.setMinimumWidth(1)       # a long path or URL is clipped, never widens the window
        self.label.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.setWidget(self.label)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)

    def set_message(self, message: str) -> None:
        # zero-width break after each "\", so a long Windows path wraps; screen readers get the original
        self.label.setText(message.replace("\\", "\\\u200b"))
        self.label.setAccessibleName(message)
        self.updateGeometry()

    def sizeHint(self) -> "QSize":  # noqa: N802
        return QSize(0, self.label.heightForWidth(self.viewport().width()))

    def minimumSizeHint(self) -> "QSize":  # noqa: N802
        return QSize(0, 2 * self.label.fontMetrics().lineSpacing())

    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.updateGeometry()               # the wrapped height depends on the width


class GripHint(QWidget):
    """A 32x4 rounded handle at the top-centre of a floating window (subtle 'you can move me')."""

    def __init__(self, parent: "QWidget") -> None:
        require_qt()
        super().__init__(parent)
        self.setFixedSize(32, 4)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def reposition(self) -> None:
        par = self.parentWidget()
        if par is not None and isinstance(par, GlassPanel):
            g = par.glass_rect()
            self.move(int(g.center().x() - self.width() / 2), int(g.top() + 6))
            self.raise_()

    @guarded
    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        from PyQt6.QtGui import QPainter
        from .ui_components import qcolor
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(qcolor(current_theme().rgba("text_muted"), 110))
        p.drawRoundedRect(QRectF(self.rect()), 2, 2)
        p.end()


class DockedWindow(QWidget):
    """Full mode: glass window with the whole history; movable, dockable and resizable."""

    requestToggleListen = pyqtSignal()
    requestFocusView = pyqtSignal()
    requestSettings = pyqtSignal()
    requestCopy = pyqtSignal()
    requestReadAloud = pyqtSignal()
    requestClear = pyqtSignal()
    requestHide = pyqtSignal()
    requestToggleMode = pyqtSignal()
    requestPickMic = pyqtSignal()
    requestPositionMenu = pyqtSignal(object)     # QPoint (global) below the pin button
    requestContextMenu = pyqtSignal(object)      # QPoint (global)
    anchorChanged = pyqtSignal(str)

    MIN_W, MAX_W, DEFAULT_W = 320, 1100, 440
    MIN_H, MAX_H, DEFAULT_H = 320, 1600, 680
    EDGE_GAP = 12      # visible distance between docked glass and the screen edge (px)
    GRIP = 8           # resize hot zone width (px)
    COMPACT_BELOW = 440
    BODY_MIN_H, LIST_MIN_H = 262, 40   # body floor with history: normally / under the error banner

    def __init__(self, settings: "QSettings | None" = None) -> None:
        require_qt()
        super().__init__(None)
        self._settings = settings or QSettings(SETTINGS_ORG, SETTINGS_APP)
        self._anchor = "right"
        self._width, self._height = self.DEFAULT_W, self.DEFAULT_H      # glass size
        self._float_rect = QRect()                                      # glass rect when floating
        self._screen_name = ""
        self._drag: QPoint | None = None
        self._dragging = False
        self._resize_mask = 0
        self._resize_origin: tuple[QRect, QPoint] | None = None
        self._backdrop_wanted = False
        self._backdrop_tried = False
        self._has_content = False
        self._compact = False
        self._margin = SHADOW + 4

        self.setObjectName("DockedWindow")
        self.setWindowTitle("Ecoa")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)
        # Appears without stealing focus; a click still focuses it (needed for Ctrl+, / Ctrl+C).
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setMouseTracking(True)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.panel = GlassPanel(self, radius=20, shadow_margin=self._margin)
        self.panel.setMouseTracking(True)
        outer.addWidget(self.panel)
        self._build()
        self._load_geometry()

        QShortcut(QKeySequence("Ctrl+,"), self, activated=self.requestSettings.emit,
                  context=Qt.ShortcutContext.WindowShortcut)
        app = QGuiApplication.instance()
        if app is not None:       # monitors come and go: keep the window on a connected screen
            app.screenRemoved.connect(lambda *_: self._apply_geometry())
            app.screenAdded.connect(lambda *_: self._apply_geometry())
        self._apply_geometry()

    # ------------------------------------------------------------------ construction
    def _build(self) -> None:
        self._root = QVBoxLayout(self.panel)
        self._root.setSpacing(12)
        self._apply_margins()

        # Header: mascot + title/status on the left, a few controls on the right (rest in "more").
        self.header = QWidget(self.panel)
        self.header.setObjectName("DockHeader")
        header = QHBoxLayout(self.header)
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        self.mascot = MascotView(40, self.header, interactive=True)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        self.title = _set_role(QLabel("Ecoa"), "title")
        # Status chip filled with the state colour (v3.1). It lives in the title column, which the
        # header layout keeps left of the buttons, so the label can elide but never slide under them.
        self.status_chip = _set_role(QFrame(self.header), "statuschip", tone="ready")
        self.status_chip.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        state_row = QHBoxLayout(self.status_chip)
        state_row.setContentsMargins(4, 1, 6, 1)
        state_row.setSpacing(2)
        self.dot = StatusDot(self.status_chip, diameter=6, color_role="on_role")
        self.dot.setFixedSize(16, 16)
        self.state_label = ElidedLabel("Carregando", self.status_chip, px=12, color_role="on_role")
        # Preferred (not Ignored): the chip sizes to the text, yet can still shrink and elide.
        self.state_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        state_row.addWidget(self.dot)
        state_row.addWidget(self.state_label, 1)
        chip_row = QHBoxLayout()
        chip_row.addWidget(self.status_chip)
        chip_row.addStretch(1)
        titles.addWidget(self.title)
        titles.addLayout(chip_row)
        header.addWidget(self.mascot)
        header.addLayout(titles, 1)
        self.btn_listen = IconButton("play", "Começar a ouvir", self.header, size=36, icon_size=16,
                                     variant="primary")
        self.btn_copy = IconButton("copy", "Copiar o último trecho", self.header)
        self.btn_read = IconButton("speaker", "Ler em voz alta", self.header)
        self.btn_focus = IconButton("focus", "Voltar para a pílula (compacta)", self.header)
        self.btn_settings = IconButton("settings", "Configurações (Ctrl+,)", self.header)
        self.btn_more = IconButton("more", "Mais opções (posição, pílula, limpar…)", self.header)
        self.btn_close = IconButton("close", "Ocultar (reabra pela bandeja)", self.header)
        for b in (self.btn_listen, self.btn_copy, self.btn_read, self.btn_focus, self.btn_settings, self.btn_more,
                  self.btn_close):
            header.addWidget(b)
        self._root.addWidget(self.header)

        self.btn_listen.clicked.connect(lambda *_: self.requestToggleListen.emit())
        self.btn_copy.clicked.connect(lambda *_: self.requestCopy.emit())
        self.btn_read.clicked.connect(lambda *_: self.requestReadAloud.emit())
        self.btn_focus.clicked.connect(lambda *_: self.requestFocusView.emit())
        self.btn_more.clicked.connect(lambda *_: self.requestPositionMenu.emit(
            self.btn_more.mapToGlobal(QPoint(0, self.btn_more.height() + 4))))
        self.btn_settings.clicked.connect(lambda *_: self.requestSettings.emit())
        self.btn_close.clicked.connect(lambda *_: self.requestHide.emit())
        # Least-used first: when the header does not fit, these move into the "more" menu.
        self._collapsible = [(b, QAction(b.accessibleName(), self)) for b in (self.btn_read, self.btn_focus)]
        for b, act in self._collapsible:
            act.setVisible(False)
            act.triggered.connect(lambda *_, b=b: b.click())
        self.overflow_actions = [act for _b, act in self._collapsible]

        # Error banner (only when there is history; the empty state carries the message itself).
        self.banner = _set_role(QFrame(self.panel), "banner")
        bl = QVBoxLayout(self.banner)     # stacked: the two buttons side by side do not fit 320 px
        bl.setContentsMargins(12, 8, 12, 8)
        bl.setSpacing(8)
        self.banner_scroll = _BannerText(self.banner)
        self.banner_text = self.banner_scroll.label
        self.banner_retry = QPushButton("Tentar de novo")
        self.banner_retry.setProperty("variant", "primary")
        self.banner_retry.setCursor(Qt.CursorShape.PointingHandCursor)
        self.banner_retry.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.banner_retry.clicked.connect(lambda *_: self.requestToggleListen.emit())
        self.banner_mic = QPushButton("Escolher microfone")
        self.banner_mic.setProperty("variant", "ghost")
        self.banner_mic.setCursor(Qt.CursorShape.PointingHandCursor)
        self.banner_mic.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.banner_mic.clicked.connect(lambda *_: self.requestPickMic.emit())
        bl.addWidget(self.banner_scroll)
        bl.addWidget(self.banner_retry)
        bl.addWidget(self.banner_mic)
        self.banner.hide()
        self._root.addWidget(self.banner)

        # "Nova versão disponível" (hidden until the update check finds one; see ecoa.ui.updates).
        from .updates import UpdateNotice
        self.update_notice = UpdateNotice(self.panel)
        self._root.addWidget(self.update_notice)
        from .gpu_hint import GpuHintNotice
        self.gpu_hint = GpuHintNotice(self.panel)
        self._root.addWidget(self.gpu_hint)

        self.wave = WaveformVisualizer(40, self.panel)
        self.wave.setFixedHeight(44)
        self._root.addWidget(self.wave)

        sep = _set_role(QFrame(self.panel), "separator")
        sep.setFixedHeight(1)
        self._root.addWidget(sep)

        self.search = QLineEdit(self.panel)
        self.search.setPlaceholderText("Buscar no histórico…")
        self.search.setClearButtonEnabled(True)
        self.search.setAccessibleName("Buscar no histórico")
        self.search.hide()
        self._root.addWidget(self.search)

        # Body: empty state until there is history.
        body = QWidget(self.panel)
        self._stack = QStackedLayout(body)
        self._stack.setContentsMargins(0, 0, 0, 0)
        self.empty = EmptyState(body, mascot_size=144)
        self.history = HistoryList(body)
        self._stack.addWidget(self.empty)
        self._stack.addWidget(self.history)
        self._stack.setCurrentWidget(self.empty)
        self.history.contentChanged.connect(self._on_content)
        self.search.textChanged.connect(self.history.set_filter)
        self.empty.requestToggleListen.connect(self.requestToggleListen.emit)
        self.empty.requestPickMic.connect(self.requestPickMic.emit)
        self._root.addWidget(body, 1)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.mode_chip = _set_role(QPushButton("NA TELA"), "chip")
        self.mode_chip.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mode_chip.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.mode_chip.clicked.connect(lambda *_: self.requestToggleMode.emit())
        self.lang_chip = _set_role(QLabel("AUTO"), "chip", tone="neutral")
        self.lang_chip.setToolTip("Idioma detectado")
        self.latency = _set_role(QLabel(""), "muted")
        self.latency.setToolTip("Tempo do fim da fala até o texto")
        self.latency.hide()                    # nothing to show until the first final
        self.model_chip = _set_role(QLabel("—"), "chip", tone="neutral")
        self.model_chip.setToolTip("Modelo ativo")
        footer.addWidget(self.mode_chip)
        footer.addWidget(self.lang_chip)
        footer.addStretch(1)
        footer.addWidget(self.latency)
        footer.addWidget(self.model_chip)
        self._root.addLayout(footer)

        self.toast_view = Toast(self.panel)
        # Subtle "this window floats" cue: a small grab handle on the top edge.
        self.grip_hint = GripHint(self.panel)
        self.grip_hint.hide()
        self._on_content(False)

    def _apply_margins(self) -> None:
        m = self.panel.shadow_margin
        self._root.setContentsMargins(m + 16, m + 16, m + 16, m + 12)

    # ------------------------------------------------------------------ API
    @property
    def anchor(self) -> str:
        return self._anchor

    @property
    def side(self) -> str:                        # kept for older callers
        return "left" if "left" in self._anchor else "right"

    def set_anchor(self, anchor: str, *, screen: Any = None) -> None:
        """Dock to an edge/corner, or ``float`` to leave the window where it is."""
        if anchor not in ANCHORS:
            return
        if anchor == "float":
            self._float_rect = self._glass_global_rect()      # freeze where it is now
        elif screen is not None:
            self._screen_name = screen.name()
        self._anchor = anchor
        self._settings.setValue("dock/anchor", anchor)
        self._save_geometry()
        self._apply_geometry()
        self.anchorChanged.emit(anchor)

    def set_side(self, side: str) -> None:        # kept for older callers
        self.set_anchor("left" if side == "left" else "right")

    def set_corner(self, corner: str) -> None:
        self.set_anchor(corner)

    def set_listening(self, listening: bool) -> None:
        self.btn_listen.set_icon("pause" if listening else "play",
                                 "Pausar" if listening else "Começar a ouvir")

    def set_mode(self, mode: str) -> None:
        typing = mode == "typing"
        self.mode_chip.setText("DIGITAÇÃO" if typing else "NA TELA")
        self.mode_chip.setToolTip("O texto é digitado no app em foco — clique para alternar" if typing
                                  else "O texto fica no Ecoa — clique para digitar nos outros apps")

    def set_latency(self, ms: float) -> None:
        if ms <= 0:
            self.latency.hide()
            return
        self.latency.show()
        self.latency.setText(f"{ms:,.0f} ms" if ms < 10_000 else f"{ms / 1000:.1f} s")

    def set_language(self, lang: str | None) -> None:
        self.lang_chip.setText((lang or "auto").upper())

    def set_model_chip(self, text: str, tooltip: str = "") -> None:
        self.model_chip.setText(text or "—")
        self.model_chip.setToolTip(tooltip or "Modelo ativo")

    def apply_state(self, key: str, *, label: str, tooltip: str, short: tuple[str, ...] = (),
                    model_ready: bool = True,
                    progress: float | None = None, message: str = "") -> None:
        self.dot.set_state(key if key in ("loading", "ready", "listening", "speaking", "processing",
                                          "error") else "ready")
        self.state_label.setText(label, *short)
        self.state_label.setToolTip(tooltip)
        tone = {"loading": "loading", "processing": "loading", "error": "error"}.get(key, "ready")
        if key == "ready" and not model_ready:
            tone = "sleeping"
        self.status_chip.setProperty("tone", tone)
        _repolish(self.status_chip)
        self.mascot.apply_app_state(key)
        self.mascot.set_standby(key == "ready" and not model_ready)
        self.empty.set_state(key, model_ready=model_ready, message=message, progress=progress)
        self._state_key = key
        self.banner_scroll.set_message(message or "Algo deu errado.")
        self._sync_banner()

    def _sync_banner(self) -> None:
        # Error wins: the banner (history view) / empty state (no history) is the one place it shows.
        # The error must not resize the window. With history the body has a fixed floor, which drops
        # while the banner shows: the list shrinks (and scrolls) to make room for it.
        show = getattr(self, "_state_key", "") == "error" and self._has_content
        body, has = self._stack.parentWidget(), self._has_content
        policy = QSizePolicy.Policy.Ignored if has else QSizePolicy.Policy.Preferred
        body.setSizePolicy(QSizePolicy.Policy.Preferred, policy)
        if show:
            body.setMinimumHeight(self.LIST_MIN_H)      # before showing the banner, or the window grows
        self.banner.setVisible(show)
        if not show:
            body.setMinimumHeight(self.BODY_MIN_H if has else 0)

    def set_shortcut_hint(self, combo: str) -> None:
        self.empty.set_shortcut(combo)

    def toast(self, msg: str, level: str = "info", ms: int = 2500) -> None:
        g = self.panel.glass_rect()
        rect = QRectF(g.left() + 16, g.top() + 64, g.width() - 32, 40)
        self.toast_view.popup(msg, level, ms, rect)

    @guarded
    def _on_content(self, has: bool) -> None:
        self._has_content = bool(has)
        self._stack.setCurrentWidget(self.history if has else self.empty)
        for btn, _act in self._collapsible:     # showing a widget grows the window at once: make room first
            btn.hide()
        self.mascot.setVisible(bool(has))        # the big mascot of the empty state replaces it
        self.btn_copy.setVisible(bool(has) and not self._compact)
        self._fit_header(self.panel.glass_rect().width())   # bring back the icons that still fit
        self.search.setVisible(bool(has))
        if not has:
            self.search.clear()
        self._sync_banner()

    # ------------------------------------------------------------------ native backdrop
    def set_native_backdrop(self, wanted: bool) -> None:
        self._backdrop_wanted = bool(wanted)

    # ------------------------------------------------------------------ geometry
    def _glass_global_rect(self) -> "QRect":
        m = self.panel.shadow_margin
        g = self.geometry()
        return QRect(g.left() + m, g.top() + m, g.width() - 2 * m, g.height() - 2 * m - (2 if m else 0))

    def _fit_header(self, glass_w: int) -> None:
        """Move least-used header icons into the "more" menu until the row fits ``glass_w``."""
        m = self._root.contentsMargins()
        avail = glass_w + 2 * self.panel.shadow_margin - m.left() - m.right()   # root margins include the shadow
        lay = self.header.layout()
        lay.setSpacing(8)
        lay.invalidate()
        cost = [b.width() + lay.spacing() for b, _act in self._collapsible]
        # Row width with none of them; computed instead of toggled, so a transient show never grows the window.
        need = lay.minimumSize().width() - sum(c for (b, _a), c in zip(self._collapsible, cost) if not b.isHidden())
        hide = len(cost)
        while hide > 0 and need + cost[hide - 1] <= avail:
            hide -= 1
            need += cost[hide]
        # Tighten the gaps, never drop a button, when the chip would not hold a short word ("Ouvindo").
        column = max(self.title.minimumSizeHint().width(), self.status_chip.minimumSizeHint().width())
        word = QFontMetricsF(ui_font(12)).horizontalAdvance("Ouvindo")
        if column + avail - need < self.status_chip.minimumSizeHint().width() + word + ElidedLabel.SLACK:
            lay.setSpacing(2)
        for i, (b, act) in enumerate(self._collapsible):
            b.setVisible(i >= hide)
        lay.invalidate()
        # The chip hugs the word that fits the title column, not the longest one.
        self.state_label.set_room(column + avail - lay.minimumSize().width()
                                  - self.status_chip.minimumSizeHint().width())
        for b, act in self._collapsible:
            act.setVisible(b.isHidden())
            act.setEnabled(b.isEnabled())

    def _set_glass_rect(self, glass: "QRect") -> None:
        self._update_responsive(glass.width())   # before setGeometry, or the header's minimum grows the window
        self._fit_header(glass.width())
        # Layouts cache a wider row's minimum until the next event loop pass: drop it now.
        self.header.updateGeometry()
        self.panel.updateGeometry()
        self.layout().activate()
        m = self.panel.shadow_margin
        self.setGeometry(glass.left() - m, glass.top() - m, glass.width() + 2 * m,
                         glass.height() + 2 * m + (2 if m else 0))

    def _target_screen(self) -> Any:
        if self.isVisible():
            return screen_for(self.geometry().center(), self._screen_name)
        for s in QGuiApplication.screens():
            if self._screen_name and s.name() == self._screen_name:
                return s
        return QGuiApplication.primaryScreen()

    def _apply_geometry(self) -> None:
        """Place the window for the current anchor (clamped to a connected screen)."""
        screen = self._target_screen()
        if screen is None:
            return
        area = screen.availableGeometry()
        gap = self.EDGE_GAP
        max_w, max_h = area.width() - 2 * gap, area.height() - 2 * gap
        if self._anchor == "float":
            r = QRect(self._float_rect)
            if r.isEmpty():
                r = QRect(0, 0, self._width, self._height)
                r.moveCenter(area.center())
            r.setWidth(max(self.MIN_W, min(r.width(), self.MAX_W)))
            r.setHeight(max(self.MIN_H, min(r.height(), self.MAX_H)))
            r = clamp_rect_to_screens(r)
            self._float_rect = r
            self._set_glass_rect(r)
        else:
            w = max(self.MIN_W, min(self._width, self.MAX_W, max_w))
            full = self._anchor in ("left", "right")
            h = max_h if full else max(self.MIN_H, min(self._height, self.MAX_H, max_h))
            x = area.left() + gap if "left" in self._anchor else area.right() - w - gap + 1
            y = area.bottom() - h - gap + 1 if self._anchor.startswith("bottom") else area.top() + gap
            self._set_glass_rect(QRect(x, y, w, h))

    def reanchor(self) -> None:                   # kept for older callers
        self._apply_geometry()

    def _save_geometry(self) -> None:
        s = self._settings
        s.setValue("dock/anchor", self._anchor)
        s.setValue("dock/width", self._width)
        s.setValue("dock/height", self._height)
        s.setValue("dock/screen", self._screen_name)
        r = self._float_rect
        s.setValue("dock/float", [r.x(), r.y(), r.width(), r.height()] if not r.isEmpty() else [])

    def _load_geometry(self) -> None:
        s = self._settings
        anchor = str(s.value("dock/anchor", "") or "")
        if anchor not in ANCHORS:                 # migrate the older side/corner keys
            corner = str(s.value("dock/corner", "") or "")
            side = str(s.value("dock/side", "right") or "right")
            anchor = corner if corner.startswith("bottom") else ("left" if side == "left" else "right")
        self._anchor = anchor

        def as_int(value: Any, default: int) -> int:
            try:
                return int(value)
            except (TypeError, ValueError):
                return default

        self._width = max(self.MIN_W, min(self.MAX_W, as_int(s.value("dock/width", self.DEFAULT_W), self.DEFAULT_W)))
        self._height = max(self.MIN_H, min(self.MAX_H, as_int(s.value("dock/height", self.DEFAULT_H), self.DEFAULT_H)))
        self._screen_name = str(s.value("dock/screen", "") or "")
        raw = s.value("dock/float")
        try:
            vals = [int(v) for v in raw] if raw else []
        except (TypeError, ValueError):
            vals = []
        if len(vals) == 4 and vals[2] > 0 and vals[3] > 0:
            self._float_rect = QRect(*vals)

    # ------------------------------------------------------------------ responsive layout
    def _update_responsive(self, glass_w: int) -> None:
        compact = glass_w < self.COMPACT_BELOW
        self._compact = compact
        self.btn_copy.setVisible(self._has_content and not compact)
        self.lang_chip.setVisible(not compact)
        self.grip_hint.setVisible(self._anchor == "float")
        self.grip_hint.reposition()

    # ------------------------------------------------------------------ drag / resize
    def _edges_at(self, pos: "QPoint") -> int:
        g = self.panel.glass_rect()
        allowed = _ALLOWED_EDGES.get(self._anchor, 0)
        x, y, mask = float(pos.x()), float(pos.y()), 0
        near_v = g.top() - self.GRIP <= y <= g.bottom() + self.GRIP
        near_h = g.left() - self.GRIP <= x <= g.right() + self.GRIP
        if near_v and abs(x - g.left()) <= self.GRIP:
            mask |= _EDGE_L
        if near_v and abs(x - g.right()) <= self.GRIP:
            mask |= _EDGE_R
        if near_h and abs(y - g.top()) <= self.GRIP:
            mask |= _EDGE_T
        if near_h and abs(y - g.bottom()) <= self.GRIP:
            mask |= _EDGE_B
        return mask & allowed

    @staticmethod
    def _cursor_for(mask: int) -> Any:
        horiz, vert = mask & (_EDGE_L | _EDGE_R), mask & (_EDGE_T | _EDGE_B)
        if horiz and vert:
            diag_back = (mask & _EDGE_L and mask & _EDGE_T) or (mask & _EDGE_R and mask & _EDGE_B)
            return Qt.CursorShape.SizeFDiagCursor if diag_back else Qt.CursorShape.SizeBDiagCursor
        if horiz:
            return Qt.CursorShape.SizeHorCursor
        if vert:
            return Qt.CursorShape.SizeVerCursor
        return Qt.CursorShape.ArrowCursor

    @guarded
    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        mask = self._edges_at(event.position().toPoint())
        gp = event.globalPosition().toPoint()
        if mask:
            self._resize_mask = mask
            self._resize_origin = (self._glass_global_rect(), gp)
        else:                                      # empty area / header: move the window
            self._drag = gp - self.frameGeometry().topLeft()
            self._dragging = False
        event.accept()

    @guarded
    def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802
        gp = event.globalPosition().toPoint()
        left = bool(event.buttons() & Qt.MouseButton.LeftButton)
        if left and self._resize_mask and self._resize_origin is not None:
            self._do_resize(gp)
            event.accept()
            return
        if left and self._drag is not None:
            if not self._dragging:
                if (gp - self.frameGeometry().topLeft() - self._drag).manhattanLength() < 4:
                    return
                self._dragging = True
                if self._anchor != "float":        # leaving the dock: keep size, become free
                    self._float_rect = self._glass_global_rect()
                    self._anchor = "float"
            self.move(gp - self._drag)
            event.accept()
            return
        self.setCursor(self._cursor_for(self._edges_at(event.position().toPoint())))
        super().mouseMoveEvent(event)

    def _do_resize(self, gp: "QPoint") -> None:
        assert self._resize_origin is not None
        r0, p0 = self._resize_origin
        d = gp - p0
        m = self._resize_mask
        left, top, right, bottom = r0.left(), r0.top(), r0.right(), r0.bottom()
        if m & _EDGE_L:
            left = min(left + d.x(), right - self.MIN_W + 1)
            left = max(left, right - self.MAX_W + 1)
        if m & _EDGE_R:
            right = max(right + d.x(), left + self.MIN_W - 1)
            right = min(right, left + self.MAX_W - 1)
        if m & _EDGE_T:
            top = min(top + d.y(), bottom - self.MIN_H + 1)
            top = max(top, bottom - self.MAX_H + 1)
        if m & _EDGE_B:
            bottom = max(bottom + d.y(), top + self.MIN_H - 1)
            bottom = min(bottom, top + self.MAX_H - 1)
        new = QRect(left, top, right - left + 1, bottom - top + 1)
        if self._anchor == "float":
            self._float_rect = new
        else:
            self._width = new.width()
            if self._anchor not in ("left", "right"):
                self._height = new.height()
        self._apply_geometry()

    @guarded
    def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            super().mouseReleaseEvent(event)
            return
        if self._resize_mask:
            self._resize_mask, self._resize_origin = 0, None
            if self._anchor == "float":
                self._float_rect = self._glass_global_rect()
            self._save_geometry()
            event.accept()
            return
        if self._drag is not None:
            dragged = self._dragging
            self._drag, self._dragging = None, False
            if dragged:
                self._finish_drag(event.globalPosition().toPoint())
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _finish_drag(self, cursor: "QPoint") -> None:
        """Dropped: snap to a screen's left/right edge when within SNAP_PX, else float here."""
        glass = self._glass_global_rect()
        screen = screen_for(cursor, self._screen_name)
        area = screen.availableGeometry() if screen is not None else glass
        if abs(glass.left() - area.left()) <= SNAP_PX:
            self.set_anchor("left", screen=screen)
        elif abs(area.right() - glass.right()) <= SNAP_PX:
            self.set_anchor("right", screen=screen)
        else:
            self._float_rect = glass
            self._anchor = "float"
            self._screen_name = screen.name() if screen is not None else ""
            self._apply_geometry()                 # clamps if dropped (mostly) off-screen
            self._save_geometry()
            self.anchorChanged.emit("float")
        self.update()

    @guarded
    def mouseDoubleClickEvent(self, event: Any) -> None:  # noqa: N802
        """Double-click on the header (not on a button) hides the window."""
        if event.button() == Qt.MouseButton.LeftButton:
            hdr = self.header.geometry()
            hdr.moveTopLeft(self.header.parentWidget().mapTo(self, hdr.topLeft()))
            if hdr.contains(event.position().toPoint()):
                self.requestHide.emit()
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    @guarded
    def contextMenuEvent(self, event: Any) -> None:  # noqa: N802
        self.requestContextMenu.emit(event.globalPos())
        event.accept()

    @guarded
    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.grip_hint.reposition()

    @guarded
    def closeEvent(self, event: Any) -> None:  # noqa: N802
        """Alt+F4 only hides: Ecoa keeps running in the tray."""
        self._save_geometry()
        event.ignore()
        self.requestHide.emit()

    @guarded
    def showEvent(self, event: Any) -> None:  # noqa: N802
        super().showEvent(event)
        if not self._backdrop_tried:
            self._backdrop_tried = True
            self._try_backdrop()
        self._apply_geometry()

    @guarded
    def hideEvent(self, event: Any) -> None:  # noqa: N802
        self._save_geometry()
        super().hideEvent(event)

    def _try_backdrop(self) -> None:
        """Real acrylic behind the glass - opt-in only (Settings toggle or ECOA_BACKDROP=1).

        Off by default: layered translucent windows with DWM acrylic can leave trails and
        flicker on some GPUs. The blur covers the whole window rectangle, so with a backdrop
        the painted shadow margin is dropped and the glass radius matches DWM's 8 px corners.
        """
        if not native_backdrop_wanted(self._backdrop_wanted):
            return
        th = current_theme()
        tint = th.rgba("surface")
        backend = enable_native_backdrop(self, th.is_dark, (tint[0], tint[1], tint[2], 90), enabled=True)
        if backend == "none":
            return
        log.info("ui: docked window backdrop = %s", backend)
        self.panel.backdrop_active = True
        self.panel.set_shadow_margin(0)
        self.panel.set_radius(8)
        self._apply_margins()
