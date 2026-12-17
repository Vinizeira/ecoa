"""
Settings dialog (side-navigation layout) and the NVIDIA acceleration installer.

Sections (left navigation): Aparência · Modelos de voz · Microfone · Palavras · Limpeza ·
Atalhos · Avançado (the middle four live in :mod:`ecoa.ui.settings_sections`).

Extending it (hook points for later tasks - speech-model catalogue, microphone picker,
filler words / vocabulary, AI cleanup):

* ``dialog.add_page(key, title, widget)`` appends a section to the navigation;
* ``dialog.add_values_provider(fn)`` makes ``fn() -> dict`` part of :meth:`values`;
* ``dialog.add_validator(fn)`` registers ``fn() -> str | None`` (an error blocks "Salvar").

Signals: ``previewChanged(dict)`` (live preview of opacity/theme/accent, re-emitted with the
original values on cancel) and ``saved(dict)`` (every value, see :meth:`values`).

:class:`GpuInstaller` downloads the CUDA runtime on a worker thread (never blocks the UI) and
outlives the dialog, so closing Settings does not cancel an ongoing download.
"""
from __future__ import annotations

import logging
import threading
from typing import Any, Callable

from ecoa.infrastructure import gpu_setup
from ecoa.infrastructure.hotkeys import validate_combo

from .hotkey_edit import HotkeyField
from .theme import ALT_ACCENT, DEFAULT_ACCENT, MOTION, current_theme, hex_to_rgba, mix, to_hex
from .ui_components import (
    QT_AVAILABLE,
    GlassPanel,
    IconButton,
    ProgressStrip,
    apply_drop_shadow,
    guarded,
    qcolor,
    require_qt,
    subscribe_weak,
)

log = logging.getLogger(__name__)

if QT_AVAILABLE:
    from PyQt6.QtCore import QEasingCurve, QObject, QPoint, QRectF, Qt, QTimer, QVariantAnimation, pyqtSignal
    from PyQt6.QtGui import QColor, QGuiApplication, QPainter
    from PyQt6.QtWidgets import (
        QAbstractButton,
        QButtonGroup,
        QColorDialog,
        QComboBox,
        QDialog,
        QFrame,
        QHBoxLayout,
        QLabel,
        QProgressBar,
        QPushButton,
        QScrollArea,
        QSlider,
        QStackedWidget,
        QVBoxLayout,
        QWidget,
    )
else:  # pragma: no cover
    class QObject:  # type: ignore[no-redef]
        pass

    class QWidget:  # type: ignore[no-redef]
        pass

    class QDialog(QWidget):  # type: ignore[no-redef]
        pass

    class QAbstractButton(QWidget):  # type: ignore[no-redef]
        pass

    def pyqtSignal(*_a: Any, **_k: Any) -> Any:  # type: ignore[no-redef]
        return None


IDLE_UNLOAD_CHOICES: list[tuple[int, str]] = [(5, "5 minutos"), (15, "15 minutos"),
                                              (30, "30 minutos"), (0, "Sempre")]

ISLAND_POSITIONS: tuple[tuple[str, str], ...] = (
    ("top", "Em cima"),
    ("bottom", "Embaixo"),
    ("left", "Lateral esquerda (vertical)"),
    ("right", "Lateral direita (vertical)"),
)

ACCENT_SWATCHES = [DEFAULT_ACCENT, ALT_ACCENT, "#34D399", "#F59E0B", "#F472B6"]

HOTKEY_FIELDS: list[tuple[str, str, str]] = [
    # key in HotkeyConfig, label, default
    ("toggle_visibility", "Mostrar / ocultar o Ecoa", "<ctrl>+<alt>+e"),
    ("toggle_listen", "Começar / pausar a ouvir", "<ctrl>+<alt>+l"),
    ("push_to_talk", "Segurar para falar", "<ctrl>+<alt>+<space>"),
    ("toggle_mode", "Alternar modo (overlay ↔ digitação)", "<ctrl>+<alt>+m"),
]


def _role(widget: "QWidget", role: str, **props: str) -> "QWidget":
    widget.setProperty("role", role)
    for k, v in props.items():
        widget.setProperty(k, v)
    return widget


