import os
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QDateTime, Qt

import main_window as ui


class MarketHoursTests(unittest.TestCase):
    def test_regular_hours(self):
        for stamp, expected in [
            ("2026-07-06T09:29", set()),
            ("2026-07-06T09:30", {"A", "港"}),
            ("2026-07-06T11:30", {"港"}),
            ("2026-07-06T12:00", set()),
            ("2026-07-06T13:00", {"A", "港"}),
            ("2026-07-06T15:00", {"港"}),
            ("2026-07-06T16:00", set()),
            ("2026-07-06T21:30", {"美"}),
            ("2026-07-11T03:59", {"美"}),
            ("2026-07-11T04:00", set()),
            ("2026-07-11T10:00", set()),
            ("2026-07-12T23:00", set()),
            ("2026-12-07T21:30", set()),
            ("2026-12-07T22:30", {"美"}),
        ]:
            with self.subTest(stamp=stamp):
                now = QDateTime.fromString(stamp + ":00+08:00", Qt.ISODate)
                self.assertEqual(ui._open_markets(now), expected)


class MarketRefreshTests(unittest.TestCase):
    def setUp(self):
        class Window:
            _refresh_targets = ui.FloatingTickerWindow._refresh_targets
            refresh_quotes = ui.FloatingTickerWindow.refresh_quotes
            _on_worker_finished = ui.FloatingTickerWindow._on_worker_finished
            _effective_refresh_ms = ui.FloatingTickerWindow._effective_refresh_ms

        w = self.window = Window()
        w.cfg = {"stocks": [{"market": m} for m in ("指", "板", "港", "美")]}
        w.isVisible = Mock(return_value=True)
        w._quote_cache = {}
        w._worker = w._turnover_cache = None
        w._pending_refresh = w._pending_manual = w._pending_force_full = False
        w._on_quotes_ready = Mock()
        w._should_full_trend_refresh = Mock(return_value=False)
        market = patch.object(ui, "_open_markets", return_value=set())
        worker = patch.object(ui, "QuoteFetchWorker")
        self.opened = market.start()
        self.worker = worker.start()
        self.addCleanup(market.stop)
        self.addCleanup(worker.stop)

    def test_idle_and_reopen(self):
        w = self.window
        w.refresh_quotes(force_full=True)
        w.refresh_quotes()
        self.worker.assert_not_called()
        self.opened.return_value = {"A"}
        self.assertEqual(w._effective_refresh_ms(), 5000)
        w.refresh_quotes()
        self.assertEqual(self.worker.call_args.args[0], w.cfg["stocks"][:2])
        self.assertTrue(self.worker.call_args.kwargs["fetch_turnover"])

    def test_hk_only_during_mainland_lunch(self):
        self.opened.return_value = {"港"}
        self.window.refresh_quotes()
        self.assertEqual(self.worker.call_args.args[0], [{"market": "港"}])
        self.assertFalse(self.worker.call_args.kwargs["fetch_turnover"])

    def test_automatic_queue_rechecks_market_at_close(self):
        w = self.window
        self.opened.return_value = {"A"}
        w.refresh_quotes()
        w.refresh_quotes()
        self.opened.return_value = set()
        w._on_worker_finished()
        self.worker.assert_called_once()

    def test_manual_refresh_survives_queue_and_hidden_tray(self):
        w = self.window
        w.isVisible.return_value = False
        w._worker = Mock()
        w.refresh_quotes(force_full=True, manual=True)
        self.worker.assert_not_called()
        w._on_worker_finished()
        self.assertEqual(self.worker.call_args.args[0], w.cfg["stocks"])
        self.assertTrue(self.worker.call_args.kwargs["fetch_turnover"])
        self.assertTrue(self.worker.call_args.kwargs["full_trend_refresh"])
