"""Settings page "Sobre & atualizações": version, author, updates, past releases, links, paths.

Network happens only on the explicit buttons: "Verificar atualizações" (handled by the app via
``checkUpdatesRequested``) and "Mostrar versões anteriores" (one GitHub API call).
"""
from __future__ import annotations

import logging
import threading
from typing import Any, Callable

from ecoa import __version__
from ecoa.infrastructure import updater
from ecoa.infrastructure.paths import APP_DIR

from .theme import resource_path
from .settings_dialog import ToggleSwitch
from .ui_components import QT_AVAILABLE, require_qt

log = logging.getLogger(__name__)

if QT_AVAILABLE:
    from PyQt6.QtCore import Qt, QUrl, pyqtSignal
    from PyQt6.QtGui import QDesktopServices, QPixmap
    from PyQt6.QtWidgets import (
        QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
    )
else:  # pragma: no cover
    class QWidget:  # type: ignore[no-redef]
        pass

    def pyqtSignal(*_a: Any, **_k: Any) -> Any:  # type: ignore[no-redef]
        return None

SOURCE_URL = f"https://github.com/{updater.REPO}"
AUTHOR_URL = "https://github.com/Vinizeira"
LICENSE_URL = f"{SOURCE_URL}/blob/develop/LICENSE"
PRIVACY_URL = f"{SOURCE_URL}/blob/develop/README.md#-privacy"
CONTRIBUTE_URL = f"{SOURCE_URL}/blob/develop/README.md"
LICENSE_NAME = "GNU GPL v3"


def open_url(url: str) -> bool:
    """Open ``url`` in the browser, only when it is HTTPS on an allowed host."""
    if not updater.is_allowed_url(url):
        log.warning("blocked URL: %s", url)
        return False
    return QDesktopServices.openUrl(QUrl(url))


def open_folder(path: Any) -> None:
    path.mkdir(parents=True, exist_ok=True)
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


def _role(w: "QWidget", role: str) -> "QWidget":
    w.setProperty("role", role)
    return w


def _button(text: str, on_click: Callable[[], Any], variant: str = "ghost") -> "QPushButton":
    b = QPushButton(text)
    b.setProperty("variant", variant)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.clicked.connect(lambda *_: on_click())
    return b


def _divider() -> "QFrame":
    f = _role(QFrame(), "separator")
    f.setFixedHeight(1)
    return f


class _SectionHeader(QPushButton):
    """A button that sizes itself from the layout of its title/description labels."""

    def sizeHint(self) -> Any:
        lay = self.layout()
        return lay.sizeHint() if lay is not None else super().sizeHint()

    def minimumSizeHint(self) -> Any:
        return self.sizeHint()


class CollapsibleSection(QWidget):
    """Chevron + title + one-line description; click the header to show / hide ``content``."""

    def __init__(self, title: str, description: str, content: "QWidget",
                 expanded: bool = True, parent: "QWidget | None" = None) -> None:
        require_qt()
        super().__init__(parent)
        self._title = title
        self.content = content
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.header = _role(_SectionHeader(), "section-header")
        self.header.setFlat(True)
        self.header.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.header.setCursor(Qt.CursorShape.PointingHandCursor)
        self.header.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.header.setCheckable(True)
        self.header.setAccessibleName(title)
        head = QVBoxLayout(self.header)
        head.setContentsMargins(0, 4, 0, 4)
        head.setSpacing(2)
        self._label = _role(QLabel(), "value")
        self._label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        desc = _role(QLabel(description), "description")
        desc.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        desc.setWordWrap(True)
        head.addWidget(self._label)
        head.addWidget(desc)
        lay.addWidget(self.header)
        lay.addWidget(content)
        self.header.toggled.connect(self.set_expanded)
        self.header.setChecked(expanded)
        self.set_expanded(expanded)

    def set_expanded(self, on: bool) -> None:
        self.content.setVisible(bool(on))
        self._label.setText(f"{'▾' if on else '▸'}  {self._title}")

    def is_expanded(self) -> bool:
        return self.content.isVisible() or self.header.isChecked()


