"""
Empty state of the Ecoa windows.

* :class:`KeycapChip`   - one key drawn as a physical keycap ("Ctrl", "Alt", "L"). The
  chip is a QLabel styled by ``QLabel[role="keycap"]`` in styles.qss, so it follows the
  theme and keeps WCAG AA contrast.
* :class:`KeycapRow`    - a shortcut as chips separated by "+": ``Ctrl + Alt + L``.
* :class:`EmptyState`   - mascot + title + one muted help line + shortcut keycaps +
  primary "Começar a ouvir" button. Shown in the docked window while there is no history;
  its copy follows the app state (loading / paused / listening / error).
* :class:`CompactHint`  - the same idea squeezed into the Focus pill: only keycap chips
  and one or two words, never a sentence.
"""
from __future__ import annotations

from typing import Any

from ecoa.infrastructure.hotkeys import combo_labels

from .mascot import MascotView
from .theme import current_theme
from .ui_components import QT_AVAILABLE, ProgressStrip, WrapScrollText, guarded, qcolor, require_qt, subscribe_weak

if QT_AVAILABLE:
    from PyQt6.QtCore import QPointF, Qt, pyqtSignal
    from PyQt6.QtGui import QIcon, QPainter, QPixmap
    from PyQt6.QtWidgets import QBoxLayout, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget
else:  # pragma: no cover
    class QWidget:  # type: ignore[no-redef]
        pass

    class QLabel(QWidget):  # type: ignore[no-redef]
        pass

    def pyqtSignal(*_a: Any, **_k: Any) -> Any:  # type: ignore[no-redef]
        return None


def _role(widget: "QWidget", role: str, **props: str) -> "QWidget":
    widget.setProperty("role", role)
    for k, v in props.items():
        widget.setProperty(k, v)
    return widget


class KeycapChip(QLabel):
    """A single key rendered as a keycap."""

    def __init__(self, text: str, parent: "QWidget | None" = None, *, compact: bool = False) -> None:
        require_qt()
        super().__init__(text, parent)
        _role(self, "keycap", size="compact" if compact else "normal")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(f"Tecla {text}")


class KeycapRow(QWidget):
    """``Ctrl + Alt + L`` as chips; rebuilt with :meth:`set_combo`."""

    def __init__(self, combo: str = "", parent: "QWidget | None" = None, *, compact: bool = False) -> None:
        require_qt()
        super().__init__(parent)
        self._compact = compact
        self._lay = QHBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(4)
        self._combo = ""
        self.set_combo(combo)

    @property
    def combo(self) -> str:
        return self._combo

    def labels(self) -> list[str]:
        return [self._lay.itemAt(i).widget().text() for i in range(self._lay.count())
                if isinstance(self._lay.itemAt(i).widget(), KeycapChip)]

    def set_combo(self, combo: str) -> None:
        if combo == self._combo and self._lay.count():
            return
        self._combo = combo
        while self._lay.count():
            item = self._lay.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self._lay.addStretch(1)
        keys = combo_labels(combo)
        for i, key in enumerate(keys):
            if i:
                self._lay.addWidget(_role(QLabel("+"), "muted"))
            self._lay.addWidget(KeycapChip(key, self, compact=self._compact))
        self._lay.addStretch(1)


# --------------------------------------------------------------------------- copy per state
#: key -> (title, help line, button text or "" for none)
_COPY: dict[str, tuple[str, str, str]] = {
    "loading": ("Preparando o Eco", "Só um instante: a primeira vez pode demorar mais.", ""),
    "ready": ("Pronto quando você estiver", "Aperte o atalho e fale. O texto aparece aqui.",
              "Começar a ouvir"),
    "ready_unloaded": ("Pronto quando você estiver",
                       "O modelo carrega assim que você começar a ouvir.", "Começar a ouvir"),
    "listening": ("Pode falar, eu tô ouvindo.", "Eu transcrevo tudo em tempo real, direto no seu computador.",
                  "Pausar"),
    "speaking": ("Pode falar, eu tô ouvindo.", "Eu transcrevo tudo em tempo real, direto no seu computador.",
                 "Pausar"),
    "processing": ("Transcrevendo…", "Quase lá.", ""),
    "error": ("Algo deu errado", "", "Tentar de novo"),
    "error_mic": ("Não achei seu microfone",
                  "Confira se ele está conectado e liberado nas configurações de privacidade do Windows.",
                  "Tentar de novo"),
}
_MIC_ERROR_HINT = "microfone"   # the orchestrator's audio errors all name the microphone


