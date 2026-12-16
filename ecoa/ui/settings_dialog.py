"""
Settings dialog (side-navigation layout) and the NVIDIA acceleration installer.

Sections (left navigation): Aparência · Transcrição · Atalhos · Desempenho.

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

from ecoa import gpu_setup
from ecoa.hotkeys import validate_combo

from .hotkey_edit import HotkeyField
from .theme import ALT_ACCENT, DEFAULT_ACCENT, MOTION, current_theme, hex_to_rgba, mix, to_hex
from .ui_components import (
    QT_AVAILABLE,
    GlassPanel,
    IconButton,
    apply_drop_shadow,
    guarded,
    qcolor,
    require_qt,
    subscribe_weak,
)

log = logging.getLogger(__name__)

if QT_AVAILABLE:
    from PyQt6.QtCore import QEasingCurve, QObject, QPoint, QRectF, Qt, QVariantAnimation, pyqtSignal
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


#: Performance <-> Precision steps. Figures are approximate for faster-whisper with
#: int8 on a modern 4-8 core CPU (speed = audio seconds per wall second).
MODEL_STEPS: list[tuple[str, str, str]] = [
    ("tiny", "Mais rápido", "~10x o tempo real na CPU · ~75 MB para baixar · ~0,4 GB de RAM. "
                            "Resposta instantânea, mas erra mais palavras e sotaques."),
    ("base", "Rápido", "~7x o tempo real · ~145 MB · ~0,5 GB de RAM. Bom para notas rápidas "
                       "num ambiente silencioso."),
    ("small", "Equilibrado", "~4x o tempo real · ~480 MB · ~1 GB de RAM. "
                             "Padrão recomendado para ditado."),
    ("medium", "Preciso", "~2x o tempo real · ~1,5 GB · ~2,5 GB de RAM. "
                          "Bem melhor; uma placa NVIDIA ajuda."),
    ("large-v3", "Máxima precisão", "~1x na CPU · ~3 GB · ~4,5 GB de RAM (int8). "
                                    "Melhor acurácia e pontuação; GPU muito recomendada."),
]
MODEL_SIZES = [m[0] for m in MODEL_STEPS]

LANGUAGES: list[tuple[str | None, str]] = [
    (None, "Detectar automaticamente"),
    ("pt", "Português"),
    ("en", "English"),
    ("es", "Español"),
]

IDLE_UNLOAD_CHOICES: list[tuple[int, str]] = [(5, "5 minutos"), (10, "10 minutos"),
                                              (30, "30 minutos"), (0, "Nunca")]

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

    WIDTH = 720
    HEIGHT = 560

    def __init__(self, values: dict[str, Any], parent: "QWidget | None" = None, *,
                 gpu: "GpuInstaller | None" = None, has_gpu: bool | None = None) -> None:
        require_qt()
        super().__init__(parent)
        self._orig = dict(values)
        self._accent = str(values.get("accent") or DEFAULT_ACCENT)
        self._gpu = gpu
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

        self.add_page("appearance", "Aparência", self._page_appearance(values))
        self.add_page("transcription", "Transcrição", self._page_transcription(values))
        self.add_page("shortcuts", "Atalhos", self._page_shortcuts(values))
        self.add_page("performance", "Desempenho", self._page_performance(values))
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
        acc.addWidget(_role(QLabel("Cor de destaque"), "caption"))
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
        lay.addWidget(self.accent_row)
        lay.addStretch(1)

        self.opacity.valueChanged.connect(lambda *_: self._on_preview())
        self.theme_group.buttonClicked.connect(lambda *_: self._on_theme_clicked())
        self._sync_swatches()
        self._update_opacity_label()
        self.accent_row.setVisible(self.theme_key() == "custom")
        return w

    def _page_transcription(self, values: dict[str, Any]) -> "QWidget":
        w, lay = self._page()
        lay.addWidget(_role(QLabel("TRANSCRIÇÃO"), "heading"))
        model_row = QHBoxLayout()
        model_row.addWidget(QLabel("Modelo"))
        model_row.addStretch(1)
        self.model_value = _role(QLabel(), "value")
        model_row.addWidget(self.model_value)
        lay.addLayout(model_row)
        self.model = QSlider(Qt.Orientation.Horizontal)
        self.model.setRange(0, len(MODEL_STEPS) - 1)
        self.model.setPageStep(1)
        self.model.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.model.setTickInterval(1)
        self.model.setAccessibleName("Desempenho ou precisão")
        size = str(values.get("model_size") or "small")
        self.model.setValue(MODEL_SIZES.index(size) if size in MODEL_SIZES else 2)
        lay.addWidget(self.model)
        ends = QHBoxLayout()
        ends.addWidget(_role(QLabel("⚡ Desempenho"), "muted"))
        ends.addStretch(1)
        ends.addWidget(_role(QLabel("Precisão ◎"), "muted"))
        lay.addLayout(ends)
        self.model_desc = _role(QLabel(), "description")
        self.model_desc.setWordWrap(True)
        self.model_desc.setMinimumHeight(40)
        lay.addWidget(self.model_desc)
        self.model_note = _role(QLabel("Trocar de modelo carrega o novo em segundo plano; "
                                       "o atual continua funcionando até o novo ficar pronto."), "muted")
        self.model_note.setWordWrap(True)
        lay.addWidget(self.model_note)

        self.language = QComboBox()
        self.language.setMinimumWidth(220)
        for code, label in LANGUAGES:
            self.language.addItem(label, code)
        cur = values.get("language")
        cur = None if cur in (None, "", "auto") else str(cur)
        self.language.setCurrentIndex(next((i for i, (c, _l) in enumerate(LANGUAGES) if c == cur), 0))
        lay.addLayout(self._row("Idioma", self.language,
                                "Mudar o idioma não recarrega o modelo."))
        lay.addStretch(1)
        self.model.valueChanged.connect(lambda *_: self._update_model_label())
        self._update_model_label()
        return w

    def _page_shortcuts(self, values: dict[str, Any]) -> "QWidget":
        w, lay = self._page()
        lay.addWidget(_role(QLabel("ATALHOS GLOBAIS"), "heading"))
        intro = _role(QLabel("Funcionam em qualquer programa. Clique no campo e pressione a "
                             "combinação desejada (Backspace restaura o padrão)."), "description")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        self._hotkey_fields: dict[str, HotkeyField] = {}
        self._hotkey_notes: dict[str, QLabel] = {}
        for key, label, default in HOTKEY_FIELDS:
            field = HotkeyField(str(values.get(key) or default), default, self.panel)
            field.changed.connect(lambda *_a: self._validate())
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
        lay.addWidget(reset, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addStretch(1)
        self._validate()
        return w

    def _page_performance(self, values: dict[str, Any]) -> "QWidget":
        w, lay = self._page(spacing=14)
        lay.addWidget(_role(QLabel("DESEMPENHO"), "heading"))
        self.idle = QComboBox()
        self.idle.setMinimumWidth(160)
        for minutes, label in IDLE_UNLOAD_CHOICES:
            self.idle.addItem(label, minutes)
        cur = int(values.get("idle_unload_min", 10) or 0)
        self.idle.setCurrentIndex(next((i for i, (m, _l) in enumerate(IDLE_UNLOAD_CHOICES) if m == cur), 1))
        lay.addLayout(self._row("Liberar memória após inatividade", self.idle,
                                "O modelo sai da memória quando você fica parado; "
                                "volta a carregar sozinho ao começar a ouvir."))
        self.backdrop = ToggleSwitch(bool(values.get("native_backdrop", False)))
        self.backdrop.setAccessibleName("Desfoque nativo do Windows")
        lay.addLayout(self._row("Desfoque nativo do Windows (experimental)", self.backdrop,
                                "Usa o acrílico do Windows atrás da janela. Pode causar falhas "
                                "visuais em algumas placas; vale após reabrir o Ecoa."))
        self._build_gpu_section(lay)
        lay.addStretch(1)
        return w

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
        self.gpu_btn = QPushButton("Baixar e ativar (~1,2 GB)")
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
            self.gpu_status.setText("Nenhuma placa NVIDIA")
            self.gpu_note.setText("Não encontramos uma placa NVIDIA com driver instalado. "
                                  "O Ecoa usa o processador (CPU), que funciona bem.")
            self.gpu_btn.hide()
            return
        if self._gpu is not None:
            self._gpu.progress.connect(self._on_gpu_progress)
            self._gpu.finished.connect(self._on_gpu_finished)
        self._refresh_gpu()

    def _refresh_gpu(self) -> None:
        running = bool(self._gpu and self._gpu.running)
        installed = gpu_setup.cuda_installed()
        if running:
            self.gpu_status.setText("Baixando…")
            self.gpu_btn.setEnabled(False)
            self.gpu_btn.setText("Baixando…")
            self.gpu_bar.show()
            self.gpu_bar.setValue(int((self._gpu.last_fraction if self._gpu else 0) * 1000))
            self.gpu_note.setText(self._gpu.last_message if self._gpu else "")
        elif installed:
            self.gpu_status.setText("Ativa")
            self.gpu_note.setText("A aceleração está instalada. Modelos grandes ficam bem mais rápidos.")
            self.gpu_btn.hide()
            self.gpu_bar.hide()
        else:
            self.gpu_status.setText("Não instalada")
            err = self._gpu.last_error if self._gpu else ""
            self.gpu_note.setText(f"Não foi possível concluir: {err}" if err else
                                  "Placa NVIDIA detectada. Baixe as bibliotecas CUDA (uma vez) "
                                  "para transcrever muito mais rápido. O download é feito direto "
                                  "do PyPI oficial e o áudio nunca sai do seu computador.")
            self.gpu_btn.setEnabled(self._gpu is not None)
            self.gpu_btn.setText("Baixar e ativar (~1,2 GB)")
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
            "model_size": MODEL_SIZES[self.model.value()],
            "language": self.language.currentData(),
            "opacity": round(self.opacity.value() / 100.0, 2),
            "theme": theme,
            # Dark / Light ship with the signature cyan; Custom = dark glass + picked accent.
            "accent": self._accent if theme == "custom" else DEFAULT_ACCENT,
            "idle_unload_min": int(self.idle.currentData() or 0),
            "native_backdrop": bool(self.backdrop.isChecked()),
        }
        out.update(self.hotkey_values())
        for fn in self._providers:
            out.update(fn())
        return out

    def _preview_values(self) -> dict[str, Any]:
        v = self.values()
        return {"opacity": v["opacity"], "theme": v["theme"], "accent": v["accent"]}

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
        self.accent_row.setVisible(self.theme_key() == "custom")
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

    def _update_model_label(self) -> None:
        name, tag, desc = MODEL_STEPS[self.model.value()]
        self.model_value.setText(f"{name} · {tag}")
        self.model_desc.setText(desc)

    def _update_opacity_label(self) -> None:
        self.opacity_value.setText(f"{self.opacity.value()}%")

    @guarded
    def _save(self) -> None:
        if self._validate() is not None:
            return
        self.saved.emit(self.values())
        self.accept()

    @guarded
    def reject(self) -> None:
        """Esc / Cancelar / fechar: revert any live preview, then close."""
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
        if widget is not None and widget.isVisible():
            c = widget.frameGeometry().center()
        else:
            screen = QGuiApplication.primaryScreen()
            if screen is None:
                return
            c = screen.availableGeometry().center()
        self.move(c.x() - self.width() // 2, c.y() - self.height() // 2)
