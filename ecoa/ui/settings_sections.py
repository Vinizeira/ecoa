"""
Settings sections added on top of :class:`ecoa.ui.settings_dialog.SettingsDialog`:

* **Modelos de voz** - catalogue of local speech models (download with progress / cancel,
  select, remove, active model) plus the language choice (automatic among en/pt/es, or fixed);
* **Microfone** - input device, "Testar microfone" with a live level meter, "Parar após silêncio";
* **Palavras** - filler-word removal, custom vocabulary ("Ouvido como" corrections), project
  name from the focused window as a hint;
* **Limpeza** - optional "Limpeza com IA" (Claude API, text only) and its API key.

:class:`ModelDownloadManager` lives in :class:`~ecoa.ui.app_window.PremiumUI` (not in the
dialog), so a download keeps going when Settings is closed - same pattern as GpuInstaller.
Every page exposes ``values() -> dict`` and an optional ``validate() -> str | None``.
"""
from __future__ import annotations

import logging
import threading
from typing import Any

from ecoa.infrastructure import ai_cleanup, gpu_setup, model_catalog
from ecoa.infrastructure.model_catalog import ModelSpec

from .ui_components import QT_AVAILABLE, IconButton, guarded, require_qt

log = logging.getLogger(__name__)

if QT_AVAILABLE:
    from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
    from PyQt6.QtWidgets import (
        QComboBox,
        QFrame,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QProgressBar,
        QPushButton,
        QTextEdit,
        QVBoxLayout,
        QWidget,
    )
else:  # pragma: no cover
    class QObject:  # type: ignore[no-redef]
        pass

    class QWidget:  # type: ignore[no-redef]
        pass

    def pyqtSignal(*_a: Any, **_k: Any) -> Any:  # type: ignore[no-redef]
        return None


LANGUAGE_CHOICES: list[tuple[str | None, str]] = [
    (None, "Automático (English · Português · Español)"),
    ("pt", "Português"),
    ("en", "English"),
    ("es", "Español"),
]

SILENCE_CHOICES: list[tuple[int, str]] = [(0, "Desligado"), (2, "2 segundos"), (5, "5 segundos"),
                                          (10, "10 segundos"), (30, "30 segundos")]

QUALITY_TONE = {"Ótima": "success", "Boa": "", "Razoável": "warning", "Fraca": "danger"}


def _role(widget: "QWidget", role: str, **props: str) -> "QWidget":
    widget.setProperty("role", role)
    for k, v in props.items():
        widget.setProperty(k, v)
    return widget


def _repolish(w: "QWidget") -> None:
    st = w.style()
    st.unpolish(w)
    st.polish(w)


def _page() -> tuple["QWidget", "QVBoxLayout"]:
    w = QWidget()
    w.setObjectName("SettingsPage")
    lay = QVBoxLayout(w)
    lay.setContentsMargins(0, 0, 12, 0)
    lay.setSpacing(12)
    return w, lay


def _row(label: str, control: "QWidget", hint: str = "") -> "QVBoxLayout":
    box = QVBoxLayout()
    box.setSpacing(4)
    row = QHBoxLayout()
    row.setSpacing(12)
    lbl = QLabel(label)
    lbl.setWordWrap(True)
    row.addWidget(lbl, 1)
    row.addWidget(control)
    box.addLayout(row)
    if hint:
        h = _role(QLabel(hint), "description")
        h.setWordWrap(True)
        box.addWidget(h)
    return box


def _select(combo: "QComboBox", value: Any) -> None:
    for i in range(combo.count()):
        if combo.itemData(i) == value:
            combo.setCurrentIndex(i)
            return


def _size_label(size_bytes: int) -> str:
    mb = size_bytes / 1e6
    return f"{mb / 1000:.1f} GB".replace(".", ",") if mb >= 1000 else f"{mb:.0f} MB"


