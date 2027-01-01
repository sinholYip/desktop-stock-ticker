"""用真实 Qt 窗口和模拟屏幕布局验证贴边恢复，无需切换桌面分辨率。"""

import os
import sys
import unittest
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QObject, QPoint, QRect, Signal
from PySide6.QtWidgets import QApplication

import main_window as ui
from config import DEFAULT_CONFIG


class Screen(QObject):
    geometryChanged = Signal(QRect)
    availableGeometryChanged = Signal(QRect)

    def __init__(self, name, x):
        super().__init__()
        self._name = name
        self.rect = QRect(x, 0, 2560, 1440)

    def name(self):
        return self._name

    def geometry(self):
        return QRect(self.rect)

    def availableGeometry(self):
        return self.rect.adjusted(0, 0, 0, -48)


class WindowRestoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.primary = Screen("main", 0)
        self.secondary = Screen("left", -2560)
        self.screens = [self.primary, self.secondary]
        self.original = QRect(2358, 1106, 202, 285)
        cfg = deepcopy(DEFAULT_CONFIG)
        cfg.update(window_x=2358, window_y=1106, window_width=202, window_height=285,
                   docked_edge="right", auto_switch_group=False)
        patches = ExitStack()
        self.addCleanup(patches.close)
        patches.enter_context(patch.multiple(
            ui, sys=SimpleNamespace(platform="offscreen"), load_config=lambda: cfg,
            save_config=lambda _: None, is_win11_or_newer=lambda: False,
            get_hidden_taskbar_owner=lambda: None, QCursor=SimpleNamespace(pos=lambda: QPoint(600, 400)),
        ))
        patches.enter_context(patch.multiple(
            QApplication, screens=lambda: self.screens, primaryScreen=lambda: self.primary,
            screenAt=lambda pos: next((s for s in self.screens if s.rect.contains(pos)), None),
        ))
        patches.enter_context(patch.multiple(
            ui.FloatingTickerWindow, _setup_tray=lambda _: None, _setup_hotkey=lambda _: None,
            refresh_quotes=lambda *args, **kwargs: None,
        ))
        self.window = ui.FloatingTickerWindow()
        self.window.show()
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.hide)

    def collapse(self):
        w = self.window
        w._expand_grace_until = 0
        w._try_collapse_to_edge()
        w._edge_anim.setCurrentTime(w._edge_anim.duration())
        self.assertTrue(w._edge_collapsed)

    def settle(self):
        timer = self.window._screen_settle_timer
        self.assertTrue(timer.isActive())
        timer.stop()
        timer.timeout.emit()

    def test_temporary_resolution_does_not_replace_dock_position(self):
        w = self.window
        self.collapse()
        self.primary.rect = QRect(0, 0, 1920, 1080)
        self.primary.geometryChanged.emit(self.primary.rect)
        w._poll_cursor_for_edge_expand()
        self.assertEqual(w._expanded_geom, self.original)
        self.settle()
        self.assertTrue(self.primary.availableGeometry().contains(w._expanded_geom))
        self.primary.rect = QRect(0, 0, 2560, 1440)
        self.primary.geometryChanged.emit(self.primary.rect)
        w._activate_from_external()
        self.settle()
        self.assertEqual(w.geometry(), self.original)

    def test_reconnect_negative_coordinate_screen(self):
        w = self.window
        w.move(-2560, 510)
        w._drag_pos = QPoint(5, 5)
        w.mouseReleaseEvent(None)
        self.collapse()
        self.screens.remove(self.secondary)
        w._poll_cursor_for_edge_expand()
        self.assertEqual(w.pos(), QPoint(-2560, 510))
        self.settle()
        self.assertEqual(w.pos(), QPoint(0, 510))
        self.screens.append(self.secondary)
        w._schedule_screen_restore()
        self.settle()
        self.assertEqual(w.pos(), QPoint(-2560, 510))

    def test_hidden_window_restores_before_show(self):
        w = self.window
        w._hide_to_tray()
        w.move(880, 620)
        w._activate_from_external()
        self.assertEqual(w.geometry(), self.original)

    def test_visible_window_far_from_edge_does_not_snap_back(self):
        w = self.window
        w.move(880, 620)
        w._activate_from_external()
        w._expand_grace_until = 0
        w._try_collapse_to_edge()
        self.assertIsNone(w._docked_edge)
        self.assertEqual(w.pos(), QPoint(880, 620))

    def test_tray_interrupts_expansion_without_saving_partial_frame(self):
        w = self.window
        self.collapse()
        w._expand_from_edge()
        w._edge_anim.setCurrentTime(10)
        w._save_window_geom_to_cfg()
        self.assertEqual((w.cfg["window_x"], w.cfg["window_width"]), (2358, 202))
        w._activate_from_external()
        self.assertFalse(w._edge_animating)
        self.assertTrue(w.card.isVisible())
        self.assertEqual(w.geometry(), self.original)

    def test_relocated_strip_does_not_animate_across_desktop(self):
        w = self.window
        self.collapse()
        w.move(-2560, 500)
        w._expand_from_edge()
        self.assertFalse(w._edge_animating)
        self.assertEqual(w.geometry(), self.original)

    def test_drag_away_during_screen_change_overrides_old_position(self):
        w = self.window
        self.primary.geometryChanged.emit(self.primary.rect)
        w._drag_pos = QPoint(5, 5)
        w.move(880, 620)
        self.settle()
        w.mouseReleaseEvent(None)
        self.settle()
        w._hide_to_tray()
        w._activate_from_external()
        self.assertIsNone(w._docked_edge)
        self.assertEqual(w.pos(), QPoint(880, 620))

    def test_animation_stays_on_edge_and_never_applies_stopped_frames(self):
        w = self.window
        with patch.object(w, "setGeometry", wraps=w.setGeometry) as apply_rect:
            for _ in range(3):
                self.collapse()
                apply_rect.reset_mock()
                w._expand_from_edge()
                for call in apply_rect.call_args_list:
                    self.assertEqual(call.args[0].width(), w.EDGE_STRIP_THICKNESS)
                for ms in range(1, w._edge_anim.duration(), 5):
                    w._edge_anim.setCurrentTime(ms)
                    self.assertEqual(w.geometry().right(), self.original.right())
                w._edge_anim.setCurrentTime(w._edge_anim.duration())
                self.assertEqual(w.geometry(), self.original)