# =========================================================================== ToggleSwitch
class ToggleSwitch(QAbstractButton):
    """36x20 on/off switch (painted; the knob glides in 160 ms)."""

    def __init__(self, checked: bool = False, parent: "QWidget | None" = None) -> None:
        require_qt()
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(bool(checked))
        self.setFixedSize(40, 24)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pos = 1.0 if checked else 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(MOTION["fast"])
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim)
        self.toggled.connect(self._on_toggled)
        subscribe_weak(self._on_theme)

    def _on_toggled(self, on: bool) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(1.0 if on else 0.0)
        self._anim.start()

    @guarded
    def _on_anim(self, v: Any) -> None:
        self._pos = float(v)
        self.update()

    def _on_theme(self, _t: Any) -> None:
        self.update()

    @guarded
    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        th = current_theme()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 3, -1, -3)
        track_off = th.rgba("input_border")
        track_on = th.rgba("accent")
        p.setPen(qcolor(th.rgba("input_border")))
        p.setBrush(qcolor(mix(track_off, track_on, self._pos)))
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        d = r.height() - 4
        x = r.left() + 2 + (r.width() - d - 4) * self._pos
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(qcolor(th.rgba("on_accent") if self._pos > 0.5 else th.rgba("text")))
        p.drawEllipse(QRectF(x, r.top() + 2, d, d))
        if self.hasFocus():
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(qcolor(th.rgba("accent")))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 1.5, -0.5, -1.5), 10, 10)
        p.end()


# =========================================================================== GpuInstaller
class GpuInstaller(QObject):
    """Downloads the NVIDIA CUDA runtime in a worker thread; signals reach the GUI thread."""

    progress = pyqtSignal(float, str)
    finished = pyqtSignal(str)               # "" on success, else a user-facing error

    def __init__(self, parent: "QObject | None" = None) -> None:
        super().__init__(parent)
        self.running = False
        self.last_error = ""
        self.last_fraction = 0.0
        self.last_message = ""

    @staticmethod
    def available() -> bool:
        return gpu_setup.has_nvidia_gpu()

    @staticmethod
    def installed() -> bool:
        return gpu_setup.cuda_installed()

    def start(self) -> bool:
        if self.running:
            return False
        self.running = True
        self.last_error = ""
        self.last_fraction = 0.0
        self.last_message = "Preparando…"
        threading.Thread(target=self._work, name="gpu-download", daemon=True).start()
        return True

    def _work(self) -> None:
        try:
            gpu_setup.download_cuda(self._report)
            err = ""
        except Exception as exc:  # noqa: BLE001 - any failure is shown to the user
            log.exception("GPU download failed")
            err = str(exc) or exc.__class__.__name__
        self.running = False
        self.last_error = err
        self.finished.emit(err)

    def _report(self, fraction: float, message: str) -> None:
        self.last_fraction, self.last_message = float(fraction), message
        self.progress.emit(float(fraction), message)