# =========================================================================== downloads
class ModelDownloadManager(QObject):
    """Downloads catalogue models on worker threads; signals arrive on the GUI thread."""

    progress = pyqtSignal(str, float, str)     # model id, fraction, message
    finished = pyqtSignal(str, str)            # model id, "" | "cancelled" | error message

    def __init__(self, parent: "QObject | None" = None) -> None:
        super().__init__(parent)
        self._cancel: dict[str, threading.Event] = {}
        self.state: dict[str, tuple[float, str]] = {}

    def running(self, model_id: str) -> bool:
        return model_id in self._cancel

    def start(self, spec: ModelSpec) -> bool:
        if spec.id in self._cancel:
            return False
        ev = threading.Event()
        self._cancel[spec.id] = ev
        self.state[spec.id] = (0.0, "Preparando…")
        threading.Thread(target=self._work, args=(spec, ev), name=f"model-dl-{spec.id}",
                         daemon=True).start()
        return True

    def cancel(self, model_id: str) -> None:
        ev = self._cancel.get(model_id)
        if ev is not None:
            ev.set()

    def _work(self, spec: ModelSpec, ev: threading.Event) -> None:
        from ecoa.infrastructure.model_download import DownloadCancelled, download_model

        def report(frac: float, msg: str) -> None:
            self.state[spec.id] = (frac, msg)
            self.progress.emit(spec.id, float(frac), msg)

        err = ""
        try:
            download_model(spec, report, ev)
        except DownloadCancelled:
            err = "cancelled"
        except Exception as exc:  # noqa: BLE001 - shown to the user
            log.exception("model download failed (%s)", spec.id)
            err = str(exc) or type(exc).__name__
        self._cancel.pop(spec.id, None)
        self.state.pop(spec.id, None)
        self.finished.emit(spec.id, err)


# =========================================================================== models page
class _ModelCard(QFrame):
    def __init__(self, spec: ModelSpec, page: "ModelsPage") -> None:
        super().__init__()
        self.spec = spec
        self.page = page
        _role(self, "card")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(6)
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(_role(QLabel(spec.name), "cardtitle"))
        self.active_chip = _role(QLabel("ATIVO"), "chip", size="small")
        head.addWidget(self.active_chip)
        head.addStretch(1)
        head.addWidget(_role(QLabel(f"Qualidade: {spec.quality}"), "chip", size="small",
                             tone=QUALITY_TONE.get(spec.quality, "neutral") or "neutral"))
        head.addWidget(_role(QLabel(spec.size_label), "chip", size="small", tone="neutral"))
        lay.addLayout(head)
        meta = _role(QLabel(f"{spec.languages} · {spec.speed}"), "caption")
        meta.setWordWrap(True)
        lay.addWidget(meta)
        desc = _role(QLabel(spec.description), "description")
        desc.setWordWrap(True)
        lay.addWidget(desc)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.hide()
        lay.addWidget(self.bar)
        foot = QHBoxLayout()
        foot.setSpacing(8)
        self.status = _role(QLabel(""), "caption")
        self.status.setWordWrap(True)
        foot.addWidget(self.status, 1)
        self.btn_remove = QPushButton("Remover")
        self.btn_remove.setProperty("variant", "ghost")
        self.btn_remove.setProperty("tone", "danger")
        self.btn_remove.clicked.connect(lambda *_: page.remove(spec))
        self.btn_main = QPushButton("Baixar")
        self.btn_main.clicked.connect(lambda *_: page.main_action(spec))
        for b in (self.btn_remove, self.btn_main):
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            foot.addWidget(b)
        lay.addLayout(foot)

    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.page.select(self.spec)
        super().mousePressEvent(event)


