"""Regression tests for native driver termination and hangs, without opening real hardware."""
import http.client
import json
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from worktime import WorkMonitor
from worktime.camera import CameraCapture


HEALTHY = """
import sys
while sys.stdin.buffer.readline() == b'R\\n':
    sys.stdout.buffer.write(b'F 3 2\\n' + bytes(range(18)))
    sys.stdout.buffer.flush()
"""


class CameraIsolationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.worker = self.root / "driver.py"
        mocked = patch("worktime.camera.WORKER_SCRIPT", self.worker)
        mocked.start()
        self.addCleanup(mocked.stop)

    def wait_until(self, condition, timeout=5):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if condition():
                return
            time.sleep(.02)
        self.fail("Timed out waiting for camera state")

    def test_dead_driver_falls_back_and_returns_intact_frame(self):
        self.worker.write_text(
            "import os, sys\nif sys.argv[1] == 'DirectShow': os._exit(46)\n" + HEALTHY,
            encoding="utf-8")
        capture = CameraCapture()
        capture.backends = iter(("DirectShow", "MediaFoundation"))
        self.addCleanup(capture.release)
        ok, frame = capture.read()
        self.assertTrue(ok)
        self.assertEqual(capture.backend, "MediaFoundation")
        self.assertEqual(frame.shape, (2, 3, 3))
        self.assertEqual(frame.tobytes(), bytes(range(18)))
        proc = capture.driver.process
        capture.release()
        self.assertEqual(proc.poll(), 0)

    def test_truncated_frame_and_native_hang_are_bounded(self):
        self.worker.write_text(
            "import sys,time\nsys.stdin.buffer.readline()\n"
            "sys.stdout.buffer.write(b'F 100 100\\nabc');sys.stdout.buffer.flush()\n"
            "time.sleep(60)\n", encoding="utf-8")
        capture = CameraCapture()
        capture.backends = iter(("simulated",))
        self.addCleanup(capture.release)
        start = time.monotonic()
        with patch("worktime.camera.OPEN_TIMEOUT", .25):
            with self.assertRaisesRegex(RuntimeError, "超时"):
                capture.read()
        self.assertLess(time.monotonic() - start, 3)
        self.assertIsNone(capture.driver)

    def test_stop_interrupts_hung_camera_and_can_reopen(self):
        self.worker.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
        monitor = WorkMonitor(self.root)
        self.addCleanup(monitor.close)
        lease = monitor.acquire_preview()
        self.wait_until(lambda: getattr(monitor._active_capture, "driver", None))
        stuck = monitor._active_capture.driver.process
        monitor.release_preview(lease)
        self.wait_until(lambda: stuck.poll() is not None, timeout=2)
        self.worker.write_text(HEALTHY, encoding="utf-8")
        lease = monitor.acquire_preview()
        self.wait_until(lambda: monitor.preview_frame(lease) is not None)
        self.assertEqual(monitor.status()["cameraState"], "open")
        monitor.release_preview(lease)
        self.assertIsNone(monitor.latest_frame())

    def test_service_and_demo_remain_available_after_hard_exit(self):
        import uvicorn
        from backend.main import create_app

        self.worker.write_text("import os\nos._exit(39)\n", encoding="utf-8")
        monitor = WorkMonitor(self.root)
        app = create_app(lambda: monitor, key_loader=lambda: "")
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()

        def request(method, path):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
            try:
                headers = {"Host": f"127.0.0.1:{port}"}
                if method == "POST":
                    headers["Content-Type"] = "application/json"
                conn.request(method, path, body=b"{}" if method == "POST" else None, headers=headers)
                response = conn.getresponse()
                return response.status, response.read()
            finally:
                conn.close()

        try:
            self.wait_until(lambda: server.started)
            status, data = request("POST", "/api/camera/preview")
            self.assertEqual(status, 200)
            lease = json.loads(data)["lease"]
            self.wait_until(lambda: monitor.status()["cameraState"] == "error")
            self.assertEqual(request("GET", "/api/camera/frame.jpg?lease=" + lease)[0], 503)
            self.assertEqual(request("GET", "/api/health")[0], 200)
            self.assertEqual(request("GET", "/demo/")[0], 200)
            self.assertEqual(request("DELETE", "/api/camera/preview/" + lease)[0], 204)
        finally:
            server.should_exit = True
            thread.join(5)
            sock.close()
            monitor.close()
