"""
Update notice + controller for the premium UI (see :mod:`ecoa.infrastructure.updater` for the network side).

* :class:`UpdateNotice`     - a non-blocking card in the docked window: "Nova versão X
  disponível" with "Baixar e instalar", "Ver novidades", "Agora não" and "Pular esta versão";
  then a progress bar while downloading, then "Instalar e reiniciar" once verified.
* :class:`UpdateController` - runs the check / download off the GUI thread and remembers
  the user's choices ("updates/auto_check", "updates/skipped_version") in QSettings.
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any, Callable

from ecoa import __version__
from ecoa.infrastructure import updater

from .ui_components import QT_AVAILABLE, guarded, require_qt

log = logging.getLogger(__name__)

if QT_AVAILABLE:
    from PyQt6.QtCore import QObject, QSettings, Qt, pyqtSignal
    from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout, QWidget
else:  # pragma: no cover
    class QObject:  # type: ignore[no-redef]
        pass

    class QFrame:  # type: ignore[no-redef]
        pass

    def pyqtSignal(*_a: Any, **_k: Any) -> Any:  # type: ignore[no-redef]
        return None

KEY_AUTO = "updates/auto_check"
KEY_SKIPPED = "updates/skipped_version"


def _button(text: str, variant: str, parent: "QWidget") -> "QPushButton":
    b = QPushButton(text, parent)
    b.setProperty("variant", variant)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    return b


class UpdateNotice(QFrame):
    """Card shown in the docked window when a newer Ecoa is available."""

    installRequested = pyqtSignal()      # "Baixar e instalar" / "Tentar de novo"
    notesRequested = pyqtSignal()        # "Ver novidades"
    dismissed = pyqtSignal()             # "Agora não" / "Depois"
    skipRequested = pyqtSignal()         # "Pular esta versão"
    restartRequested = pyqtSignal()      # "Instalar e reiniciar" (after download + verification)

    def __init__(self, parent: "QWidget | None" = None) -> None:
        require_qt()
        super().__init__(parent)
        self.setProperty("role", "update")
        self.state = "hidden"
        self.version = ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(8)
        self.title = QLabel("", self)
        self.title.setProperty("role", "value")
        self.title.setWordWrap(True)
        self.detail = QLabel("", self)
        self.detail.setProperty("role", "description")
        self.detail.setWordWrap(True)
        self.bar = QProgressBar(self)
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        self.btn_install = _button("Baixar e instalar", "primary", self)
        self.btn_notes = _button("Ver novidades", "ghost", self)
        self.btn_later = _button("Agora não", "ghost", self)
        self.btn_skip = _button("Pular esta versão", "ghost", self)
        self.btn_restart = _button("Instalar e reiniciar", "primary", self)
        self.btn_install.clicked.connect(lambda *_: self.installRequested.emit())
        self.btn_notes.clicked.connect(lambda *_: self.notesRequested.emit())
        self.btn_later.clicked.connect(lambda *_: self._dismiss())
        self.btn_skip.clicked.connect(lambda *_: self._skip())
        self.btn_restart.clicked.connect(lambda *_: self.restartRequested.emit())
        row1 = QHBoxLayout()
        row1.setSpacing(8)
        for b in (self.btn_install, self.btn_restart, self.btn_notes):
            row1.addWidget(b)
        row1.addStretch(1)
        row2 = QHBoxLayout()
        row2.setSpacing(8)
        row2.addWidget(self.btn_later)
        row2.addWidget(self.btn_skip)
        row2.addStretch(1)
        lay.addWidget(self.title)
        lay.addWidget(self.detail)
        lay.addWidget(self.bar)
        lay.addLayout(row1)
        lay.addLayout(row2)
        self.hide()

    # ------------------------------------------------------------------ states
    def _set(self, state: str, title: str, detail: str, buttons: tuple[QPushButton, ...],
             bar: bool = False) -> None:
        self.state = state
        self.title.setText(title)
        self.detail.setText(detail)
        self.detail.setVisible(bool(detail))
        self.bar.setVisible(bar)
        for b in (self.btn_install, self.btn_notes, self.btn_later, self.btn_skip, self.btn_restart):
            b.setVisible(b in buttons)
        self.show()

    @guarded
    def show_available(self, version: str) -> None:
        self.version = str(version)
        self.btn_install.setText("Baixar e instalar")
        self._set("available", f"Nova versão {self.version} disponível",
                  f"Você está usando a {__version__}.",
                  (self.btn_install, self.btn_notes, self.btn_later, self.btn_skip))

    @guarded
    def show_progress(self, fraction: float) -> None:
        if self.state != "downloading":
            self._set("downloading", f"Baixando a versão {self.version}…", "", (self.btn_notes,), bar=True)
        self.bar.setValue(int(max(0.0, min(1.0, float(fraction))) * 1000))
        self.detail.setText(f"{int(fraction * 100)}%")
        self.detail.show()

    @guarded
    def show_ready(self) -> None:
        self._set("ready", f"Versão {self.version} pronta para instalar",
                  "O download foi verificado. O Ecoa vai fechar, atualizar e abrir de novo sozinho.",
                  (self.btn_restart, self.btn_later))
        self.btn_later.setText("Depois")

    @guarded
    def show_error(self, message: str) -> None:
        self.btn_install.setText("Tentar de novo")
        self._set("error", "Não foi possível atualizar", str(message),
                  (self.btn_install, self.btn_notes, self.btn_later))

    def _dismiss(self) -> None:
        self.state = "hidden"
        self.btn_later.setText("Agora não")
        self.hide()
        self.dismissed.emit()

    def _skip(self) -> None:
        self.state = "hidden"
        self.hide()
        self.skipRequested.emit()


class UpdateController(QObject):
    """Check / download / install, off the GUI thread. Signals always reach the GUI thread."""

    available = pyqtSignal(object)        # updater.UpdateInfo
    upToDate = pyqtSignal(bool)           # manual
    checkFailed = pyqtSignal(str, bool)   # message, manual
    progress = pyqtSignal(float)
    downloaded = pyqtSignal(str)          # verified installer path
    failed = pyqtSignal(str)              # download / verification / launch error

    def __init__(self, settings: "QSettings", parent: "QObject | None" = None, *,
                 http: Any = None, current: str = __version__,
                 run_async: Callable[[Callable[[], None]], None] | None = None,
                 launcher: Callable[..., Any] | None = None) -> None:
        super().__init__(parent)
        self._settings = settings
        self._http = http
        self.current = current
        self._run = run_async or self._thread
        self._launcher = launcher
        self.info: updater.UpdateInfo | None = None
        self.installer: Path | None = None
        self.checking = False
        self.downloading = False

    @staticmethod
    def _thread(fn: Callable[[], None]) -> None:
        threading.Thread(target=fn, name="ecoa-update", daemon=True).start()

    # ------------------------------------------------------------------ prefs
    @property
    def auto_check(self) -> bool:
        return bool(self._settings.value(KEY_AUTO, True, type=bool))

    @auto_check.setter
    def auto_check(self, on: bool) -> None:
        self._settings.setValue(KEY_AUTO, bool(on))

    @property
    def skipped_version(self) -> str:
        return str(self._settings.value(KEY_SKIPPED, "") or "")

    def skip(self, version: str) -> None:
        self._settings.setValue(KEY_SKIPPED, str(version))
        self._settings.sync()

    # ------------------------------------------------------------------ actions
    def check(self, manual: bool = False) -> bool:
        """Start a check. Automatic checks respect "Pular esta versão"; manual ones do not."""
        if self.checking:
            return False
        self.checking = True
        skipped = "" if manual else self.skipped_version

        def work() -> None:
            try:
                info = updater.check_for_update(self.current, http=self._http, skipped=skipped,
                                                raise_errors=manual)
            except updater.UpdateError as exc:
                self.checking = False
                self.checkFailed.emit(str(exc), manual)
                return
            except Exception:  # noqa: BLE001 - never let a check crash anything
                log.exception("update check crashed")
                self.checking = False
                self.checkFailed.emit("Não foi possível verificar atualizações", manual)
                return
            self.checking = False
            if info is None:
                self.upToDate.emit(manual)
            elif self.downloading:            # keep the release being downloaded as the target
                return
            else:
                self.info = info
                self.available.emit(info)

        self._run(work)
        return True

    def install_version(self, info: "updater.UpdateInfo") -> bool:
        """Download a specific (possibly older) release through the normal verified flow."""
        if self.downloading:
            return False
        self.info, self.installer = info, None
        return self.download()

    def download(self) -> bool:
        info = self.info
        if info is None or self.downloading:
            return False
        self.downloading = True

        def work() -> None:
            try:
                path = updater.download_update(info, http=self._http,
                                               progress=lambda f: self.progress.emit(float(f)))
            except updater.UpdateError as exc:
                self.downloading = False
                self.failed.emit(str(exc))
                return
            except Exception:  # noqa: BLE001
                log.exception("update download crashed")
                self.downloading = False
                self.failed.emit("Não foi possível baixar a atualização")
                return
            self.downloading = False
            self.installer = path
            self.downloaded.emit(str(path))

        self._run(work)
        return True

    def install(self) -> bool:
        """Launch the verified installer. True when it started (the caller then quits Ecoa)."""
        if self.info is None or self.installer is None:
            return False
        try:
            kwargs = {"popen": self._launcher} if self._launcher is not None else {}
            updater.launch_installer(self.installer, self.info, **kwargs)
        except updater.UpdateError as exc:
            self.installer = None
            self.failed.emit(str(exc))
            return False
        except OSError:
            log.exception("could not start the installer")
            self.failed.emit("Não foi possível abrir o instalador")
            return False
        return True