class ModelsPage(QWidget):
    """Catalogue + language. values(): ``model_size`` (catalogue id) and ``language``."""

    def __init__(self, values: dict[str, Any], downloads: "ModelDownloadManager | None",
                 active_model: str = "") -> None:
        require_qt()
        super().__init__()
        self.setObjectName("SettingsPage")
        self._downloads = downloads
        self._use_gpu = bool(values.get("use_gpu", True))
        self._active = active_model or str(values.get("model_size") or "")
        sel = model_catalog.find_spec(values.get("model_size"))
        # ids unknown to the catalogue (e.g. "distil-large-v3" set by hand) are kept as they are
        self._selected = sel.id if sel else str(values.get("model_size") or model_catalog.DEFAULT_MODEL)
        self._installed: dict[str, bool] = {}
        self._errors: dict[str, str] = {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 12, 0)
        lay.setSpacing(12)
        lay.addWidget(_role(QLabel("MODELOS DE VOZ · NESTE COMPUTADOR"), "heading"))
        self.active_label = _role(QLabel(""), "value")
        self.active_label.setWordWrap(True)
        lay.addWidget(self.active_label)
        intro = _role(QLabel("Tudo roda no seu computador: o áudio nunca sai dele. Baixe um modelo "
                             "e clique em “Usar este modelo”; a troca acontece em segundo plano. A "
                             f"aceleração NVIDIA acrescenta {gpu_setup.CUDA_DOWNLOAD_ESTIMATE_LABEL} "
                             "aos modelos Whisper "
                             "quando ainda não está instalada. Para baixar menos sem GPU, o "
                             "Parakeet TDT v3 (~670 MB) é uma opção para pt/en/es."),
                      "description")
        intro.setWordWrap(True)
        lay.addWidget(intro)

        self.language = QComboBox()
        self.language.setMinimumWidth(250)
        for code, label in LANGUAGE_CHOICES:
            self.language.addItem(label, code)
        cur = values.get("language")
        _select(self.language, None if cur in (None, "", "auto") else str(cur))
        lay.addLayout(_row("Idioma", self.language,
                           "Automático: fale em inglês, português ou espanhol sem escolher — o Ecoa "
                           "decide entre os três a cada frase. Mudar o idioma não recarrega o modelo."))

        self.cards: dict[str, _ModelCard] = {}
        for spec in model_catalog.visible_models():
            card = _ModelCard(spec, self)
            self.cards[spec.id] = card
            lay.addWidget(card)
        lay.addStretch(1)
        if downloads is not None:
            downloads.progress.connect(self._on_progress)
            downloads.finished.connect(self._on_finished)
        self.refresh(rescan=True)

    # ------------------------------------------------------------------ state
    def refresh(self, rescan: bool = False) -> None:
        if rescan:
            self._installed = {s.id: model_catalog.is_installed(s) for s in model_catalog.visible_models()}
        cuda_pending = (self._use_gpu and gpu_setup.has_nvidia_gpu()
                        and not gpu_setup.cuda_installed())
        active = model_catalog.find_spec(self._active)
        chosen = model_catalog.find_spec(self._selected)
        self.active_label.setText(f"Modelo ativo: {active.name if active else self._active or '—'}"
                                  + ("" if self._selected == self._active else
                                     f"  →  {chosen.name if chosen else self._selected} ao salvar"))
        for mid, card in self.cards.items():
            installed = self._installed.get(mid, False)
            running = bool(self._downloads and self._downloads.running(mid))
            card.setProperty("selected", "true" if mid == self._selected else "false")
            _repolish(card)
            card.active_chip.setVisible(mid == self._active)
            card.btn_remove.setVisible(installed and not running and mid != self._active
                                       and mid != self._selected)
            card.bar.setVisible(running)
            if running:
                frac, msg = self._downloads.state.get(mid, (0.0, "")) if self._downloads else (0.0, "")
                card.bar.setValue(int(frac * 1000))
                card.status.setText(msg)
                card.btn_main.setText("Cancelar")
                card.btn_main.setProperty("variant", "ghost")
            card.btn_main.setVisible(running or not installed or mid != self._selected)
            if running:
                pass
            elif installed:
                card.status.setText("Selecionado — salve para usar" if mid == self._selected and
                                    mid != self._active else ("Em uso" if mid == self._active else "Baixado"))
                card.btn_main.setText("Usar este modelo")
                card.btn_main.setProperty("variant", "primary")
                card.btn_main.setEnabled(mid != self._selected)
            else:
                err = self._errors.get(mid, "")
                extra_cuda = cuda_pending and card.spec.backend == "whisper"
                if err:
                    card.status.setText(f"Falhou: {err}")
                elif extra_cuda:
                    card.status.setText(
                        f"Modelo {card.spec.size_label} + CUDA {gpu_setup.CUDA_DOWNLOAD_ESTIMATE_LABEL}")
                else:
                    card.status.setText("Não baixado")
                total_size = card.spec.size_bytes + (
                    gpu_setup.CUDA_DOWNLOAD_ESTIMATE_BYTES if extra_cuda else 0)
                card.btn_main.setText(f"Baixar (~{_size_label(total_size)} total)")
                card.btn_main.setProperty("variant", "primary")
                card.btn_main.setEnabled(self._downloads is not None)
            if running or not installed:
                card.btn_main.setEnabled(self._downloads is not None)
            _repolish(card.btn_main)

    @guarded
    def set_use_gpu(self, enabled: bool) -> None:
        self._use_gpu = enabled
        self.refresh()

    def select(self, spec: ModelSpec) -> None:
        if self._installed.get(spec.id):
            self._selected = spec.id
            self.refresh()

    @guarded
    def main_action(self, spec: ModelSpec) -> None:
        if self._downloads is not None and self._downloads.running(spec.id):
            self._downloads.cancel(spec.id)
        elif self._installed.get(spec.id):
            self._selected = spec.id
        elif self._downloads is not None:
            self._errors.pop(spec.id, None)
            self._downloads.start(spec)
        self.refresh()

    @guarded
    def remove(self, spec: ModelSpec) -> None:
        if spec.id in (self._active, self._selected):
            return
        model_catalog.remove_model(spec)
        self.refresh(rescan=True)

    @guarded
    def _on_progress(self, model_id: str, frac: float, msg: str) -> None:
        card = self.cards.get(model_id)
        if card is not None:
            card.bar.show()
            card.bar.setValue(int(frac * 1000))
            card.status.setText(msg)

    @guarded
    def _on_finished(self, model_id: str, err: str) -> None:
        if err and err != "cancelled":
            self._errors[model_id] = err
        self.refresh(rescan=True)

    def values(self) -> dict[str, Any]:
        return {"model_size": self._selected, "language": self.language.currentData()}


