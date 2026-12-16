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

from ecoa.hotkeys import combo_labels

from .mascot import MascotView
from .ui_components import QT_AVAILABLE, guarded, require_qt

if QT_AVAILABLE:
    from PyQt6.QtCore import Qt, pyqtSignal
    from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget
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
    "loading": ("Carregando o modelo…", "Só um instante: a primeira vez pode demorar mais.", ""),
    "ready": ("Pronto quando você estiver", "Toque em começar e fale naturalmente — o texto aparece aqui.",
              "Começar a ouvir"),
    "ready_unloaded": ("Pronto quando você estiver",
                       "O modelo carrega assim que você começar a ouvir.", "Começar a ouvir"),
    "listening": ("Pode falar, eu tô ouvindo.", "Eu transcrevo tudo em tempo real, direto no seu computador.",
                  "Pausar"),
    "speaking": ("Pode falar, eu tô ouvindo.", "Eu transcrevo tudo em tempo real, direto no seu computador.",
                 "Pausar"),
    "processing": ("Transcrevendo…", "Quase lá.", ""),
    "error": ("Algo deu errado", "Verifique o microfone e tente de novo.", "Tentar de novo"),
}


class EmptyState(QWidget):
    """Mascot + title + help + keycaps + primary button (docked window, no history yet)."""

    requestToggleListen = pyqtSignal()

    def __init__(self, parent: "QWidget | None" = None, *, mascot_size: int = 112) -> None:
        require_qt()
        super().__init__(parent)
        self.setObjectName("EmptyState")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(12)
        lay.addStretch(1)
        self.mascot = MascotView(mascot_size, self)
        lay.addWidget(self.mascot, 0, Qt.AlignmentFlag.AlignHCenter)
        self.title = _role(QLabel("Pronto quando você estiver"), "display")
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title.setWordWrap(True)
        lay.addWidget(self.title)
        self.help = _role(QLabel(""), "muted")
        self.help.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.help.setWordWrap(True)
        lay.addWidget(self.help)
        lay.addSpacing(4)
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
        lay.addStretch(2)
        self._state = ""
        self.set_state("ready")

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
            title = f"Carregando o modelo…{pct}"
        if key == "error" and message:
            help_text = message
        self._state = key
        self.title.setText(title)
        self.help.setText(help_text)
        self.button.setText(button)
        self.button.setVisible(bool(button))
        self.keys.setVisible(key in ("ready", "listening", "speaking", "error"))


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
        lay.addWidget(self.keys)
        lay.addWidget(self.label)
        lay.addStretch(1)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    @guarded
    def set_shortcut(self, combo: str) -> None:
        self.keys.set_combo(combo)

    @guarded
    def set_state(self, key: str, *, model_ready: bool = True, progress: float | None = None) -> None:
        if key == "loading":
            pct = f" {int(max(0.0, min(1.0, progress)) * 100)}%" if progress is not None else ""
            self.label.setText(f"carregando{pct}…")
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
