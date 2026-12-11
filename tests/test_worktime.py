from datetime import datetime
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from worktime import WorkMonitor
from worktime.detector import HeadDetector
from worktime.ledger import REMINDER_SECONDS, WorkLedger, presence_score


class WorkTimeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.ledger = WorkLedger(self.base / "test.json")
        self.ledger.start_session()
        self.wall = datetime(2026, 11, 24, 12).timestamp()

    def sample(self, tick, area, *, wall_offset=0):
        return self.ledger.observe(tick, self.wall + tick + wall_offset, area)

    def test_threshold_gaps_and_resume(self):
        for tick, area in [(0, .119), (1, .12), (2, .121), (3, 0),
                           (8, .121), (9, .121), (90, .12), (91, .12)]:
            self.sample(tick, area)
        self.assertEqual(self.ledger.data["total"], 3)
        summary = self.ledger.summary(self.wall)
        self.assertEqual(summary["todaySeconds"], 3)
        self.assertEqual([i["seconds"] for i in summary["todayIntervals"]], [1, 1, 1])
        self.sample(92, .21, wall_offset=6000)  # sleep even if the monotonic source paused
        self.assertEqual(self.ledger.data["total"], 3)
        self.ledger.end_session()
        self.ledger.start_session()
        self.sample(93, .21)
        self.sample(94, .21)
        self.assertEqual(self.ledger.data["sessionSeconds"], 1)
        self.assertEqual(self.ledger.summary(self.wall)["cycleSeconds"], 4)

    def test_eye_weighted_boundary_and_existing_record_continuity(self):
        # An existing v1 record may already have accumulated time with the old area rule.
        self.ledger.observe(0, self.wall, .22)
        self.ledger.observe(1, self.wall + 1, .22)
        self.ledger.end_session()
        self.ledger.save()
        ledger = WorkLedger(self.ledger.path)
        ledger.start_session()
        cases = ((.1199, 0, False), (.12, 0, True), (.0999, 1, False), (.10, 1, True),
                 (.0799, 2, False), (.08, 2, True), (.07, 7, False), (0, 2, False))
        total = 1
        for i, (area, eyes, qualifies) in enumerate(cases):
            with self.subTest(area=area, eyes=eyes):
                # Each pair is separated by a gap too large to accrue elapsed time.
                tick = 10 + i * 5
                ledger.observe(tick, self.wall + tick, area, eyes)
                ledger.observe(tick + 1, self.wall + tick + 1, area, eyes)
                total += int(qualifies)
                self.assertEqual(ledger.data["total"], total)
        self.assertEqual(ledger.data["sessionSeconds"], 3)
        self.assertEqual(presence_score(.99, 2), 1.0)

    def test_midnight_splits_actual_seconds(self):
        self.wall = datetime(2026, 11, 24, 23, 59, 59, 500000).timestamp()
        self.sample(0, .2)
        self.sample(1.5, .2)
        self.assertAlmostEqual(self.ledger.summary(self.wall)["todaySeconds"], .5)
        self.assertAlmostEqual(self.ledger.summary(self.wall + 2)["todaySeconds"], 1)

    def test_strict_reminder_pending_restart_and_second_cycle(self):
        for tick in range(REMINDER_SECONDS + 1):
            self.assertFalse(self.sample(tick, .2))
        self.assertEqual(self.ledger.summary(self.wall)["cycleSeconds"], REMINDER_SECONDS)
        self.assertTrue(self.sample(REMINDER_SECONDS + 1, .2))
        self.assertFalse(self.sample(REMINDER_SECONDS + 2, .2))
        self.ledger.save()
        restored = WorkLedger(self.ledger.path)
        self.assertTrue(restored.data["pending"])
        self.assertEqual(restored.data["reminders"], 1)
        restored.acknowledge()
        restored.save()
        self.assertEqual(restored.summary(self.wall)["cycleSeconds"], 0)
        self.assertEqual(restored.data["total"], REMINDER_SECONDS + 2)
        self.ledger = WorkLedger(restored.path)
        for tick in range(REMINDER_SECONDS + 1):
            self.assertFalse(self.sample(tick + 15000, .21))
        self.assertTrue(self.sample(15001 + REMINDER_SECONDS, .21))
        self.assertEqual(self.ledger.data["reminders"], 2)

    def test_click_inside_sample_preserves_total_and_splits_cycle(self):
        self.ledger.data.update(pending=True, total=14410, sessionSeconds=14410)
        self.sample(10, .21)
        self.ledger.acknowledge(monotonic=10.4)
        self.sample(11, .21)
        self.assertEqual(self.ledger.data["total"], 14411)
        self.assertAlmostEqual(self.ledger.summary(self.wall)["cycleSeconds"], .6)

    def test_per_person_visible_area_and_real_model_runtime(self):
        import numpy as np
        image = np.zeros((200, 300, 3), np.uint8)
        detector = HeadDetector()
        self.assertIsNone(detector(image))
        class Predictions:
            def setInput(self, blob):
                pass
            def forward(self):
                out = np.zeros((1, 38, 3), np.float32)
                # Two 12% boxes and a partially off-screen 25% box with only 10% visible.
                for anchor, xywh in enumerate(((.2, .3, .3, .4), (.7, .4, .3, .4), (-.05, .4, .5, .5))):
                    # The 300x200 camera frame occupies 640x427 pixels after resizing.
                    out[0, :4, anchor] = np.asarray(xywh) * (640, 427, 640, 427) + (0, 106, 0, 0)
                    out[0, 11, anchor] = .9
                return out
        detector.net = Predictions()
        head = detector(image)
        self.assertAlmostEqual(head["width"] * head["height"], .12)

    def test_letterbox_padding_is_excluded_from_portrait_and_landscape_areas(self):
        import numpy as np

        class Predictions:
            def __init__(self, predictions):
                self.predictions = predictions
            def setInput(self, blob):
                self.blob = blob
            def forward(self):
                return self.predictions

        # A head touching the bottom/right of the picture extends into the padding.
        # A higher-confidence prediction wholly in the padding must also be ignored.
        cases = [
            ((360, 640), (400, 410, 320, 220), (80, 65, 140, 120), (.375, 4/9, .5, 5/9)),
            ((640, 360), (410, 400, 220, 320), (65, 80, 120, 140), (4/9, .375, 5/9, .5)),
        ]
        for shape, head, padding_box, expected in cases:
            with self.subTest(shape=shape):
                raw = np.zeros((1, 38, 2), np.float32)
                raw[0, :4] = np.array([head, padding_box]).T
                raw[0, 11] = [.75, .95]
                detector = HeadDetector.__new__(HeadDetector)
                detector.net = Predictions(raw)
                found = detector(np.zeros((*shape, 3), np.uint8))
                np.testing.assert_allclose([found[k] for k in ("x", "y", "width", "height")], expected)
                self.assertAlmostEqual(float(detector.net.blob[0, 0, 0, 0]), 114/255)
                self.assertEqual(detector.net.blob[0, 0, 320, 320], 0)

    def test_duplicate_process_cannot_reset_primary_records(self):
        first = WorkMonitor(self.base)
        self.addCleanup(first.close)
        second = WorkMonitor(self.base)
        self.addCleanup(second.close)
        self.assertFalse(second.start()["running"])
        self.assertIn("另一个", second.status()["lastError"])
        first.close()
        # Retry can recover ownership when the first process closes.
        second._camera_factory = lambda: (_ for _ in ()).throw(RuntimeError("模拟无相机"))
        self.assertTrue(second.start()["running"])
        second.stop()

    def test_damaged_record_is_not_overwritten(self):
        path = self.base / "worktime.json"
        path.write_text("truncated", encoding="utf-8")
        monitor = WorkMonitor(self.base)
        self.assertFalse(monitor.start()["running"])
        self.assertTrue(monitor.status()["lastError"])
        monitor.close()
        self.assertEqual(path.read_text(encoding="utf-8"), "truncated")

    def wait_until(self, predicate, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = predicate()
            if result:
                return result
            time.sleep(.01)
        self.fail("状态没有在预期时间内更新。")

    def test_camera_is_shared_and_preview_never_starts_accounting(self):
        import numpy as np

        opened = []
        class Capture:
            released = False
            def __init__(self):
                opened.append(self)
            def read(self):
                return True, np.ones((16, 16, 3), dtype=np.uint8)
            def release(self):
                self.released = True
        detector_calls = []
        def detector(frame):
            detector_calls.append(1)
            return {"x": 0, "y": 0, "width": .5, "height": .2, "eyeCount": 1}
        monitor = WorkMonitor(self.base, camera_factory=Capture, detector_factory=lambda: detector,
                              is_desktop_active=lambda: True)
        self.addCleanup(monitor.close)
        lease = monitor.acquire_preview()
        self.wait_until(lambda: monitor.status()["cameraState"] == "open")
        # Two cache reads refer to the same acquisition. The test camera always
        # returns identical pixels; its next actual read must still get a new ID.
        with monitor._cv:
            frame_id, first = monitor.preview_snapshot(lease)
            cached_id, cached = monitor.preview_snapshot(lease)
            self.assertEqual(cached_id, frame_id)
            self.assertTrue(np.array_equal(first, cached))
        self.wait_until(lambda: monitor.preview_snapshot(lease)[0] > frame_id)
        image = monitor.preview_frame(lease)
        image[:] = 0
        self.assertTrue(monitor.latest_frame().all())
        self.assertFalse(monitor.status()["running"])
        self.assertFalse(detector_calls)
        with patch("worktime.monitor.DETECTION_INTERVAL", .04):
            monitor.start()
            self.wait_until(lambda: monitor.status()["todaySeconds"] > 0)
            self.assertEqual(len(opened), 1)
            self.assertTrue(monitor.status()["qualifying"])
            monitor.stop()
            self.assertIsNotNone(monitor.preview_frame(lease))
            self.assertFalse(opened[0].released)
            monitor.release_preview(lease)
            with self.assertRaises(KeyError):
                monitor.preview_frame(lease)
            self.wait_until(lambda: opened[0].released)
        self.assertEqual(len(opened), 1)

    def test_expired_preview_releases_and_rejects_old_lease(self):
        import numpy as np
        released = threading.Event()
        class Camera:
            def read(self):
                return True, np.zeros((4, 4, 3), dtype=np.uint8)
            def release(self):
                released.set()
        monitor = WorkMonitor(self.base, camera_factory=Camera)
        self.addCleanup(monitor.close)
        with patch("worktime.monitor.LEASE_SECONDS", .15):
            lease = monitor.acquire_preview()
            self.assertTrue(released.wait(2))
            with self.assertRaises(KeyError):
                monitor.preview_frame(lease)
        self.assertEqual(monitor.status()["todaySeconds"], 0)

    def test_pending_restores_without_camera_and_ack_keeps_totals(self):
        ledger = WorkLedger(self.base / "worktime.json")
        ledger.data.update(total=14401.0, pending=True, reminders=1, sessionSeconds=14401.0)
        ledger.save()
        clicked, shown = threading.Event(), threading.Event()
        def popup(cancel):
            shown.set()
            while not cancel.is_set():
                if clicked.wait(.02):
                    return True
            return False
        monitor = WorkMonitor(self.base, reminder=popup)
        self.addCleanup(monitor.close)
        self.assertTrue(shown.wait(2))
        self.assertFalse(monitor.status()["running"])
        self.assertTrue(monitor.stop()["reminderPending"])
        clicked.set()
        self.wait_until(lambda: not monitor.status()["reminderPending"])
        self.assertEqual(monitor.status()["workedSeconds"], 14401)
        self.assertEqual(WorkLedger(ledger.path).summary(self.wall)["cycleSeconds"], 0)


if __name__ == "__main__":
    unittest.main()