# =========================================================================== microphone page
class MicrophonePage(QWidget):
    """values(): ``mic_device`` ("name, hostapi" or None) and ``auto_stop_silence_s``."""

    def __init__(self, values: dict[str, Any]) -> None:
        require_qt()
        super().__init__()
        self.setObjectName("SettingsPage")
        self._level = 0.0
        self._stream = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 12, 0)
        lay.setSpacing(12)
        lay.addWidget(_role(QLabel("MICROFONE"), "heading"))
        self.device = QComboBox()
        self.device.setMinimumWidth(260)
        self.device.addItem("Padrão do sistema", None)
        current = values.get("mic_device")
        for d in self._input_devices():
            self.device.addItem(d["name"], f"{d['name']}, {d['hostapi']}")
        if current and self.device.findData(current) < 0:
            self.device.addItem(f"{str(current).split(', ')[0]} (desconectado)", current)
        _select(self.device, current or None)
        lay.addLayout(_row("Dispositivo de entrada", self.device))

        test_row = QHBoxLayout()
        test_row.setSpacing(12)
        self.btn_test = QPushButton("Testar microfone")
        self.btn_test.setProperty("variant", "ghost")
        self.btn_test.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_test.clicked.connect(lambda *_: self._toggle_test())
        self.meter = QProgressBar()
        self.meter.setRange(0, 1000)
        self.meter.setTextVisible(False)
        self.meter.setAccessibleName("Nível do microfone")
        test_row.addWidget(self.btn_test)
        test_row.addWidget(self.meter, 1)
        lay.addLayout(test_row)
        self.test_note = _role(QLabel("Clique em Testar e fale: a barra deve se mexer."), "description")
        self.test_note.setWordWrap(True)
        lay.addWidget(self.test_note)

        self.silence = QComboBox()
        self.silence.setMinimumWidth(160)
        for s, label in SILENCE_CHOICES:
            self.silence.addItem(label, s)
        _select(self.silence, int(values.get("auto_stop_silence_s") or 0))
        lay.addLayout(_row("Parar após silêncio", self.silence,
                           "Encerra o ditado contínuo sozinho depois de alguns segundos sem fala. "
                           "Não afeta o “segurar para falar”."))
        from .settings_dialog import ToggleSwitch
        self.meeting = ToggleSwitch(bool(values.get("meeting_mode", False)))
        self.meeting.setAccessibleName("Modo reunião")
        lay.addLayout(_row("Modo reunião", self.meeting,
                           "Transcreve o microfone e o áudio do sistema. Os finais aparecem no "
                           "overlay e no histórico, mas não são digitados em outros aplicativos."))
        lay.addStretch(1)
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._tick)
        self.device.currentIndexChanged.connect(lambda *_: self._restart_test())

    @staticmethod
    def _input_devices() -> list[dict]:
        """Inputs of the default host API only (Windows lists each mic 3-4 times otherwise)."""
        from ecoa.infrastructure.audio import AudioStreamer
        devs = AudioStreamer.list_devices()
        default_api = next((d["hostapi"] for d in devs if d.get("is_default")), None)
        out = [d for d in devs if default_api is None or d["hostapi"] == default_api]
        seen: set[str] = set()
        uniq = []
        for d in out:
            if d["name"] not in seen:
                seen.add(d["name"])
                uniq.append(d)
        return uniq

    # ------------------------------------------------------------------ level test
    def _toggle_test(self) -> None:
        if self._stream is not None:
            self.stop_test()
        else:
            self._start_test()

    def _restart_test(self) -> None:
        if self._stream is not None:
            self.stop_test()
            self._start_test()

    @guarded
    def _start_test(self) -> None:
        try:
            import numpy as np
            import sounddevice as sd
        except Exception as exc:  # noqa: BLE001
            self.test_note.setText(f"Áudio indisponível: {exc}")
            return

        def cb(indata: Any, _frames: int, _t: Any, _status: Any) -> None:
            rms = float(np.sqrt(np.mean(np.square(indata, dtype=np.float64))))
            self._level = max(rms, self._level * 0.85)

        try:
            self._stream = sd.InputStream(samplerate=16000, channels=1, dtype="float32",
                                          device=self.device.currentData(), callback=cb)
            self._stream.start()
        except Exception as exc:  # noqa: BLE001
            self._stream = None
            self.test_note.setText(f"Não foi possível abrir este microfone: {exc}")
            return
        self.btn_test.setText("Parar teste")
        self.test_note.setText("Ouvindo… fale algo.")
        self._timer.start()

    def stop_test(self) -> None:
        self._timer.stop()
        s, self._stream = self._stream, None
        if s is not None:
            try:
                s.stop()
                s.close()
            except Exception:  # noqa: BLE001
                pass
        self._level = 0.0
        self.meter.setValue(0)
        self.btn_test.setText("Testar microfone")

    @guarded
    def _tick(self) -> None:
        import math
        # RMS -> perceptual 0..1 (-60 dB .. 0 dB)
        db = 20 * math.log10(max(self._level, 1e-6))
        self.meter.setValue(int(max(0.0, min(1.0, (db + 60) / 60)) * 1000))
        self._level *= 0.9

    def values(self) -> dict[str, Any]:
        return {"mic_device": self.device.currentData(),
                "auto_stop_silence_s": int(self.silence.currentData() or 0),
                "meeting_mode": bool(self.meeting.isChecked())}


