from datetime import datetime
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from worktime.activity import ActivityTotals
from worktime.ledger import WorkLedger
from worktime.monitor import WorkMonitor


SHEET = {"app": "Excel", "kind": "file", "name": "计划.xlsx"}
WEB = {"app": "Edge", "kind": "website", "name": "example.org"}


class ActivityTests(unittest.TestCase):
    def test_counts_focus_entries_per_app_and_item_and_ranks_dwell(self):
        totals = ActivityTotals({})
        wall = datetime(2026, 11, 25, 13).timestamp()
        day = datetime.fromtimestamp(wall).date().isoformat()
        other = {**SHEET, "name": "预算.xlsx"}
        # 90 s on the plan, 66 s on the budget and 9 s on the website.
        segments = [(SHEET, 45), (other, 66), (SHEET, 45), (WEB, 9)]
        tick = 0
        for sample, length in segments:
            for _ in range(length):
                totals.observe(tick, wall + tick, sample)
                tick += 1
        totals.observe(tick, wall + tick, {**WEB, "app": "Chrome"})
        self.assertEqual(totals.current(tick)["app"], "Chrome")
        summary = totals.rankings(day)
        self.assertEqual([(i["seconds"], i["visits"], i["important"]) for i in summary["items"]],
                         [(90, 2, True), (66, 1, True), (9, 2, False)])
        self.assertEqual(summary["items"][-1]["app"], "Edge、Chrome")
        self.assertEqual([(a["name"], a["visits"]) for a in summary["apps"]],
                         [("Excel", 1), ("Edge", 1), ("Chrome", 1)])
        self.assertTrue(summary["apps"][0]["important"])

    def test_close_durations_and_short_observations_do_not_get_badges(self):
        wall = datetime(2026, 11, 25, 10).timestamp()
        for top, second in ((90, 88), (59, 2)):
            totals = ActivityTotals({})
            for tick in range(top + second + 1):
                totals.observe(tick, wall + tick, SHEET if tick < top else WEB)
            summary = totals.rankings("2026-11-25")
            self.assertFalse(any(row["important"] for row in summary["items"] + summary["apps"]))

    def test_midnight_pause_lock_sleep_and_only_one_peer(self):
        totals = ActivityTotals({})
        before = datetime(2026, 11, 24, 23, 59, 59).timestamp()
        totals.observe(0, before, SHEET)
        totals.observe(2, before + 2, SHEET)
        for day in ("2026-11-24", "2026-11-25"):
            row, = totals.rankings(day)["items"]
            self.assertEqual((row["seconds"], row["visits"], row["important"]), (1, 1, False))
        totals.observe(3, before + 3, None)
        self.assertIsNone(totals.current(3))
        totals.observe(4, before + 4, SHEET)
        totals.observe(5, before + 3600, SHEET)
        totals.observe(120, before + 3601, SHEET)
        row, = totals.rankings("2026-11-25")["items"]
        self.assertEqual((row["seconds"], row["visits"]), (1, 4))

    def test_session_consent_stop_drops_in_flight_read_and_restores_totals(self):
        touched, second_read, release, closed = (threading.Event() for _ in range(4))
        class Reader:
            supported = True
            def read(self):
                if not touched.is_set():
                    touched.set()
                    return SHEET
                second_read.set()
                release.wait(3)
                return WEB

            def close(self):
                closed.set()

        def no_camera():
            raise OSError("测试相机离线")

        with tempfile.TemporaryDirectory() as tmp, patch("worktime.monitor.ACTIVITY_INTERVAL", .02):
            path = Path(tmp) / "worktime.json"
            # Existing v1 records predate activityDays.
            WorkLedger(path).save()
            monitor = WorkMonitor(tmp, camera_factory=no_camera, foreground_factory=Reader,
                                  is_desktop_active=lambda: True)
            try:
                lease = monitor.acquire_preview()
                self.assertFalse(monitor.status()["activity"]["enabled"])
                self.assertFalse(monitor.start()["activity"]["enabled"])
                monitor.release_preview(lease)
                self.assertFalse(touched.wait(.1))
                self.assertTrue(monitor.start(activity_consent=True)["activity"]["enabled"])
                self.assertTrue(second_read.wait(2))
                self.assertEqual(monitor.status()["activity"]["current"], SHEET)
                finished = []
                stop = threading.Thread(target=lambda: finished.append(monitor.stop()))
                stop.start()
                with monitor._cv:
                    self.assertTrue(monitor._cv.wait_for(lambda: not monitor._working, timeout=2))
                release.set()
                stop.join(2)
                self.assertTrue(closed.is_set())
                snapshot = finished[0]["activity"]
                self.assertFalse(snapshot["enabled"])
                self.assertIsNone(snapshot["current"])
                self.assertEqual([i["name"] for i in snapshot["items"]], ["计划.xlsx"])
            finally:
                release.set()
                monitor.close()
            restored = WorkMonitor(tmp, foreground_factory=Reader)
            try:
                stats = restored.status()["activity"]
                self.assertEqual(stats["items"], snapshot["items"])
                self.assertFalse(stats["enabled"])
                self.assertIsNone(stats["current"])
            finally:
                restored.close()
