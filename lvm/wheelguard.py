"""App-wide wheel guard: sliders, combos and spin boxes only take the wheel while focused by a click;
otherwise the wheel scrolls the enclosing scroll area. Mark a widget with property wheelFree=True to exempt it
(preview scrubber) or wheelBlock=True to make it never react (collapsible headers)."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import (
    QAbstractScrollArea, QAbstractSlider, QAbstractSpinBox, QApplication, QComboBox, QScrollBar, QWidget,
)

_GUARDED = (QAbstractSlider, QComboBox, QAbstractSpinBox)


def _is_guarded(w) -> bool:
    if w.property("wheelBlock"):
        return True
    return isinstance(w, _GUARDED) and not isinstance(w, QScrollBar)


def guarded_ancestor(w):
    """Nearest guarded widget at or above w, without crossing window (popup/dialog) boundaries."""
    while w is not None:
        if _is_guarded(w):
            return w
        if w.isWindow():
            return None
        w = w.parentWidget()
    return None


def _scroll_area(w: QWidget):
    p = w.parentWidget()
    while p is not None:
        if isinstance(p, QAbstractScrollArea):
            return p
        p = p.parentWidget()
    return None


class WheelGuard(QObject):
    def eventFilter(self, obj, ev):
        t = ev.type()
        if not isinstance(obj, QWidget):
            return False
        if t in (QEvent.Polish, QEvent.Show):
            if isinstance(obj, _GUARDED) and obj.focusPolicy() == Qt.WheelFocus:
                obj.setFocusPolicy(Qt.StrongFocus)
            return False
        if t == QEvent.Wheel:
            return self._wheel(obj, ev)
        if t == QEvent.MouseButtonPress:
            self._click(obj)
            return False
        if t == QEvent.KeyPress and ev.key() == Qt.Key_Escape:
            fw = QApplication.focusWidget()
            if fw is not None and guarded_ancestor(fw) is not None and not fw.property("wheelFree"):
                fw.clearFocus()
                return True
        return False

    def _wheel(self, obj, ev) -> bool:
        w = guarded_ancestor(obj)
        if w is None or (w.property("wheelFree") and not w.property("wheelBlock")):
            return False
        if w.hasFocus() and not w.property("wheelBlock"):
            return False
        area = _scroll_area(w)
        if area is not None:
            vp = area.viewport()
            gp = ev.globalPosition()
            fwd = QWheelEvent(vp.mapFromGlobal(gp.toPoint()), gp, ev.pixelDelta(), ev.angleDelta(), ev.buttons(),
                              ev.modifiers(), ev.phase(), ev.inverted(), ev.source())
            QApplication.sendEvent(vp, fwd)
        ev.accept()
        return True

    def _click(self, obj):
        fw = QApplication.focusWidget()
        if fw is None or guarded_ancestor(fw) is None:
            return
        w = obj
        while w is not None:
            if w.focusPolicy() & Qt.ClickFocus:
                return  # Qt gives focus to w; focus moves on its own
            if w.isWindow():
                break
            w = w.parentWidget()
        fw.clearFocus()


def install_wheel_guard(app: QApplication) -> WheelGuard:
    g = WheelGuard(app)
    app.installEventFilter(g)
    app._wheel_guard = g  # keep a reference
    return g