class AboutPage(QWidget):
    """The page widget. ``auto_update`` is read by the dialog's ``values()``."""

    checkUpdatesRequested = pyqtSignal()
    installVersionRequested = pyqtSignal(object)      # updater.UpdateInfo
    _versionsLoaded = pyqtSignal(object, str)         # list[UpdateInfo], error

    def __init__(self, values: dict[str, Any], parent: "QWidget | None" = None, *,
                 run_async: Callable[[Callable[[], None]], None] | None = None) -> None:
        require_qt()
        super().__init__(parent)
        self.setObjectName("SettingsPage")
        self._run = run_async or (lambda fn: threading.Thread(target=fn, daemon=True).start())
        self._loading = False
        self._versionsLoaded.connect(self._on_versions)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 12, 0)
        lay.setSpacing(14)
        lay.addWidget(_role(QLabel("Sobre & atualizações"), "title"))
        sub = _role(QLabel("Versão, novidades, atualizações e links do projeto."), "description")
        lay.addWidget(sub)
        sections = [
            ("Versão", "Versão instalada e novidades.", self._build_version(), True),
            ("Feito por", "Quem mantém o Ecoa.", self._build_author(), True),
            ("Atualizações", "Procure e instale versões novas.", self._build_updates(values), True),
            ("Versões anteriores", "Instale uma versão mais antiga, se precisar.",
             self._build_previous(), False),
            ("Contribuir", "Ajude a melhorar o Ecoa.", self._build_contribute(), False),
            ("Informações", "Licença, privacidade e pastas locais.", self._build_info(), False),
        ]
        self.sections: dict[str, CollapsibleSection] = {}
        for title, desc, content, expanded in sections:
            lay.addWidget(_divider())
            self.sections[title] = CollapsibleSection(title, desc, content, expanded)
            lay.addWidget(self.sections[title])
        lay.addStretch(1)

    # ------------------------------------------------------------------ sections
    def _build_version(self) -> "QWidget":
        card = _role(QFrame(), "card")
        row = QHBoxLayout(card)
        row.setContentsMargins(14, 12, 14, 12)
        row.setSpacing(12)
        icon = QLabel()
        pix = QPixmap(str(resource_path("ecoa", "ui", "assets", "ecoa-icon.png")))
        if not pix.isNull():
            icon.setPixmap(pix.scaled(44, 44, Qt.AspectRatioMode.KeepAspectRatio,
                                      Qt.TransformationMode.SmoothTransformation))
        row.addWidget(icon)
        names = QVBoxLayout()
        names.setSpacing(0)
        names.addWidget(_role(QLabel("Ecoa"), "value"))
        names.addWidget(_role(QLabel(updater.REPO), "description"))
        row.addLayout(names)
        row.addStretch(1)
        self.version_label = _role(QLabel(__version__), "value")
        row.addWidget(self.version_label)
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        v.addWidget(card)
        self.btn_notes = _button("Novidades",
                                 lambda: open_url(f"{updater.RELEASES_URL}/tag/v{__version__}"))
        v.addWidget(self.btn_notes, 0, Qt.AlignmentFlag.AlignLeft)
        return box

    def _build_author(self) -> "QWidget":
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(_role(QLabel("Vinizeira"), "value"))
        row.addStretch(1)
        self.btn_github = _button("GitHub", lambda: open_url(AUTHOR_URL))
        row.addWidget(self.btn_github)
        return box

    def _build_updates(self, values: dict[str, Any]) -> "QWidget":
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        row = QHBoxLayout()
        row.addWidget(QLabel("Verificar atualizações ao abrir"), 1)
        self.auto_update = ToggleSwitch(bool(values.get("auto_update_check", True)))
        self.auto_update.setAccessibleName("Verificar atualizações ao abrir")
        row.addWidget(self.auto_update)
        v.addLayout(row)
        hint = _role(QLabel("Ao abrir, o Ecoa pergunta ao GitHub qual é a versão mais nova. "
                            "Só a versão é consultada; nada sobre você ou o que você dita é "
                            "enviado. Nada é baixado sem você pedir."), "description")
        hint.setWordWrap(True)
        v.addWidget(hint)
        self.btn_check_updates = _button("Verificar atualizações",
                                         self.checkUpdatesRequested.emit)
        v.addWidget(self.btn_check_updates, 0, Qt.AlignmentFlag.AlignLeft)
        return box

    def _build_previous(self) -> "QWidget":
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        row = QHBoxLayout()
        self.btn_versions = _button("Mostrar versões anteriores", self.load_versions)
        row.addWidget(self.btn_versions)
        row.addWidget(_button("Todas as versões no GitHub",
                              lambda: open_url(updater.RELEASES_URL)))
        row.addStretch(1)
        v.addLayout(row)
        self.versions_status = _role(QLabel(""), "description")
        self.versions_status.setWordWrap(True)
        self.versions_status.hide()
        v.addWidget(self.versions_status)
        self.versions_box = QVBoxLayout()
        self.versions_box.setSpacing(6)
        v.addLayout(self.versions_box)
        return box

    def _build_contribute(self) -> "QWidget":
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        for text, url in (("Relatar um bug", f"{SOURCE_URL}/issues/new"),
                          ("Sugerir um recurso", f"{SOURCE_URL}/issues/new?labels=enhancement"),
                          ("Abrir um pull request", f"{SOURCE_URL}/pulls"),
                          ("Guia de contribuição", CONTRIBUTE_URL)):
            row.addWidget(_button(text, lambda u=url: open_url(u)))
        row.addStretch(1)
        return box

    def _build_info(self) -> "QWidget":
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        for label, value, text, action in (
            ("Licença", LICENSE_NAME, "Ver", lambda: open_url(LICENSE_URL)),
            ("Privacidade", "Tudo roda no seu PC", "Ver", lambda: open_url(PRIVACY_URL)),
            ("Código-fonte", f"github.com/{updater.REPO}", "Abrir", lambda: open_url(SOURCE_URL)),
            ("Pasta de dados", str(APP_DIR), "Abrir pasta", lambda: open_folder(APP_DIR)),
            ("Logs", str(APP_DIR / "ecoa.log"), "Abrir pasta", lambda: open_folder(APP_DIR)),
        ):
            row = QHBoxLayout()
            col = QVBoxLayout()
            col.setSpacing(0)
            col.addWidget(QLabel(label))
            d = _role(QLabel(value), "description")
            d.setWordWrap(True)
            col.addWidget(d)
            row.addLayout(col, 1)
            row.addWidget(_button(text, action))
            v.addLayout(row)
        return box

    # ------------------------------------------------------------------ previous versions
    def load_versions(self) -> None:
        if self._loading:
            return
        self._loading = True
        self.btn_versions.setEnabled(False)
        self._status("Carregando versões…")

        def work() -> None:
            try:
                self._versionsLoaded.emit(updater.list_releases(), "")
            except updater.UpdateError as exc:
                self._versionsLoaded.emit([], str(exc))
            except Exception:  # noqa: BLE001 - never crash the dialog
                log.exception("release list crashed")
                self._versionsLoaded.emit([], "Não foi possível carregar as versões")

        self._run(work)

    def _status(self, text: str) -> None:
        self.versions_status.setText(text)
        self.versions_status.setVisible(bool(text))

    def _on_versions(self, infos: Any, error: str) -> None:
        self._loading = False
        self.btn_versions.setEnabled(True)
        self.btn_versions.setText("Atualizar lista")
        while self.versions_box.count():
            item = self.versions_box.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self._status(error or ("" if infos else "Nenhuma versão encontrada."))
        for info in infos:
            row = QHBoxLayout()
            tag = info.version + ("  (instalada)" if info.version == __version__ else "")
            row.addWidget(QLabel(tag), 1)
            row.addWidget(_button("Novidades", lambda u=info.page_url: open_url(u)))
            if info.version != __version__:
                row.addWidget(_button("Baixar e instalar",
                                      lambda i=info: self.installVersionRequested.emit(i),
                                      "primary"))
            holder = QWidget()
            holder.setLayout(row)
            row.setContentsMargins(0, 0, 0, 0)
            self.versions_box.addWidget(holder)
