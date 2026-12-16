"""
Transcript history for the docked window: one *card* per utterance.

* :class:`HistoryCard`  - timestamp + language chip + copy button (appears on hover) and the
  text in a selectable label (select with the mouse, Ctrl+C copies the selection).
  Cards are painted by hand so hover / "settle" confirmations blend colours smoothly and
  idle cards cost nothing (no timers: animations are one-shot QVariantAnimations).
* :class:`HistoryList`  - scroll area that stacks the cards, keeps the live *partial* card
  at the bottom (it turns into the final card in place, no flicker), auto-follows new text
  unless the user scrolled up, and slides/fades new cards in.
* :class:`SmoothScrollArea` - animated wheel scrolling + stick-to-bottom (moved here from
  windows.py, which re-exports it).
"""
from __future__ import annotations

import time
from typing import Any

from .theme import MOTION, current_theme, mix
from .ui_components import (
    QT_AVAILABLE,
    IconButton,
    ease_in_out_sine,
    guarded,
    qcolor,
    require_qt,
    subscribe_weak,
)

if QT_AVAILABLE:
    from PyQt6.QtCore import QEasingCurve, QPropertyAnimation, QRectF, Qt, QTimer, QVariantAnimation, pyqtSignal
    from PyQt6.QtGui import QPainter
    from PyQt6.QtWidgets import (
        QApplication,
        QFrame,
        QGraphicsOpacityEffect,
        QHBoxLayout,
        QLabel,
        QScrollArea,
        QSizePolicy,
        QVBoxLayout,
        QWidget,
    )
else:  # pragma: no cover
    class QWidget:  # type: ignore[no-redef]
        pass

    class QFrame(QWidget):  # type: ignore[no-redef]
        pass

    class QScrollArea(QWidget):  # type: ignore[no-redef]
        pass

    def pyqtSignal(*_a: Any, **_k: Any) -> Any:  # type: ignore[no-redef]
        return None


# =========================================================================== SmoothScrollArea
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


# =========================================================================== HistoryCard
def _role(widget: "QWidget", role: str, **props: str) -> "QWidget":
    widget.setProperty("role", role)
    for k, v in props.items():
        widget.setProperty(k, v)
    return widget


class HistoryCard(QFrame):
    """One utterance: header (time · language · copy) + selectable text."""

    copied = pyqtSignal(str)

    def __init__(self, uid: int, parent: "QWidget | None" = None) -> None:
        require_qt()
        super().__init__(parent)
        self.uid = uid
        self.final = False
        self._hover = 0.0
        self._settle = 1.0               # 1 = at rest; animates 0 -> 1 after a final lands
        self._enter_anim: QVariantAnimation | None = None
        self.setObjectName("HistoryCard")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 8, 8, 12)
        lay.setSpacing(4)
        head = QHBoxLayout()
        head.setSpacing(8)
        self.time_label = _role(QLabel(""), "muted")
        self.lang_chip = _role(QLabel(""), "chip", tone="neutral", size="small")
        self.lang_chip.hide()
        self.btn_copy = IconButton("copy", "Copiar este trecho", self, size=24, icon_size=14)
        sp = self.btn_copy.sizePolicy()
        sp.setRetainSizeWhenHidden(True)             # appearing on hover must not shift the layout
        self.btn_copy.setSizePolicy(sp)
        self.btn_copy.hide()
        self.btn_copy.clicked.connect(lambda *_: self.copy_text())
        head.addWidget(self.time_label)
        head.addWidget(self.lang_chip)
        head.addStretch(1)
        head.addWidget(self.btn_copy)
        lay.addLayout(head)

        self.body = _role(QLabel(""), "body")
        self.body.setWordWrap(True)
        self.body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse
                                          | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        self.body.setCursor(Qt.CursorShape.IBeamCursor)
        self.body.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        lay.addWidget(self.body)

        self._hover_anim = QVariantAnimation(self)
        self._hover_anim.setDuration(MOTION["fast"])
        self._hover_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._hover_anim.valueChanged.connect(self._on_hover)
        self._settle_anim = QVariantAnimation(self)
        self._settle_anim.setDuration(MOTION["settle"])
        self._settle_anim.setStartValue(0.0)
        self._settle_anim.setEndValue(1.0)
        self._settle_anim.valueChanged.connect(self._on_settle)
        self._reset_timer = QTimer(self)
        self._reset_timer.setSingleShot(True)
        self._reset_timer.timeout.connect(lambda: self.btn_copy.set_icon("copy", "Copiar este trecho"))
        subscribe_weak(self._on_theme)

    # ------------------------------------------------------------------ content
    @property
    def text(self) -> str:
        return self.body.text()

    def set_partial(self, text: str) -> None:
        self.final = False
        self.body.setProperty("partial", "true")
        self.body.setText(text)
        self.time_label.setText("ao vivo")
        self.lang_chip.hide()
        self._repolish(self.body)

    def set_final(self, text: str, ts: float | None, language: str | None) -> None:
        self.final = True
        self.body.setProperty("partial", "false")
        self.body.setText(text)
        self.time_label.setText(time.strftime("%H:%M", time.localtime(ts or time.time())))
        if language:
            self.lang_chip.setText(str(language).upper())
            self.lang_chip.show()
        else:
            self.lang_chip.hide()
        self._repolish(self.body)

    @staticmethod
    def _repolish(w: "QWidget") -> None:
        st = w.style()
        st.unpolish(w)
        st.polish(w)
        w.update()

    @guarded
    def copy_text(self) -> None:
        QApplication.clipboard().setText(self.body.text())
        self.btn_copy.set_icon("check", "Copiado!")
        self._reset_timer.start(1400)
        self.copied.emit(self.body.text())

    # ------------------------------------------------------------------ animation
    def play_enter(self) -> None:
        """Fade + 12 px slide-in, one-shot (the opacity effect is removed when done)."""
        eff = QGraphicsOpacityEffect(self)
        eff.setOpacity(0.0)
        self.setGraphicsEffect(eff)
        base = self.contentsMargins()
        anim = QVariantAnimation(self)
        anim.setDuration(MOTION["base"])
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)

        def step(v: Any) -> None:
            t = float(v)
            eff.setOpacity(t)
            self.setContentsMargins(0, int(round((1.0 - t) * 12)), 0, 0)

        def done() -> None:
            self.setGraphicsEffect(None)
            self.setContentsMargins(base)
            self._enter_anim = None

        anim.valueChanged.connect(step)
        anim.finished.connect(done)
        self._enter_anim = anim
        anim.start()

    def play_settle(self) -> None:
        self._settle_anim.stop()
        self._settle_anim.start()

    @guarded
    def _on_hover(self, v: Any) -> None:
        self._hover = float(v)
        self.update()

    @guarded
    def _on_settle(self, v: Any) -> None:
        self._settle = float(v)
        self.update()

    def _on_theme(self, _t: Any) -> None:
        self.update()

    # ------------------------------------------------------------------ events
    @guarded
    def enterEvent(self, event: Any) -> None:  # noqa: N802
        self._hover_anim.stop()
        self._hover_anim.setStartValue(self._hover)
        self._hover_anim.setEndValue(1.0)
        self._hover_anim.start()
        if self.final:
            self.btn_copy.show()
        super().enterEvent(event)

    @guarded
    def leaveEvent(self, event: Any) -> None:  # noqa: N802
        self._hover_anim.stop()
        self._hover_anim.setStartValue(self._hover)
        self._hover_anim.setEndValue(0.0)
        self._hover_anim.start()
        self.btn_copy.hide()
        super().leaveEvent(event)

    @guarded
    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        th = current_theme()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        rect.setTop(rect.top() + self.contentsMargins().top())
        glow = 1.0 - ease_in_out_sine(self._settle)          # 1 right after a final, -> 0
        bg = th.rgba("input_bg")
        hover_bg = th.rgba("hover_bg")
        fill = mix(bg, hover_bg, self._hover)
        fill = mix(fill, th.rgba("accent_soft"), glow * 0.8)
        border = mix(th.rgba("input_border"), th.rgba("accent_border"), max(self._hover * 0.6, glow))
        if not self.final:
            border = mix(border, th.rgba("input_border"), 0.4)
        p.setBrush(qcolor(fill))
        p.setPen(qcolor(border))
        p.drawRoundedRect(rect, 12, 12)
        p.end()


