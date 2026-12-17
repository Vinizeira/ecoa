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

from .theme import MOTION, current_theme, mix, to_hex
from .ui_components import (
    QT_AVAILABLE,
    ease_in_out_sine,
    guarded,
    qcolor,
    require_qt,
    subscribe_weak,
    svg_pixmap,
)

if QT_AVAILABLE:
    from PyQt6.QtCore import (
        QEasingCurve,
        QEvent,
        QPropertyAnimation,
        QRectF,
        QSize,
        Qt,
        QTimer,
        QVariantAnimation,
        pyqtSignal,
    )
    from PyQt6.QtGui import QIcon, QKeySequence, QPainter
    from PyQt6.QtWidgets import (
        QApplication,
        QFrame,
        QGraphicsOpacityEffect,
        QHBoxLayout,
        QLabel,
        QPushButton,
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
        self.ts = 0.0                    # created_at of the stored entry (history key)
        self.final = False
        self._hover = 0.0
        self._settle = 1.0               # 1 = at rest; animates 0 -> 1 after a final lands
        self._enter_anim: QVariantAnimation | None = None
        self._focused = False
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
        self.btn_copy = _role(QPushButton("Copiar"), "copy")
        self.btn_copy.setToolTip("Copiar este trecho")
        self.btn_copy.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_copy.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_copy.setIconSize(QSize(14, 14))
        sp = self.btn_copy.sizePolicy()
        sp.setRetainSizeWhenHidden(True)             # appearing on hover must not shift the layout
        self.btn_copy.setSizePolicy(sp)
        self.btn_copy.hide()
        self.btn_copy.clicked.connect(lambda *_: self.copy_text())
        self._refresh_icons()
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
        self.body.installEventFilter(self)            # keyboard focus (selecting) also reveals "Copiar"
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
        self._reset_timer.timeout.connect(self._reset_copy)
        subscribe_weak(self._on_theme)

    # ------------------------------------------------------------------ content
    @property
    def text(self) -> str:
        return self.body.text()

    def set_partial(self, text: str) -> None:
        self.final = False
        self.body.setProperty("partial", "true")
        self.body.setText(text)
        self.time_label.setText("● ao vivo")
        self.time_label.setProperty("live", "true")
        self._repolish(self.time_label)
        self.lang_chip.hide()
        self._repolish(self.body)

    def set_final(self, text: str, ts: float | None, language: str | None) -> None:
        self.final = True
        self.ts = float(ts or 0.0)
        self.body.setProperty("partial", "false")
        self.body.setText(text)
        self.time_label.setProperty("live", "false")
        self.time_label.setText(time.strftime("%H:%M", time.localtime(ts or time.time())))
        self._repolish(self.time_label)
        if language:
            code = str(language).lower()
            self.lang_chip.setText(code.upper())
            self.lang_chip.setProperty("tone", code if code in ("pt", "en", "es") else "neutral")
            self._repolish(self.lang_chip)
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

    def _refresh_icons(self) -> None:
        col = to_hex(current_theme().rgba("text_secondary"))
        self._icon_copy = QIcon(svg_pixmap("copy", col, 14, self.devicePixelRatioF()))
        self._icon_check = QIcon(svg_pixmap("check", to_hex(current_theme().rgba("success")), 14,
                                            self.devicePixelRatioF()))
        self.btn_copy.setIcon(self._icon_check if self.btn_copy.text() == "Copiado" else self._icon_copy)

    def _reset_copy(self) -> None:
        self.btn_copy.setText("Copiar")
        self.btn_copy.setIcon(self._icon_copy)

    @guarded
    def copy_text(self) -> None:
        QApplication.clipboard().setText(self.body.text())
        self.btn_copy.setText("Copiado")
        self.btn_copy.setIcon(self._icon_check)
        self._reset_timer.start(1400)
        self.copied.emit(self.body.text())

    @guarded
    def eventFilter(self, obj: Any, event: Any) -> bool:  # noqa: N802
        if obj is self.body and self.final:
            if event.type() == QEvent.Type.FocusIn:
                self._focused = True
                self.btn_copy.show()
            elif (event.type() == QEvent.Type.KeyPress and event.matches(QKeySequence.StandardKey.Copy)
                  and self.body.hasSelectedText()):
                self.copied.emit(self.body.selectedText())      # Ctrl+C on a selection counts too
            elif event.type() == QEvent.Type.FocusOut:
                self._focused = False
                if self._hover < 0.05:
                    self.btn_copy.hide()
                self.update()
        return super().eventFilter(obj, event)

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
        self._refresh_icons()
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
        if not self._focused:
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
        fill = mix(fill, th.rgba("hover_bg"), self._hover * 0.8)             # clearly stronger on hover
        fill = mix(fill, th.rgba("accent_soft"), max(glow * 0.8, 0.0))
        border = mix(th.rgba("input_border"), th.rgba("accent_border"), max(self._hover * 0.85, glow))
        if self._focused:
            border = mix(border, th.rgba("accent"), 0.7)
        if not self.final:                                                   # the live card: cyan
            fill = mix(fill, th.rgba("accent_soft"), 0.55)
            border = th.rgba("accent_border")
        p.setBrush(qcolor(fill))
        p.setPen(qcolor(border))
        p.drawRoundedRect(rect, 12, 12)
        p.end()


# =========================================================================== HistoryList
class HistoryList(SmoothScrollArea):
    """Stack of :class:`HistoryCard` with a live partial card at the bottom."""

    contentChanged = pyqtSignal(bool)        # True when there is anything to show
    copied = pyqtSignal(str)
    keepRequested = pyqtSignal(float)        # created_at of a copied entry: exempt from auto-delete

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
        self._query = ""
        self._partial: HistoryCard | None = None
        self._finals: list[str] = []
        self.retain_until_clear = False

    # ------------------------------------------------------------------ API
    @property
    def last_final(self) -> str:
        return self._finals[-1] if self._finals else ""

    @property
    def finals(self) -> list[str]:
        return list(self._finals)

    def has_content(self) -> bool:
        return bool(self._cards) or self._partial is not None

    def set_filter(self, query: str) -> None:
        """Show only the cards whose text contains ``query`` (case-insensitive); empty = all."""
        self._query = (query or "").strip().lower()
        for card in self._cards:
            card.setVisible(not self._query or self._query in card.text.lower())

    def _new_card(self, uid: int) -> HistoryCard:
        card = HistoryCard(uid, self.widget())
        card.copied.connect(self.copied.emit)
        card.copied.connect(lambda _t, c=card: c.ts and self.keepRequested.emit(c.ts))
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
        if self._query:
            card.setVisible(self._query in text.lower())
        if not self.retain_until_clear:
            while len(self._cards) > self.MAX_CARDS:
                old = self._cards.pop(0)
                self._finals.pop(0)
                self._col.removeWidget(old)
                old.hide()
                old.deleteLater()
        if not had:
            self.contentChanged.emit(True)

    @guarded
    def remove_entries(self, stamps: Any) -> None:
        """Drop the final cards whose `ts` is in `stamps` (entries purged from the history)."""
        stamps = set(stamps)
        gone = [c for c in self._cards if c.ts in stamps]
        for c in gone:
            i = self._cards.index(c)
            self._cards.pop(i)
            self._finals.pop(i)
            self._col.removeWidget(c)
            c.hide()
            c.deleteLater()
        if gone and not self.has_content():
            self.contentChanged.emit(False)

    def _drop_partial(self) -> None:
        if self._partial is not None:
            self._col.removeWidget(self._partial)
            self._partial.hide()                      # deleteLater is deferred: never leave a ghost
            self._partial.deleteLater()
            self._partial = None

    @guarded
    def clear_all(self) -> None:
        had = self.has_content()
        self._drop_partial()
        for c in self._cards:
            self._col.removeWidget(c)
            c.hide()
            c.deleteLater()
        self._cards.clear()
        self._finals.clear()
        if had:
            self.contentChanged.emit(False)
