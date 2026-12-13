import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QSettings
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QColorDialog

from lvm import colordialog


class ColorDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ini = QSettings(os.path.join(self.tmp.name, "s.ini"), QSettings.IniFormat)

    def tearDown(self):
        self.tmp.cleanup()

    def test_non_native_with_initial_colour(self):
        d = colordialog.make_dialog(None, "#336699", alpha=True, settings=self.ini)
        self.assertTrue(d.testOption(QColorDialog.DontUseNativeDialog))
        self.assertTrue(d.testOption(QColorDialog.ShowAlphaChannel))
        self.assertEqual(d.currentColor().name(), "#336699")
        d2 = colordialog.make_dialog(None, "#000000", settings=self.ini)
        self.assertFalse(d2.testOption(QColorDialog.ShowAlphaChannel))

    def test_pick_returns_chosen_colour_and_saves_custom(self):
        def fake_exec(dlg):
            assert dlg.testOption(QColorDialog.DontUseNativeDialog)
            dlg.setCurrentColor(QColor("#FF0000"))
            QColorDialog.setCustomColor(0, QColor("#00FF00"))
            return QColorDialog.Accepted

        with mock.patch.object(QColorDialog, "exec", fake_exec):
            c = colordialog.pick_color(None, "#112233", settings=self.ini)
        self.assertEqual(c.name(), "#ff0000")
        self.assertTrue(self.ini.value("customColors/0"))

    def test_cancel_returns_none(self):
        with mock.patch.object(QColorDialog, "exec", lambda dlg: QColorDialog.Rejected):
            self.assertIsNone(colordialog.pick_color(None, "#112233", settings=self.ini))


if __name__ == "__main__":
    unittest.main()