# =========================================================================== words page
class _VocabRow(QWidget):
    def __init__(self, phrase: str, heard: str, page: "WordsPage") -> None:
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        self.phrase = QLineEdit(phrase)
        self.phrase.setPlaceholderText("Palavra ou frase (ex.: Kubernetes)")
        self.heard = QLineEdit(heard)
        self.heard.setPlaceholderText("Ouvido como (opcional, separe por vírgula)")
        rm = IconButton("close", "Remover esta palavra", self)
        rm.clicked.connect(lambda *_: page.remove_row(self))
        lay.addWidget(self.phrase, 4)
        lay.addWidget(self.heard, 5)
        lay.addWidget(rm)


class WordsPage(QWidget):
    """values(): text cleanup, vocabulary, and local correction suggestion preferences."""

    def __init__(self, values: dict[str, Any]) -> None:
        require_qt()
        super().__init__()
        self.setObjectName("SettingsPage")
        from .settings_dialog import ToggleSwitch
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 12, 0)
        lay.setSpacing(12)
        lay.addWidget(_role(QLabel("PALAVRAS"), "heading"))
        self.fillers = ToggleSwitch(bool(values.get("remove_fillers", True)))
        self.fillers.setAccessibleName("Remover palavras de preenchimento")
        lay.addLayout(_row("Remover palavras de preenchimento", self.fillers,
                           "Tira hesitações conforme o idioma: “é…”, “ãh”, “tipo,” (pt) · “um”, "
                           "“uh”, “like,” (en) · “eh”, “este,”, “o sea,” (es). Palavras de verdade "
                           "(“um carro”, “que tipo de”) ficam."))

        sep = _role(QFrame(), "separator")
        sep.setFixedHeight(1)
        lay.addWidget(sep)
        lay.addWidget(_role(QLabel("VOCABULÁRIO"), "heading"))
        intro = _role(QLabel("Nomes, siglas e termos que o modelo erra. Eles viram dica para o "
                             "modelo (Whisper) e são corrigidos no texto final: tudo o que for "
                             "“ouvido como” uma variante vira a forma escrita à esquerda."),
                      "description")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        self._rows_box = QVBoxLayout()
        self._rows_box.setSpacing(6)
        lay.addLayout(self._rows_box)
        self.rows: list[_VocabRow] = []
        for item in values.get("vocabulary") or []:
            if isinstance(item, dict):
                self.add_row(str(item.get("phrase") or ""), str(item.get("heard_as") or ""))
        add = QPushButton("Adicionar palavra")
        add.setProperty("variant", "ghost")
        add.setCursor(Qt.CursorShape.PointingHandCursor)
        add.clicked.connect(lambda *_: self.add_row("", "", focus=True))
        lay.addWidget(add, 0, Qt.AlignmentFlag.AlignLeft)

        self.correction_suggestions = ToggleSwitch(bool(values.get("correction_suggestions", False)))
        self.correction_suggestions.setAccessibleName("Detectar frase repetida com correção")
        lay.addLayout(_row("Detectar quando eu repetir uma frase com uma correção",
                           self.correction_suggestions,
                           "Compara finais locais consecutivos da mesma fonte e pessoa. Troca apenas a "
                           "frase anterior quando a mudança é pequena e clara; repetições idênticas ou "
                           "ambíguas ficam separadas. Use Desfazer no cartão para restaurar o original."))

        sep2 = _role(QFrame(), "separator")
        sep2.setFixedHeight(1)
        lay.addWidget(sep2)
        self.title_hint = ToggleSwitch(bool(values.get("window_title_hint", False)))
        self.title_hint.setAccessibleName("Usar o nome do projeto como dica")
        lay.addLayout(_row("Usar o nome do repositório/projeto como dica de vocabulário",
                           self.title_hint,
                           "Lê o título da janela em foco (VS Code, Cursor, JetBrains, terminal…) "
                           "e passa o nome do projeto ao modelo. O título não sai do computador."))
        lay.addStretch(1)

    def add_row(self, phrase: str, heard: str, focus: bool = False) -> None:
        row = _VocabRow(phrase, heard, self)
        self.rows.append(row)
        self._rows_box.addWidget(row)
        if focus:
            row.phrase.setFocus()

    def remove_row(self, row: "_VocabRow") -> None:
        if row in self.rows:
            self.rows.remove(row)
            row.setParent(None)
            row.deleteLater()

    def values(self) -> dict[str, Any]:
        vocab = [{"phrase": r.phrase.text().strip(), "heard_as": r.heard.text().strip()}
                 for r in self.rows if r.phrase.text().strip()]
        return {"remove_fillers": bool(self.fillers.isChecked()), "vocabulary": vocab,
                "window_title_hint": bool(self.title_hint.isChecked()),
                "correction_suggestions": bool(self.correction_suggestions.isChecked())}


