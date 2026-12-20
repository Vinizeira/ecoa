"""
Friendly, non-error hint about NVIDIA acceleration (see :mod:`ecoa.infrastructure.gpu_setup`).

* ``"auto"``  - device is "auto", an NVIDIA GPU exists, the optional CUDA DLLs are not
  downloaded: Ecoa runs on the CPU on purpose. One info card per launch, at most
  :data:`MAX_AUTO_SHOWS` launches, and never again after "Não mostrar de novo".
* ``"cuda"``  - the user explicitly chose the GPU but the DLLs are missing: an actionable
  card (button straight to the download in Settings), not an error toast.

State lives in QSettings (``gpu_hint/never`` and ``gpu_hint/auto_shown``).
"""
from __future__ import annotations

from typing import Any

from ecoa.infrastructure import gpu_setup

from .ui_components import QT_AVAILABLE, guarded, require_qt

if QT_AVAILABLE:
    from PyQt6.QtCore import Qt, pyqtSignal
    from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget
else:  # pragma: no cover
    class QFrame:  # type: ignore[no-redef]
        pass

    def pyqtSignal(*_a: Any, **_k: Any) -> Any:  # type: ignore[no-redef]
        return None

KEY_NEVER = "gpu_hint/never"
KEY_AUTO_SHOWN = "gpu_hint/auto_shown"
MAX_AUTO_SHOWS = 3

AUTO_TITLE = "Sua placa NVIDIA pode deixar o Ecoa mais rápido"
AUTO_DETAIL = (f"Ative em Configurações › Avançado ({gpu_setup.CUDA_DOWNLOAD_ESTIMATE_LABEL}). "
               "Enquanto isso o Ecoa usa o processador, sem problema.")
CUDA_TITLE = "A aceleração NVIDIA ainda não está instalada"
CUDA_DETAIL = (f"Você escolheu usar a placa de vídeo. Baixe os componentes "
               f"({gpu_setup.CUDA_DOWNLOAD_ESTIMATE_LABEL}) em Configurações › Avançado; "
               "por enquanto o Ecoa usa o processador.")


def should_show(settings: Any, kind: str) -> bool:
    """Whether the hint of ``kind`` may appear now (does not record anything)."""
    if kind == "cuda":
        return True
    if kind != "auto":
        return False
    if bool(settings.value(KEY_NEVER, False, type=bool)):
        return False
    return int(settings.value(KEY_AUTO_SHOWN, 0, type=int) or 0) < MAX_AUTO_SHOWS


def mark_shown(settings: Any, kind: str) -> None:
    if kind == "auto":
        settings.setValue(KEY_AUTO_SHOWN, int(settings.value(KEY_AUTO_SHOWN, 0, type=int) or 0) + 1)
        settings.sync()


def mark_never(settings: Any) -> None:
    settings.setValue(KEY_NEVER, True)
    settings.sync()


def _button(text: str, variant: str, parent: "QWidget") -> "QPushButton":
    b = QPushButton(text, parent)
    b.setProperty("variant", variant)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    return b


class GpuHintNotice(QFrame):
    """Info card in the docked window; hidden until :meth:`show_hint`."""

    enableRequested = pyqtSignal()      # "Ativar aceleração" / "Baixar e ativar" -> open Settings
    dismissed = pyqtSignal()            # "Agora não"
    neverRequested = pyqtSignal()       # "Não mostrar de novo"

    def __init__(self, parent: "QWidget | None" = None) -> None:
        require_qt()
        super().__init__(parent)
        self.setProperty("role", "update")      # same card look as the update notice
        self.kind = ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(8)
        self.title = QLabel("", self)
        self.title.setProperty("role", "value")
        self.title.setWordWrap(True)
        self.detail = QLabel("", self)
        self.detail.setProperty("role", "description")
        self.detail.setWordWrap(True)
        self.btn_enable = _button("Ativar aceleração", "primary", self)
        self.btn_later = _button("Agora não", "ghost", self)
        self.btn_never = _button("Não mostrar de novo", "ghost", self)
        self.btn_enable.clicked.connect(lambda *_: self._enable())
        self.btn_later.clicked.connect(lambda *_: self._dismiss())
        self.btn_never.clicked.connect(lambda *_: self._never())
        # Two rows: all three PT-BR labels on one row need ~470 px and would widen the dock past its size.
        row = QHBoxLayout()
        row.setSpacing(8)
        for b in (self.btn_later, self.btn_never):
            row.addWidget(b)
        row.addStretch(1)
        lay.addWidget(self.title)
        lay.addWidget(self.detail)
        lay.addWidget(self.btn_enable, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addLayout(row)
        self.hide()

    @guarded
    def show_hint(self, kind: str) -> None:
        self.kind = kind
        if kind == "cuda":
            self.title.setText(CUDA_TITLE)
            self.detail.setText(CUDA_DETAIL)
            self.btn_enable.setText(f"Baixar e ativar ({gpu_setup.CUDA_DOWNLOAD_ESTIMATE_LABEL})")
            self.btn_never.hide()
        else:
            self.title.setText(AUTO_TITLE)
            self.detail.setText(AUTO_DETAIL)
            self.btn_enable.setText("Ativar aceleração")
            self.btn_never.show()
        self.show()

    def _enable(self) -> None:
        self.hide()
        self.enableRequested.emit()

    def _dismiss(self) -> None:
        self.hide()
        self.dismissed.emit()

    def _never(self) -> None:
        self.hide()
        self.neverRequested.emit()