# =========================================================================== SettingsDialog
class SettingsDialog(QDialog):
    """Modal glass settings dialog with a section list on the left."""

    previewChanged = pyqtSignal(object)
    saved = pyqtSignal(object)
    checkUpdatesRequested = pyqtSignal()
    hotkeyRecording = pyqtSignal(bool)        # a shortcut field started / stopped recording

    WIDTH = 720
    HEIGHT = 560

    def __init__(self, values: dict[str, Any], parent: "QWidget | None" = None, *,
                 gpu: "GpuInstaller | None" = None, has_gpu: bool | None = None,
                 models: Any = None, active_model: str = "") -> None:
        require_qt()
        super().__init__(parent)
        self._orig = dict(values)
        self._accent = str(values.get("accent") or DEFAULT_ACCENT)
        self._gpu = gpu
        self._models = models                    # ModelDownloadManager (outlives the dialog)
        self._active_model = active_model
        self._has_gpu = gpu_setup.has_nvidia_gpu() if has_gpu is None else bool(has_gpu)
        self._drag: QPoint | None = None
        self._providers: list[Callable[[], dict[str, Any]]] = []
        self._validators: list[Callable[[], str | None]] = []
        self._pages: dict[str, tuple[QPushButton, QWidget]] = {}
        self.setObjectName("SettingsDialog")
        self.setWindowTitle("Configurações do Ecoa")
        self.setModal(True)
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint
                            | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 24, 24, 32)       # room for the drop shadow
        self.panel = GlassPanel(self, radius=20, shadow_margin=0)
        apply_drop_shadow(self.panel, blur=40, dy=12)  # static content: a real shadow effect is fine
        outer.addWidget(self.panel)
        self._build(values)
        self.setFixedSize(self.WIDTH + 48, self.HEIGHT + 56)

    # ------------------------------------------------------------------ frame
    def _build(self, values: dict[str, Any]) -> None:
        root = QVBoxLayout(self.panel)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(16)

        head = QHBoxLayout()
        head.addWidget(_role(QLabel("Configurações"), "title"))
        head.addStretch(1)
        close = IconButton("close", "Fechar (Esc)", self.panel)
        close.clicked.connect(lambda *_: self.reject())
        head.addWidget(close)
        root.addLayout(head)

        body = QHBoxLayout()
        body.setSpacing(24)
        self._nav = QVBoxLayout()
        self._nav.setSpacing(4)
        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        nav_box = QWidget()
        nav_box.setFixedWidth(168)
        nav_box.setLayout(self._nav)
        self._nav.setContentsMargins(0, 0, 0, 0)
        self._nav.addStretch(1)
        body.addWidget(nav_box)
        self._stack = QStackedWidget()
        body.addWidget(self._stack, 1)
        root.addLayout(body, 1)

        self.error_label = _role(QLabel(""), "error")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        root.addWidget(self.error_label)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        foot.addStretch(1)
        cancel = QPushButton("Cancelar")
        cancel.setProperty("variant", "ghost")
        cancel.clicked.connect(lambda *_: self.reject())
        self.btn_save = QPushButton("Salvar")
        self.btn_save.setProperty("variant", "primary")
        self.btn_save.setDefault(True)
        self.btn_save.setAutoDefault(True)
        self.btn_save.clicked.connect(lambda *_: self._save())
        foot.addWidget(cancel)
        foot.addWidget(self.btn_save)
        root.addLayout(foot)

        from .settings_sections import CleanupPage, MicrophonePage, ModelsPage, WordsPage

        self.models_page = ModelsPage(values, self._models, self._active_model)
        self.mic_page = MicrophonePage(values)
        self.words_page = WordsPage(values)
        self.cleanup_page = CleanupPage(values)
        self.add_page("appearance", "Aparência", self._page_appearance(values))
        self.add_page("models", "Modelos de voz", self.models_page)
        self.add_page("microphone", "Microfone", self.mic_page)
        self.add_page("words", "Palavras", self.words_page)
        self.add_page("cleanup", "Limpeza", self.cleanup_page)
        self.add_page("shortcuts", "Atalhos", self._page_shortcuts(values))
        self.add_page("advanced", "Avançado", self._page_performance(values))
        self.use_gpu.toggled.connect(self.models_page.set_use_gpu)
        for page in (self.models_page, self.mic_page, self.words_page, self.cleanup_page):
            self.add_values_provider(page.values)
        self.add_validator(self.cleanup_page.validate)
        self.cleanup_page.enabled.toggled.connect(lambda *_: self._validate())
        self.cleanup_page.key.textChanged.connect(lambda *_: self._validate())
        self._validate()
        self.show_page("appearance")

    # ------------------------------------------------------------------ hook points
    def add_page(self, key: str, title: str, widget: "QWidget") -> None:
        """Append a section. ``widget`` is placed in a scroll area; ``key`` selects it later."""
        btn = _role(QPushButton(title), "nav")
        btn.setCheckable(True)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._nav_group.addButton(btn)
        self._nav.insertWidget(self._nav.count() - 1, btn)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(widget)
        self._stack.addWidget(scroll)
        self._pages[key] = (btn, scroll)
        btn.clicked.connect(lambda *_c, k=key: self.show_page(k))

    def show_page(self, key: str) -> None:
        btn, scroll = self._pages[key]
        btn.setChecked(True)
        self._stack.setCurrentWidget(scroll)

    def add_values_provider(self, fn: Callable[[], dict[str, Any]]) -> None:
        self._providers.append(fn)

    def add_validator(self, fn: Callable[[], str | None]) -> None:
        self._validators.append(fn)

    @staticmethod
    def _page(*, spacing: int = 12) -> tuple["QWidget", "QVBoxLayout"]:
        w = QWidget()
        w.setObjectName("SettingsPage")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 12, 0)
        lay.setSpacing(spacing)
        return w, lay

    @staticmethod
    def _row(label: str, control: "QWidget", hint: str = "") -> "QVBoxLayout":
        box = QVBoxLayout()
        box.setSpacing(4)
        row = QHBoxLayout()
        row.setSpacing(12)
        row.addWidget(QLabel(label))
        row.addStretch(1)
        row.addWidget(control)
        box.addLayout(row)
        if hint:
            h = _role(QLabel(hint), "description")
            h.setWordWrap(True)
            box.addWidget(h)
        return box

    # ------------------------------------------------------------------ pages
    def _page_appearance(self, values: dict[str, Any]) -> "QWidget":
        w, lay = self._page()
        lay.addWidget(_role(QLabel("APARÊNCIA"), "heading"))
        intro = _role(QLabel("As mudanças aparecem na hora; “Salvar” as guarda."), "description")
        lay.addWidget(intro)
        self.island_position = QComboBox()
        self.island_position.setAccessibleName("Posição da pílula")
        for key, label in ISLAND_POSITIONS:
            self.island_position.addItem(label, key)
        position = str(values.get("island_position", "top"))
        index = self.island_position.findData(position)
        self.island_position.setCurrentIndex(index if index >= 0 else 0)
        lay.addLayout(self._row("Posição da pílula", self.island_position,
                                "Escolha em qual borda da tela a pílula aparece."))
        op_row = QHBoxLayout()
        op_row.addWidget(QLabel("Opacidade"))
        op_row.addStretch(1)
        self.opacity_value = _role(QLabel(), "value")
        op_row.addWidget(self.opacity_value)
        lay.addLayout(op_row)
        self.opacity = QSlider(Qt.Orientation.Horizontal)
        self.opacity.setRange(40, 100)
        self.opacity.setPageStep(5)
        self.opacity.setValue(int(round(float(values.get("opacity", 0.92)) * 100)))
        self.opacity.setAccessibleName("Opacidade da janela")
        lay.addWidget(self.opacity)

        lay.addWidget(QLabel("Tema"))
        seg = _role(QFrame(), "segmented")
        seg_lay = QHBoxLayout(seg)
        seg_lay.setContentsMargins(4, 4, 4, 4)
        seg_lay.setSpacing(4)
        self.theme_group = QButtonGroup(self)
        self.theme_group.setExclusive(True)
        self._theme_buttons: dict[str, QPushButton] = {}
        for key, label in (("dark", "Escuro"), ("light", "Claro"), ("custom", "Personalizado")):
            b = _role(QPushButton(label), "segment")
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
        acc.addWidget(QLabel("Cor de destaque"))
        acc.addStretch(1)
        self.swatch_group = QButtonGroup(self)
        self.swatch_group.setExclusive(True)
        self._swatches: dict[str, QPushButton] = {}
        for hx in ACCENT_SWATCHES:
            sw = _role(QPushButton(), "swatch")
            sw.setCheckable(True)
            sw.setCursor(Qt.CursorShape.PointingHandCursor)
            sw.setToolTip(hx)
            # Data-driven fill (the swatch's own colour); frame lives in QSS.
            sw.setStyleSheet(f"QPushButton[role=\"swatch\"] {{ background: {hx}; }}")
            sw.clicked.connect(lambda _c=False, h=hx: self._set_accent(h))
            self.swatch_group.addButton(sw)
            acc.addWidget(sw)
            self._swatches[hx.upper()] = sw
        pick = _role(QPushButton("Escolher…"), "segment")
        pick.setProperty("variant", "ghost")
        pick.setCursor(Qt.CursorShape.PointingHandCursor)
        pick.clicked.connect(lambda *_: self._pick_accent())
        acc.addWidget(pick)
        self._pick_btn = pick
        lay.addWidget(self.accent_row)
        self.accent_hint = _role(QLabel(""), "muted")
        self.accent_hint.setWordWrap(True)
        lay.addWidget(self.accent_hint)

        # Live sample: what the theme / accent / opacity choices look like on real controls.
        sep = _role(QFrame(), "separator")
        sep.setFixedHeight(1)
        lay.addWidget(sep)
        lay.addWidget(_role(QLabel("PRÉVIA"), "heading"))
        sample = _role(QFrame(), "segmented")
        sl = QHBoxLayout(sample)
        sl.setContentsMargins(12, 12, 12, 12)
        sl.setSpacing(12)
        ok = QPushButton("Começar a ouvir")
        ok.setProperty("variant", "primary")
        ok.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        chip = _role(QLabel("PT"), "chip", tone="neutral", size="small")
        accent_chip = _role(QLabel("OVERLAY"), "chip")
        bar = ProgressStrip()
        bar.set_value(0.6)
        sl.addWidget(ok)
        sl.addWidget(accent_chip)
        sl.addWidget(chip)
        sl.addWidget(bar, 1)
        lay.addWidget(sample)
        lay.addStretch(1)

        self.opacity.valueChanged.connect(lambda *_: self._on_preview())
        self.island_position.currentIndexChanged.connect(lambda *_: self._on_preview())
        self.theme_group.buttonClicked.connect(lambda *_: self._on_theme_clicked())
        self._sync_swatches()
        self._update_opacity_label()
        self._sync_accent_enabled()
        return w

    def _page_shortcuts(self, values: dict[str, Any]) -> "QWidget":
        w, lay = self._page()
        lay.addWidget(_role(QLabel("ATALHOS GLOBAIS"), "heading"))
        intro = _role(QLabel("Funcionam em qualquer programa. Clique no campo e pressione a "
                             "tecla ou combinação desejada (Backspace restaura o padrão)."), "description")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        self._hotkey_fields: dict[str, HotkeyField] = {}
        self._hotkey_notes: dict[str, QLabel] = {}
        for key, label, default in HOTKEY_FIELDS:
            field = HotkeyField(str(values.get(key) or default), default, self.panel)
            field.changed.connect(lambda *_a, k=key: self._on_hotkey_recorded(k))
            field.recordingChanged.connect(self.hotkeyRecording)
            note = _role(QLabel(""), "caption")
            note.setWordWrap(True)
            note.hide()
            box = self._row(label, field)
            box.addWidget(note)
            lay.addLayout(box)
            self._hotkey_fields[key] = field
            self._hotkey_notes[key] = note
        reset = QPushButton("Restaurar atalhos padrão")
        reset.setProperty("variant", "ghost")
        reset.clicked.connect(lambda *_: self._reset_hotkeys())
        lay.addWidget(reset, 0, Qt.AlignmentFlag.AlignRight)     # same right edge as the shortcut fields
        lay.addStretch(1)
        self._validate()
        return w

    def _page_performance(self, values: dict[str, Any]) -> "QWidget":
        w, lay = self._page(spacing=14)
        lay.addWidget(_role(QLabel("AVANÇADO"), "heading"))
        self.use_gpu = ToggleSwitch(bool(values.get("use_gpu", True)))
        self.use_gpu.setAccessibleName("Usar GPU")
        lay.addLayout(self._row("Usar GPU", self.use_gpu,
                                "Usa a placa NVIDIA nos modelos Whisper quando possível. Se a GPU "
                                "falhar ao carregar ou transcrever, o Ecoa volta sozinho para o "
                                "processador e avisa. Modelos Parakeet/Nemotron/SenseVoice usam "
                                "sempre o processador."))
        self.idle = QComboBox()
        self.idle.setMinimumWidth(160)
        for minutes, label in IDLE_UNLOAD_CHOICES:
            self.idle.addItem(label, minutes)
        cur = int(values.get("idle_unload_min", 15) or 0)
        if cur not in [m for m, _l in IDLE_UNLOAD_CHOICES]:
            self.idle.addItem(f"{cur} minutos", cur)
        self.idle.setCurrentIndex(self.idle.findData(cur))
        lay.addLayout(self._row("Manter modelo carregado", self.idle,
                                "Depois desse tempo sem uso o modelo sai da memória; ao começar a "
                                "ouvir ele volta a carregar sozinho (“Carregando modelo…”)."))
        self.backdrop = ToggleSwitch(bool(values.get("native_backdrop", False)))
        self.backdrop.setAccessibleName("Desfoque nativo do Windows")
        lay.addLayout(self._row("Desfoque nativo do Windows (experimental)", self.backdrop,
                                "Usa o acrílico do Windows atrás da janela. Pode causar falhas "
                                "visuais em algumas placas; vale após reabrir o Ecoa."))
        self._build_gpu_section(lay)
        self._build_updates_section(lay, values)
        lay.addStretch(1)
        return w

    # ------------------------------------------------------------------ updates
    def _build_updates_section(self, lay: "QVBoxLayout", values: dict[str, Any]) -> None:
        from ecoa import __version__
        sep = _role(QFrame(), "separator")
        sep.setFixedHeight(1)
        lay.addWidget(sep)
        lay.addWidget(_role(QLabel("ATUALIZAÇÕES"), "heading"))
        row = QHBoxLayout()
        row.addWidget(QLabel("Versão instalada"))
        row.addStretch(1)
        row.addWidget(_role(QLabel(__version__), "value"))
        lay.addLayout(row)
        self.auto_update = ToggleSwitch(bool(values.get("auto_update_check", True)))
        self.auto_update.setAccessibleName("Verificar atualizações ao abrir")
        lay.addLayout(self._row("Verificar atualizações ao abrir", self.auto_update,
                                "Ao abrir, o Ecoa pergunta ao GitHub qual é a versão mais nova. "
                                "Só a versão é consultada; nada sobre você ou o que você dita é "
                                "enviado. Nada é baixado sem você pedir."))
        self.btn_check_updates = QPushButton("Verificar atualizações")
        self.btn_check_updates.setProperty("variant", "ghost")
        self.btn_check_updates.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_check_updates.clicked.connect(lambda *_: self.checkUpdatesRequested.emit())
        lay.addWidget(self.btn_check_updates, 0, Qt.AlignmentFlag.AlignLeft)

    # ------------------------------------------------------------------ NVIDIA
    def _build_gpu_section(self, lay: "QVBoxLayout") -> None:
        sep = _role(QFrame(), "separator")
        sep.setFixedHeight(1)
        lay.addWidget(sep)
        lay.addWidget(_role(QLabel("ACELERAÇÃO NVIDIA"), "heading"))
        self.gpu_status = _role(QLabel(), "value")
        self.gpu_note = _role(QLabel(), "description")
        self.gpu_note.setWordWrap(True)
        self.gpu_bar = QProgressBar()
        self.gpu_bar.setRange(0, 1000)
        self.gpu_bar.setTextVisible(False)
        self.gpu_bar.setFixedHeight(8)
        self.gpu_bar.hide()
        self.gpu_btn = QPushButton(f"Baixar e ativar ({gpu_setup.CUDA_DOWNLOAD_ESTIMATE_LABEL})")
        self.gpu_btn.setProperty("variant", "primary")
        self.gpu_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.gpu_btn.clicked.connect(lambda *_: self._start_gpu_download())
        row = QHBoxLayout()
        row.addWidget(QLabel("Status"))
        row.addStretch(1)
        row.addWidget(self.gpu_status)
        lay.addLayout(row)
        lay.addWidget(self.gpu_note)
        lay.addWidget(self.gpu_bar)
        lay.addWidget(self.gpu_btn, 0, Qt.AlignmentFlag.AlignLeft)
        if not self._has_gpu:
            self._gpu_tone("muted")
            self.gpu_status.setText("Nenhuma placa NVIDIA")
            self.gpu_note.setText("Não encontramos uma placa NVIDIA com driver instalado. "
                                  "O Ecoa usa o processador (CPU), que funciona bem.")
            self.gpu_btn.hide()
            return
        if self._gpu is not None:
            self._gpu.progress.connect(self._on_gpu_progress)
            self._gpu.finished.connect(self._on_gpu_finished)
        self._refresh_gpu()

    def _gpu_tone(self, tone: str) -> None:
        self.gpu_status.setProperty("tone", tone)
        st = self.gpu_status.style()
        st.unpolish(self.gpu_status)
        st.polish(self.gpu_status)

    def _refresh_gpu(self) -> None:
        running = bool(self._gpu and self._gpu.running)
        installed = gpu_setup.cuda_installed()
        if running:
            self._gpu_tone("warning")
            self.gpu_status.setText("Baixando…")
            self.gpu_btn.setEnabled(False)
            self.gpu_btn.setText("Baixando…")
            self.gpu_bar.show()
            self.gpu_bar.setValue(int((self._gpu.last_fraction if self._gpu else 0) * 1000))
            self.gpu_note.setText(self._gpu.last_message if self._gpu else "")
        elif installed:
            self._gpu_tone("success")
            self.gpu_status.setText("Ativa")
            self.gpu_note.setText("A aceleração está instalada. Modelos grandes ficam bem mais rápidos.")
            self.gpu_btn.hide()
            self.gpu_bar.hide()
        else:
            self._gpu_tone("warning")                  # not an error, but not active either: amber
            self.gpu_status.setText("Não instalada")
            err = self._gpu.last_error if self._gpu else ""
            self.gpu_note.setText(f"Não foi possível concluir: {err}" if err else
                                  "Placa NVIDIA detectada. Baixe as bibliotecas CUDA (uma vez) "
                                  "para transcrever muito mais rápido. O download é feito direto "
                                  "do PyPI oficial e o áudio nunca sai do seu computador.")
            self.gpu_btn.setEnabled(self._gpu is not None)
            self.gpu_btn.setText(f"Baixar e ativar ({gpu_setup.CUDA_DOWNLOAD_ESTIMATE_LABEL})")
            self.gpu_btn.show()
            self.gpu_bar.hide()

    @guarded
    def _start_gpu_download(self) -> None:
        if self._gpu is not None and self._gpu.start():
            self._refresh_gpu()

    @guarded
    def _on_gpu_progress(self, fraction: float, message: str) -> None:
        self.gpu_bar.show()
        self.gpu_bar.setValue(int(fraction * 1000))
        self.gpu_note.setText(message)

    @guarded
    def _on_gpu_finished(self, error: str) -> None:
        self._refresh_gpu()

    # ------------------------------------------------------------------ values
    def theme_key(self) -> str:
        for key, b in self._theme_buttons.items():
            if b.isChecked():
                return key
        return "dark"

    def hotkey_values(self) -> dict[str, str]:
        return {key: f.combo for key, f in self._hotkey_fields.items()}

    def values(self) -> dict[str, Any]:
        theme = self.theme_key()
        out: dict[str, Any] = {
            "island_position": str(self.island_position.currentData() or "top"),
            "opacity": round(self.opacity.value() / 100.0, 2),
            "theme": theme,
            # Dark / Light ship with the signature cyan; Custom = dark glass + picked accent.
            "accent": self._accent if theme == "custom" else DEFAULT_ACCENT,
            "idle_unload_min": int(self.idle.currentData() or 0),
            "native_backdrop": bool(self.backdrop.isChecked()),
            "use_gpu": bool(self.use_gpu.isChecked()),
            "auto_update_check": bool(self.auto_update.isChecked()),
        }
        out.update(self.hotkey_values())
        for fn in self._providers:
            out.update(fn())
        return out

    def _preview_values(self) -> dict[str, Any]:
        v = self.values()
        return {"opacity": v["opacity"], "theme": v["theme"], "accent": v["accent"],
                "island_position": v["island_position"]}

    # ------------------------------------------------------------------ validation
    def _validate(self) -> str | None:
        """Refresh per-field notes; returns the first blocking error (if any)."""
        combos = self.hotkey_values()
        labels = {k: lbl for k, lbl, _d in HOTKEY_FIELDS}
        first_error: str | None = None
        for key, field in self._hotkey_fields.items():
            others = {labels[k]: c for k, c in combos.items() if k != key}
            err, warn = validate_combo(combos[key], labels[key], others)
            note = self._hotkey_notes[key]
            note.setProperty("tone", "danger" if err else ("warning" if warn else ""))
            note.setText(err or warn or "")
            note.setVisible(bool(err or warn))
            st = note.style()
            st.unpolish(note)
            st.polish(note)
            field.setProperty("invalid", "true" if err else "false")
            fst = field.style()
            fst.unpolish(field)
            fst.polish(field)
            if err and first_error is None:
                first_error = f"{labels[key]}: {err}"
        for fn in self._validators:
            msg = fn()
            if msg and first_error is None:
                first_error = msg
        self.error_label.setText(first_error or "")
        self.error_label.setVisible(bool(first_error))
        self.btn_save.setEnabled(first_error is None)
        return first_error

    def _on_hotkey_recorded(self, key: str) -> None:
        """Validate, and confirm visibly that the new combo was captured (it applies on Salvar)."""
        self._validate()
        note = self._hotkey_notes[key]
        if note.isVisible():                       # an error/warning is already showing: keep it
            return
        from ecoa.infrastructure.hotkeys import format_combo
        note.setProperty("tone", "success")
        note.setText(f"✓ Atalho gravado: {format_combo(self._hotkey_fields[key].combo)} — vale ao Salvar")
        note.show()
        st = note.style()
        st.unpolish(note)
        st.polish(note)
        QTimer.singleShot(3500, self._validate)    # then back to the quiet state

    def _reset_hotkeys(self) -> None:
        for key, _label, default in HOTKEY_FIELDS:
            self._hotkey_fields[key].set_combo(default)
        self._validate()

    # ------------------------------------------------------------------ handlers
    @guarded
    def _on_preview(self) -> None:
        self._update_opacity_label()
        self.previewChanged.emit(self._preview_values())

    @guarded
    def _on_theme_clicked(self) -> None:
        self._sync_accent_enabled()
        self._on_preview()

    def _sync_accent_enabled(self) -> None:
        """Swatches are always shown. On the dark theme picking one switches to Personalizado
        (dark glass + that accent); the light theme keeps its fixed accent."""
        light = self.theme_key() == "light"
        for b in (*self._swatches.values(), self._pick_btn):
            b.setEnabled(not light)
        self.accent_hint.setText("O tema Claro usa a cor padrão. Escolha Escuro ou Personalizado "
                                 "para trocar a cor de destaque." if light else
                                 "Escolher uma cor usa o tema Personalizado (vidro escuro com a sua cor).")

    @guarded
    def _set_accent(self, hx: str) -> None:
        try:
            hex_to_rgba(hx)
        except ValueError:
            return
        self._accent = hx.upper()
        if self.theme_key() == "dark":                 # a chosen accent *is* the custom theme
            self._theme_buttons["custom"].setChecked(True)
        self._sync_swatches()
        self._on_preview()

    @guarded
    def _pick_accent(self) -> None:
        color = QColorDialog.getColor(QColor(self._accent), self, "Cor de destaque")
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

    def _update_opacity_label(self) -> None:
        self.opacity_value.setText(f"{self.opacity.value()}%")

    @guarded
    def _save(self) -> None:
        if self._validate() is not None:
            return
        self.mic_page.stop_test()
        try:
            self.cleanup_page.commit()          # API key -> credential store (never emitted)
        except Exception:  # noqa: BLE001 - never block saving the rest
            log.warning("could not store the API key")
        self.saved.emit(self.values())
        self.accept()

    @guarded
    def reject(self) -> None:
        """Esc / Cancelar / fechar: revert any live preview, then close."""
        self.mic_page.stop_test()
        self.previewChanged.emit({k: self._orig.get(k)
                                  for k in ("opacity", "theme", "accent", "island_position")})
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
        if widget is not None and widget.isVisible():
            c = widget.frameGeometry().center()
        else:
            screen = QGuiApplication.primaryScreen()
            if screen is None:
                return
            c = screen.availableGeometry().center()
        self.move(c.x() - self.width() // 2, c.y() - self.height() // 2)