# =========================================================================== cleanup page
class CleanupPage(QWidget):
    """values(): ``ai_cleanup``. The API key is stored directly by :meth:`commit`."""

    def __init__(self, values: dict[str, Any]) -> None:
        require_qt()
        super().__init__()
        self.setObjectName("SettingsPage")
        from .settings_dialog import ToggleSwitch
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 12, 0)
        lay.setSpacing(12)
        lay.addWidget(_role(QLabel("LIMPEZA"), "heading"))
        self.enabled = ToggleSwitch(bool(values.get("ai_cleanup", False)))
        self.enabled.setAccessibleName("Limpeza com IA")
        lay.addLayout(_row("Limpeza com IA", self.enabled,
                           "Antes de inserir, corrige pontuação, números (“dois mil e vinte” → "
                           "“2020”) e autocorreções faladas (“às três, quer dizer, às quatro” → "
                           "“às quatro”)."))
        self.profile = QComboBox()
        for key, label in (("standard", "Natural"), ("professional", "Profissional"),
                           ("concise", "Conciso"), ("casual", "Casual")):
            self.profile.addItem(label, key)
        self.profile.setCurrentIndex(max(0, self.profile.findData(values.get("writing_profile", "standard"))))
        lay.addLayout(_row("Perfil de escrita", self.profile,
                           "Escolha o estilo usado na limpeza com IA."))
        self.templates = [dict(item) for item in values.get("personal_templates", [])
                          if isinstance(item, dict) and item.get("name") and item.get("content")]
        self.template_picker = QComboBox()
        self.template_picker.addItem("Nenhum modelo", "")
        for item in self.templates:
            self.template_picker.addItem(str(item["name"]), str(item["name"]))
        self.template_picker.setCurrentIndex(max(0, self.template_picker.findData(values.get("active_template", ""))))
        self.template_name, self.template_content = QLineEdit(), QTextEdit()
        self.template_name.setPlaceholderText("Nome do modelo")
        self.template_content.setPlaceholderText("Instruções pessoais")
        self.template_content.setAccessibleName("Instruções do modelo pessoal")
        self.template_content.setFixedHeight(88)
        self.template_picker.currentIndexChanged.connect(self._load_template)
        controls = QHBoxLayout()
        self.template_save, self.template_remove = QPushButton("Salvar instruções"), QPushButton("Excluir instruções")
        self.template_save.clicked.connect(lambda *_: self._save_template())
        self.template_remove.clicked.connect(lambda *_: self._remove_template())
        controls.addWidget(self.template_save); controls.addWidget(self.template_remove)
        lay.addLayout(_row("Modelo pessoal ativo", self.template_picker))
        lay.addLayout(_row("Nome", self.template_name))
        lay.addLayout(_row("Instruções", self.template_content))
        lay.addLayout(controls)
        self._load_template()

        privacy = _role(QLabel("Envia somente o TEXTO transcrito para a API do Claude (Anthropic). "
                               "O áudio nunca sai do seu computador. Se a API falhar ou demorar, o "
                               "texto original é inserido normalmente."), "caption", tone="warning")
        privacy.setWordWrap(True)
        lay.addWidget(privacy)

        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setMinimumWidth(260)
        self._had_key = ai_cleanup.has_api_key()
        self.key.setPlaceholderText("•••••••• (chave salva)" if self._had_key else "sk-ant-…")
        lay.addLayout(_row("Chave da API da Anthropic", self.key))
        if ai_cleanup.keyring_available():
            store = "Guardada no Gerenciador de Credenciais do Windows."
            tone = "success"
        else:
            store = ("Cofre de credenciais indisponível: a chave será guardada em texto no arquivo "
                     "de configurações do Ecoa (~/.ecoa/secrets.json).")
            tone = "warning"
        self.store_note = _role(QLabel(store + " Crie uma chave em console.anthropic.com."),
                                "caption", tone=tone)
        self.store_note.setWordWrap(True)
        lay.addWidget(self.store_note)
        self.btn_forget = QPushButton("Excluir chave salva")
        self.btn_forget.setProperty("variant", "ghost")
        self.btn_forget.setVisible(self._had_key)
        self.btn_forget.clicked.connect(lambda *_: self._forget())
        lay.addWidget(self.btn_forget, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addStretch(1)
        self._forget_pending = False

    def _forget(self) -> None:
        self._forget_pending = True
        self._had_key = False
        self.key.clear()
        self.key.setPlaceholderText("sk-ant-…")
        self.btn_forget.hide()

    def validate(self) -> str | None:
        if self.enabled.isChecked() and not self.key.text().strip() and not self._had_key:
            return "Limpeza com IA: informe a chave da API da Anthropic (ou desligue a opção)."
        return None

    def commit(self) -> None:
        """Called on Salvar: store / delete the key (never logged)."""
        new = self.key.text().strip()
        if new:
            ai_cleanup.set_api_key(new)
        elif self._forget_pending:
            ai_cleanup.set_api_key("")

    def values(self) -> dict[str, Any]:
        return {"ai_cleanup": bool(self.enabled.isChecked()),
                "writing_profile": str(self.profile.currentData() or "standard"),
                "personal_templates": [dict(item) for item in self.templates],
                "active_template": str(self.template_picker.currentData() or "")}

    def _load_template(self, *_args: Any) -> None:
        name = str(self.template_picker.currentData() or "")
        item = next((item for item in self.templates if item["name"] == name), None)
        self.template_name.setText(str(item["name"]) if item else "")
        self.template_content.setText(str(item["content"]) if item else "")
        self.template_remove.setEnabled(item is not None)

    def _save_template(self) -> None:
        name = self.template_name.text().strip()[:60]
        content = self.template_content.toPlainText().strip()[:2000]
        if not name or not content:
            return
        self.templates = [item for item in self.templates if item["name"] != name]
        self.templates.append({"name": name, "content": content})
        self.template_picker.blockSignals(True)
        self.template_picker.clear()
        self.template_picker.addItem("Nenhum modelo", "")
        for item in self.templates:
            self.template_picker.addItem(item["name"], item["name"])
        self.template_picker.setCurrentIndex(self.template_picker.findData(name))
        self.template_picker.blockSignals(False)
        self._load_template()

    def _remove_template(self) -> None:
        name = str(self.template_picker.currentData() or "")
        self.templates = [item for item in self.templates if item["name"] != name]
        self.template_picker.removeItem(self.template_picker.currentIndex())
        self.template_picker.setCurrentIndex(0)
        self._load_template()
