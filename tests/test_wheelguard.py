import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication, QComboBox, QScrollArea, QSlider, QSpinBox, QVBoxLayout, QWidget,
)

from lvm.wheelguard import install_wheel_guard
from lvm.widgets import Collapsible


def wheel(w, dy=-120):
    pos = QPointF(w.width() / 2, w.height() / 2)
    ev = QWheelEvent(pos, w.mapToGlobal(pos.toPoint()), QPoint(0, 0), QPoint(0, dy), Qt.NoButton,
                     Qt.NoModifier, Qt.NoScrollPhase, False)
    QApplication.sendEvent(w, ev)


class WheelGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        install_wheel_guard(cls.app)

    def setUp(self):
        content = QWidget()
        v = QVBoxLayout(content)
        self.head = Collapsible("Head", True)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 100)
        self.slider.setValue(50)
        self.combo = QComboBox()
        self.combo.addItems(["a", "b", "c"])
        self.combo.setCurrentIndex(1)
        self.spin = QSpinBox()
        self.spin.setValue(5)
        self.scrub = QSlider(Qt.Horizontal)
        self.scrub.setProperty("wheelFree", True)
        self.scrub.setValue(0)
        for w in (self.head, self.slider, self.combo, self.spin, self.scrub):
            v.addWidget(w)
        v.addWidget(QWidget(minimumHeight=1500))
        self.area = QScrollArea()
        self.area.setWidgetResizable(True)
        self.area.setWidget(content)
        self.area.resize(300, 300)
        self.area.show()
        self.app.processEvents()

    def tearDown(self):
        self.area.close()

    def test_unfocused_ignores_and_scrolls(self):
        bar = self.area.verticalScrollBar()
        for w, get in ((self.slider, self.slider.value), (self.combo, self.combo.currentIndex),
                       (self.spin, self.spin.value), (self.head.btn, None)):
            before = bar.value()
            val = get() if get else None
            wheel(w)
            self.assertEqual(get() if get else None, val)
            self.assertGreater(bar.value(), before)

    def test_no_focus_from_hover(self):
        self.assertEqual(self.slider.focusPolicy(), Qt.StrongFocus)
        self.assertEqual(self.combo.focusPolicy(), Qt.StrongFocus)
        self.assertEqual(self.spin.focusPolicy(), Qt.StrongFocus)

    def test_focused_widget_takes_wheel(self):
        bar = self.area.verticalScrollBar()
        self.slider.setFocus()
        self.combo.setFocus()
        before, v = bar.value(), self.combo.currentIndex()
        wheel(self.combo)
        self.assertNotEqual(self.combo.currentIndex(), v)
        self.assertEqual(bar.value(), before)
        self.slider.setFocus()
        v = self.slider.value()
        wheel(self.slider)
        self.assertNotEqual(self.slider.value(), v)

    def test_esc_and_empty_click_clear_focus(self):
        self.slider.setFocus()
        self.assertTrue(self.slider.hasFocus())
        QTest.keyClick(self.slider, Qt.Key_Escape)
        self.assertFalse(self.slider.hasFocus())
        self.slider.setFocus()
        QTest.mouseClick(self.area.widget().children()[0] and self.area.viewport(), Qt.LeftButton)
        self.assertFalse(self.slider.hasFocus())

    def test_scrubber_exempt(self):
        v = self.scrub.value()
        wheel(self.scrub, 120)
        self.assertNotEqual(self.scrub.value(), v)

    def test_keyboard_still_works(self):
        self.slider.setFocus()
        QTest.keyClick(self.slider, Qt.Key_Right)
        self.assertEqual(self.slider.value(), 51)


if __name__ == "__main__":
    unittest.main()
