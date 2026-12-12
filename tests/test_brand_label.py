"""Tests for Signature and legacy wordmarks."""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtCore import Qt, QTimer
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication

    from chrysa.ui_apple.widgets import BrandLabel as AppleBrandLabel
    from chrysa.ui.widgets import BrandLabel as LegacyBrandLabel
    from chrysa.ui_apple import theme as apple_theme

    HAVE_QT = True
except ImportError:  # pragma: no cover
    HAVE_QT = False


@unittest.skipUnless(HAVE_QT, "PyQt6 not installed")
class TestBrandLabelAnimation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["chrysa-tests"])

    def test_signature_wordmark_uses_the_display_family(self):
        apple_theme.apply(self.app)
        label = AppleBrandLabel()
        self.assertEqual(label.font().family(), apple_theme.DISPLAY_FAMILY)
        self.assertEqual(label.text(), "Chrysa")
        self.assertGreaterEqual(label.sizeHint().height(), 32)

    def test_signature_wordmark_is_static_while_visible(self):
        apple_theme.apply(self.app)
        label = AppleBrandLabel("Cinematic Atelier")
        label.resize(label.sizeHint())
        label.show()
        self.addCleanup(label.close)
        self.assertEqual(label.findChildren(QTimer), [])
        before = label.grab()
        self.assertFalse(before.isNull())
        QTest.qWait(75)
        self.assertEqual(before.toImage(), label.grab().toImage())

    def test_legacy_wordmark_height(self):
        self.assertEqual(LegacyBrandLabel().height(), 34)

    def test_legacy_brand_label(self):
        label = LegacyBrandLabel()
        self.assertLessEqual(label._timer.interval(), 16)
        self.assertGreater(1000.0 / label._timer.interval(), 60.0)
        self.assertEqual(label._timer.timerType(), Qt.TimerType.PreciseTimer)

        label.show()
        self.assertTrue(label._timer.isActive())
        label.hide()
        self.assertFalse(label._timer.isActive())