# =========================================================================== HistoryList
class HistoryList(SmoothScrollArea):
    """Stack of :class:`HistoryCard` with a live partial card at the bottom."""

    contentChanged = pyqtSignal(bool)        # True when there is anything to show
    copied = pyqtSignal(str)

    MAX_CARDS = 300

    def __init__(self, parent: "QWidget | None" = None) -> None:
        require_qt()
        super().__init__(parent)
        content = QWidget()
        content.setObjectName("HistoryContent")
        self._col = QVBoxLayout(content)
        self._col.setContentsMargins(0, 4, 12, 4)     # right gap keeps cards clear of the scrollbar
        self._col.setSpacing(8)
        self._col.addStretch(1)
        self.setWidget(content)
        self._cards: list[HistoryCard] = []
        self._partial: HistoryCard | None = None
        self._finals: list[str] = []

    # ------------------------------------------------------------------ API
    @property
    def last_final(self) -> str:
        return self._finals[-1] if self._finals else ""

    @property
    def finals(self) -> list[str]:
        return list(self._finals)

    def has_content(self) -> bool:
        return bool(self._cards) or self._partial is not None

    def _new_card(self, uid: int) -> HistoryCard:
        card = HistoryCard(uid, self.widget())
        card.copied.connect(self.copied.emit)
        self._col.insertWidget(self._col.count() - 1, card)       # before the trailing stretch
        card.play_enter()
        return card

    @guarded
    def set_partial(self, uid: int, text: str) -> None:
        text = (text or "").strip()
        if not text:
            return
        had = self.has_content()
        if self._partial is None or self._partial.uid != uid:
            self._drop_partial()
            self._partial = self._new_card(uid)
        self._partial.set_partial(text)
        if not had:
            self.contentChanged.emit(True)

    @guarded
    def commit_final(self, uid: int, text: str, language: str | None = None,
                     ts: float | None = None) -> None:
        text = (text or "").strip()
        had = self.has_content()
        card = self._partial if (self._partial is not None and self._partial.uid == uid) else None
        if not text:                                   # silence / filtered: remove the grey preview
            if card is not None:
                self._drop_partial()
                if had and not self.has_content():
                    self.contentChanged.emit(False)
            return
        if card is None:
            self._drop_partial()
            card = self._new_card(uid)
        else:
            self._partial = None
        card.set_final(text, ts, language)
        card.play_settle()
        self._cards.append(card)
        self._finals.append(text)
        while len(self._cards) > self.MAX_CARDS:
            old = self._cards.pop(0)
            self._finals.pop(0)
            old.deleteLater()
        if not had:
            self.contentChanged.emit(True)

    def _drop_partial(self) -> None:
        if self._partial is not None:
            self._col.removeWidget(self._partial)
            self._partial.deleteLater()
            self._partial = None

    @guarded
    def clear_all(self) -> None:
        had = self.has_content()
        self._drop_partial()
        for c in self._cards:
            self._col.removeWidget(c)
            c.deleteLater()
        self._cards.clear()
        self._finals.clear()
        if had:
            self.contentChanged.emit(False)
