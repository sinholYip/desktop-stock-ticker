"""验证弹窗清理，以及主窗口在搜索、切组、托盘恢复和跨日时的行情刷新。"""

import gc
import os
import sys
import time
import unittest
import weakref
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QThread, Signal
from PySide6.QtWidgets import QApplication

import main_window as ui
from config import DEFAULT_CONFIG
import widgets.hotkey_dialog as hotkey_dialog
import widgets.search_dialog as search_dialog


class SlowSearchWorker(QThread):
    finished_with_results = Signal(int, list)

    def run(self) -> None:
        time.sleep(0.4)


class OffscreenWindowTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        cfg = deepcopy(DEFAULT_CONFIG)
        cfg["auto_switch_group"] = False
        patches = ExitStack()
        self.addCleanup(patches.close)
        patches.enter_context(patch.multiple(
            ui, sys=SimpleNamespace(platform="offscreen"), load_config=lambda: cfg,
            save_config=lambda _: None, is_win11_or_newer=lambda: False,
            get_hidden_taskbar_owner=lambda: None, QCursor=SimpleNamespace(pos=lambda: QPoint(600, 400)),
        ))
        patches.enter_context(patch.multiple(
            QApplication, screens=lambda: [], primaryScreen=lambda: None, screenAt=lambda _pos: None,
        ))
        self.worker = patches.enter_context(patch.object(ui, "QuoteFetchWorker"))
        self.markets = patches.enter_context(patch.object(ui, "_open_markets", return_value=set()))
        patches.enter_context(patch.multiple(
            ui.FloatingTickerWindow, _setup_tray=lambda _: None, _setup_hotkey=lambda _: None,
        ))
        patches.enter_context(patch.object(search_dialog, "is_win11_or_newer", lambda: False))
        patches.enter_context(patch.object(hotkey_dialog, "is_win11_or_newer", lambda: False))
        self.window = ui.FloatingTickerWindow()
        self.window.show()
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.hide)
        self.flush_deletes()

    def flush_deletes(self):
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.app.processEvents()

    def count_dialog_children(self, dialog_cls):
        return sum(isinstance(child, dialog_cls) for child in self.window.children())

    def wait_until(self, predicate, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return True
            time.sleep(0.01)
        self.app.processEvents()
        return predicate()


class MarketLifecycleTests(OffscreenWindowTestCase):
    def test_search_keeps_original_group_until_close(self):
        w = self.window
        w.cfg["auto_switch_group"] = True
        cn, _, us = w.cfg["groups"]
        original = cn["stocks"][0]
        us["stocks"].append(deepcopy(original))
        before = deepcopy(us["stocks"])
        added = {"secid": "1.600000", "code": "600000", "name": "浦发银行", "market": "A"}

        def interact(dialog):
            w._on_refresh_timer()
            dialog.stock_removed.emit(original["secid"])
            dialog.stock_added.emit(added)
            return 0

        with patch.object(w, "_current_schedule_slot", return_value="us"), patch.object(
            search_dialog.SearchStockDialog, "exec", interact
        ):
            w.open_search_dialog()
        self.assertEqual(us["stocks"], before)
        self.assertNotIn(original, cn["stocks"])
        self.assertIn(added, cn["stocks"])
        self.assertEqual(w.cfg["active_group_id"], "us")

    def test_midnight_preserves_last_price_across_group_changes(self):
        w = self.window
        item = w.cfg["stocks"][0]
        sid = item["secid"]
        quote = ui.StockQuote(**item, price=123.45, pre_close=120)
        w._on_quotes_ready({sid: quote}, None)
        price = w._rows[sid].price_label.text()
        self.assertNotEqual(price, "--")
        w._last_calendar_date = "20000101"
        w._on_refresh_timer()
        w._switch_group("board")
        w._switch_group("cn")
        self.assertEqual(w._rows[sid].price_label.text(), price)
        self.worker.assert_not_called()
        self.markets.return_value = {"A"}
        w._on_refresh_timer()
        self.assertTrue(self.worker.call_args.kwargs["full_trend_refresh"])

    def test_tray_restore_switches_before_requesting_quotes(self):
        w = self.window
        w._hide_to_tray()
        w.cfg["auto_switch_group"] = True
        self.markets.return_value = {"美"}
        with patch.object(w, "_current_schedule_slot", return_value="us"):
            w._activate_from_external()
        self.assertEqual(w.cfg["active_group_id"], "us")
        self.assertEqual(w._timer.interval(), 5000)
        self.worker.assert_called_once()
        self.assertEqual(self.worker.call_args.args[0], w.cfg["stocks"])
        self.assertFalse(w._pending_refresh)

    def test_first_show_requests_quotes_once(self):
        self.window.hide()
        self.markets.return_value = {"A"}
        with patch.object(ui, "load_config", return_value=deepcopy(self.window.cfg)):
            w = ui.FloatingTickerWindow()
        self.addCleanup(w.deleteLater)
        self.addCleanup(w.hide)
        w.show()
        self.wait_until(lambda: w._pending_refresh, timeout=0.08)
        self.assertTrue(self.worker.call_args.kwargs["full_trend_refresh"])
        w._on_worker_finished()
        self.worker.assert_called_once()

    def test_native_restore_while_qt_still_visible_honors_manual_override(self):
        w = self.window
        w.cfg["auto_switch_group"] = True
        with patch.object(w, "_current_schedule_slot", return_value="us"), patch.object(
            ui, "is_win32_window_actually_visible", return_value=False
        ):
            w._switch_group("board", manual=True)
            w._activate_from_external()
            self.assertEqual(w.cfg["active_group_id"], "board")
            w._last_calendar_date = "20000101"
            w._activate_from_external()
            self.assertEqual(w.cfg["active_group_id"], "us")
        self.worker.assert_not_called()


class DialogCleanupTests(OffscreenWindowTestCase):
    def test_search_dialog_is_released_after_each_open(self):
        dialog_cls = search_dialog.SearchStockDialog
        with patch.object(dialog_cls, "exec", return_value=0):
            for _ in range(4):
                self.window.open_search_dialog()
        self.flush_deletes()
        gc.collect()
        self.assertEqual(self.count_dialog_children(dialog_cls), 0)
        self.assertIsNone(self.window._active_dialog)

    def test_hotkey_dialog_is_released_after_each_open(self):
        dialog_cls = hotkey_dialog.HotkeySettingsDialog
        with patch.object(dialog_cls, "exec", return_value=ui.QDialog.Rejected):
            for _ in range(3):
                self.window.open_hotkey_dialog()
        self.flush_deletes()
        gc.collect()
        self.assertEqual(self.count_dialog_children(dialog_cls), 0)
        self.assertIsNone(self.window._active_dialog)

    def test_group_dialogs_are_released_after_create_and_rename(self):
        dialog_cls = ui.GroupNameDialog
        with patch.object(dialog_cls, "exec", return_value=ui.QDialog.Rejected):
            for _ in range(3):
                self.window._create_new_group()
            self.window._rename_group(self.window.cfg["groups"][0]["id"])
        self.flush_deletes()
        gc.collect()
        self.assertEqual(self.count_dialog_children(dialog_cls), 0)
        self.assertIsNone(self.window._active_dialog)

    def test_running_search_worker_does_not_keep_closed_dialog_alive(self):
        dialog = search_dialog.SearchStockDialog(
            existing_secids=set(), existing_board_names={}, group_name="自选",
            theme=self.window._theme, parent=self.window,
        )
        worker = SlowSearchWorker()
        active_workers = dialog._active_workers
        worker.finished_with_results.connect(lambda *_: None)
        dialog._track_worker(worker)
        worker.start()
        self.assertTrue(self.wait_until(worker.isRunning))
        dialog._shutdown_pending()
        ref = weakref.ref(dialog)
        dialog.deleteLater()
        self.flush_deletes()
        del dialog
        gc.collect()
        self.assertIsNone(ref())
        self.assertTrue(worker.isRunning())
        self.assertTrue(self.wait_until(lambda: not worker.isRunning()))
        self.assertTrue(self.wait_until(lambda: worker not in active_workers))
        self.assertTrue(self.wait_until(lambda: worker not in search_dialog._ORPHAN_SEARCH_WORKERS))
        self.flush_deletes()


if __name__ == "__main__":
    unittest.main()
