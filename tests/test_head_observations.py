from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import numpy as np

from worktime.monitor import WorkMonitor


class NumberedCamera:
    """Each captured image contains its acquisition number."""
    def __init__(self):
        self.count = 0

    def read(self):
        self.count += 1
        return True, np.full((8, 8, 3), self.count % 256, dtype=np.uint8)

    def release(self):
        pass


class HeadObservationTests(unittest.TestCase):
    def monitor(self, detect, active=lambda: True):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        monitor = WorkMonitor(Path(directory.name), camera_factory=NumberedCamera,
                              detector_factory=lambda: detect, is_desktop_active=active)
        self.addCleanup(monitor.close)
        return monitor

    def wait_for_state(self, monitor, state):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            status = monitor.status()
            if status["headState"] == state:
                return status
            time.sleep(.005)
        self.fail(f"Expected {state}, got {status}")

    def test_observation_is_delivered_with_its_input_even_after_new_frames_arrive(self):
        self.enterContext(patch("worktime.monitor.DETECTION_INTERVAL", 60))
        pixels = []
        def detect(frame):
            pixels.append(frame[0, 0, 0])
            return {"x": 0, "y": 0, "width": .4, "height": .2, "eyeCount": 2}
        monitor = self.monitor(detect)
        lease = monitor.acquire_preview()
        monitor.start()
        self.wait_for_state(monitor, "detected")
        with monitor._cv:
            frame_id, _, _ = monitor.preview_head_snapshot(lease)
        deadline = time.monotonic() + 2
        while monitor.preview_snapshot(lease)[0] <= frame_id and time.monotonic() < deadline:
            time.sleep(.005)
        with monitor._cv:
            analyzed_id, analyzed_frame, meta = monitor.preview_head_snapshot(lease)
            current_id, _ = monitor.preview_snapshot(lease)
            self.assertGreater(current_id, analyzed_id)
            self.assertEqual(analyzed_frame[0, 0, 0], analyzed_id)
            self.assertEqual(analyzed_frame[0, 0, 0], pixels[-1])
            self.assertAlmostEqual(meta["presenceRatio"], .08)
            self.assertEqual((meta["eyeCount"], meta["bonus"], meta["threshold"]), (2, .04, .12))
            self.assertAlmostEqual(meta["score"], .12)
            self.assertTrue(meta["qualifying"])
            self.assertEqual(set(meta["headBox"]), {"x", "y", "width", "height"})
            for key in meta:
                self.assertEqual(meta[key], monitor.status()[key])
        stopped = monitor.stop()
        self.assertEqual(stopped["headState"], "stopped")
        self.assertIsNone(stopped["presenceRatio"])
        self.assertTrue(all(stopped[field] is None for field in ("eyeCount", "bonus", "score")))
        self.assertIsNone(monitor.preview_head_snapshot(lease)[2]["headBox"])

    def test_slow_first_inference_gets_a_display_window_and_then_expires(self):
        entered, finish = threading.Event(), threading.Event()
        def detect(frame):
            entered.set()
            finish.wait(3)
            return {"x": 0, "y": 0, "width": .5, "height": .5}
        monitor = self.monitor(detect)
        self.addCleanup(finish.set)
        with patch("worktime.monitor.MAX_SAMPLE_GAP", .08), patch("worktime.monitor.DETECTION_INTERVAL", 2.0):
            started = monitor.start()
            self.assertEqual(started["headState"], "waiting")
            self.assertIsNone(started["presenceRatio"])
            self.assertTrue(entered.wait(2))
            time.sleep(.12)
            finish.set()
            result = self.wait_for_state(monitor, "detected")
            self.assertEqual(result["presenceRatio"], .25)
            self.assertEqual((result["eyeCount"], result["bonus"], result["score"]), (0, 0, .25))
            self.assertEqual(result["todaySeconds"], 0)
            stale = self.wait_for_state(monitor, "stale")
            self.assertIsNone(stale["presenceRatio"])
            self.assertIsNone(stale["headBox"])
            self.assertFalse(stale["qualifying"])

    def test_locked_missing_and_error_observations_remain_distinct(self):
        unlocked = threading.Event()
        broken = threading.Event()
        count = []
        def detect(frame):
            count.append(1)
            if broken.is_set():
                raise RuntimeError("模拟推理失败")
        monitor = self.monitor(detect, unlocked.is_set)
        with patch("worktime.monitor.DETECTION_INTERVAL", .04):
            monitor.start()
            self.assertIsNone(self.wait_for_state(monitor, "locked")["presenceRatio"])
            self.assertFalse(count)
            unlocked.set()
            missing = self.wait_for_state(monitor, "no_head")
            self.assertTrue(all(missing[field] == 0 for field in ("presenceRatio", "eyeCount", "bonus", "score")))
            broken.set()
            error = self.wait_for_state(monitor, "error")
            self.assertIsNone(error["presenceRatio"])
            self.assertIn("模拟推理失败", error["lastError"])