class EmptyState(QWidget):
    """Mascot + title + help + keycaps + primary button (docked window, no history yet)."""

    requestToggleListen = pyqtSignal()
    requestPickMic = pyqtSignal()

    def __init__(self, parent: "QWidget | None" = None, *, mascot_size: int = 112) -> None:
        require_qt()
        super().__init__(parent)
        self.setObjectName("EmptyState")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(12)
        lay.addStretch(1)
        self.mascot = MascotView(mascot_size, self, idle_pose="hanging", interactive=True)
        lay.addWidget(self.mascot, 0, Qt.AlignmentFlag.AlignHCenter)
        self.title = _role(QLabel("Pronto quando você estiver"), "display")
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title.setWordWrap(True)
        lay.addWidget(self.title)
        self.help_scroll = WrapScrollText(self, 0)   # a long error message scrolls instead of growing
        self.help = _role(self.help_scroll.label, "muted")
        self.help.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        lay.addWidget(self.help_scroll)
        self.progress = ProgressStrip(self)
        self.progress.setFixedWidth(220)
        self.progress.hide()
        lay.addWidget(self.progress, 0, Qt.AlignmentFlag.AlignHCenter)
        self.keys = KeycapRow("<ctrl>+<alt>+l", self)
        lay.addWidget(self.keys)
        lay.addSpacing(4)
        self.button = QPushButton("Começar a ouvir")
        self.button.setProperty("variant", "primary")
        self.button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.button.setMinimumHeight(40)
        self.button.setMinimumWidth(184)
        self.button.clicked.connect(lambda *_: self.requestToggleListen.emit())
        lay.addWidget(self.button, 0, Qt.AlignmentFlag.AlignHCenter)
        self.button_mic = QPushButton("Escolher microfone")
        self.button_mic.setProperty("variant", "ghost")
        self.button_mic.setCursor(Qt.CursorShape.PointingHandCursor)
        self.button_mic.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.button_mic.clicked.connect(lambda *_: self.requestPickMic.emit())
        self.button_mic.hide()
        lay.addWidget(self.button_mic, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.addStretch(2)
        self._state = ""
        self._refresh_rec_icon()
        subscribe_weak(self._on_theme)
        self.set_state("ready")

    def _on_theme(self, _t: Any) -> None:
        self._refresh_rec_icon()

    def _refresh_rec_icon(self) -> None:
        """The record dot in the primary button (same colour as its label, so it always contrasts)."""
        pm = QPixmap(24, 24)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(qcolor(current_theme().rgba("on_primary")))
        p.drawEllipse(QPointF(12, 12), 6, 6)
        p.end()
        self._rec_icon = QIcon(pm)
        if self._state in ("ready", "ready_unloaded"):
            self.button.setIcon(self._rec_icon)

    @guarded
    def set_shortcut(self, combo: str) -> None:
        self.keys.set_combo(combo)

    @guarded
    def set_state(self, key: str, *, model_ready: bool = True, message: str = "",
                  progress: float | None = None) -> None:
        """Adapt the copy to the app state (``loading`` / ``ready`` / ``listening`` / ``error`` ...)."""
        copy_key = "ready_unloaded" if (key == "ready" and not model_ready) else key
        title, help_text, button = _COPY.get(copy_key, _COPY["ready"])
        if key == "loading":
            pct = f" ({int(max(0.0, min(1.0, progress)) * 100)}%)" if progress is not None else ""
            title = f"{title}{pct}"
        if key == "error" and _MIC_ERROR_HINT in message.lower():
            title, help_text, button = _COPY["error_mic"]
        elif key == "error":
            help_text = message or "Verifique o microfone e tente de novo."     # shown once, here
        self._state = key
        self.title.setText(title)
        self.help_scroll.set_message(help_text)
        self.help_scroll.setVisible(bool(help_text))
        self.button.setText(button)
        self.button.setVisible(bool(button))
        listening = key in ("listening", "speaking")
        ready = key == "ready"
        # CTA: primary + rec dot to start; neutral "Pausar" while listening; plain retry on error.
        self.button.setProperty("variant", "neutral" if listening else "primary")
        self.button.setIcon(self._rec_icon if ready else QIcon())
        st = self.button.style()
        st.unpolish(self.button)
        st.polish(self.button)
        self.button_mic.setVisible(key == "error")        # microphone problems: jump to the picker
        self.keys.setVisible(ready)                       # no keycaps while listening / error / loading
        loading = key == "loading"
        self.progress.setVisible(loading)
        self.progress.set_value(progress if loading else 0.0)
        self.mascot.apply_app_state(key)
        self.mascot.set_standby(ready and not model_ready)
        self._fit_mascot()

    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._fit_mascot()

    def _fit_mascot(self) -> None:
        # While the error shows the window does not grow: the mascot leaves if there is no room for it.
        self.mascot.show()
        if self._state == "error":
            self.mascot.setVisible(self.layout().totalSizeHint().height() <= self.height())


class CompactHint(QWidget):
    """Pill-sized hint: keycap chips and one or two words (never a sentence)."""

    def __init__(self, parent: "QWidget | None" = None) -> None:
        require_qt()
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        self.keys = KeycapRow("<ctrl>+<alt>+l", self, compact=True)
        self.label = _role(QLabel("para ouvir"), "muted")
        self.progress = ProgressStrip(self)
        self.progress.setFixedWidth(72)
        self.progress.hide()
        lay.addWidget(self.keys)
        lay.addWidget(self.progress)
        lay.addWidget(self.label)
        lay.addStretch(1)
        self._lay = lay
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    @guarded
    def set_stacked(self, stacked: bool) -> None:
        """Keycaps above the words, centred: the side (vertical) pill is too narrow for one row."""
        lay = self._lay
        lay.setDirection(QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight)
        lay.setSpacing(4 if stacked else 8)
        centre = Qt.AlignmentFlag.AlignHCenter if stacked else Qt.AlignmentFlag(0)
        for w in (self.keys, self.progress, self.label):
            lay.setAlignment(w, centre)
        lay.setStretch(lay.count() - 1, 0 if stacked else 1)

    @guarded
    def set_shortcut(self, combo: str) -> None:
        self.keys.set_combo(combo)

    @guarded
    def set_state(self, key: str, *, model_ready: bool = True, progress: float | None = None) -> None:
        self.progress.setVisible(key == "loading")
        if key == "loading":
            self.progress.set_value(progress)
            pct = f" {int(max(0.0, min(1.0, progress)) * 100)}%" if progress is not None else ""
            self.label.setText(f"carregando{pct}")
            self.keys.setVisible(False)
        elif key == "error":
            self.label.setText("erro")
            self.keys.setVisible(False)
        elif key in ("listening", "speaking"):
            self.label.setText("pode falar…")
            self.keys.setVisible(False)
        elif key == "processing":
            self.label.setText("transcrevendo…")
            self.keys.setVisible(False)
        else:
            self.label.setText("para ouvir")
            self.keys.setVisible(True)
