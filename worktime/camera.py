"""Open/read/release the native driver outside the HTTP and accounting process."""
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time

from .camera_worker import MAX_PIXELS


OPEN_TIMEOUT = 5.0
FRAME_TIMEOUT = 3.0
WORKER_SCRIPT = Path(__file__).with_name("camera_worker.py")


class CaptureCancelled(Exception):
    """The last consumer stopped or the service is shutting down."""


class DriverProcess:
    def __init__(self, command):
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, creationflags=flags)
        self.responses = queue.Queue()
        self.reader = threading.Thread(target=self._read_output, name="camera-pipe", daemon=True)
        self.reader.start()

    def _read_output(self):
        stream = self.process.stdout
        try:
            while True:
                line = stream.readline(1024)
                if not line:
                    raise EOFError("采集进程已退出")
                if line.startswith(b"E "):
                    raise RuntimeError(line[2:].decode("utf-8", errors="replace").strip())
                tag, width, height = line.split()
                w, h = int(width), int(height)
                if tag != b"F" or w <= 0 or h <= 0 or w * h > MAX_PIXELS:
                    raise ValueError("无效画面尺寸")
                expected = w * h * 3
                pixels = stream.read(expected)
                if len(pixels) != expected:
                    raise EOFError("采集帧中断")
                self.responses.put((w, h, pixels))
        except (EOFError, OSError, ValueError, RuntimeError) as exc:
            self.responses.put(exc)
        finally:
            stream.close()

    def frame(self, cancel, timeout):
        import numpy as np

        self.process.stdin.write(b"R\n")
        self.process.stdin.flush()
        deadline = time.monotonic() + timeout
        while not cancel.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("等待驱动返回画面超时")
            try:
                record = self.responses.get(timeout=min(.08, remaining))
            except queue.Empty:
                continue
            if isinstance(record, Exception):
                code = self.process.poll()
                if isinstance(record, EOFError) and code:
                    raise RuntimeError(f"采集进程异常退出 (0x{code & 0xffffffff:08X})")
                raise RuntimeError(str(record))
            width, height, pixels = record
            return np.frombuffer(pixels, dtype=np.uint8).reshape(height, width, 3)
        raise CaptureCancelled()

    def close(self):
        # EOF requests an orderly release. Terminate this specific process if a
        # driver is stuck in open(), read() or release(). The API thread never waits.
        try:
            self.process.stdin.close()
        except OSError:
            pass
        try:
            self.process.wait(timeout=.45)
        except subprocess.TimeoutExpired:
            self.process.kill()
            try:
                self.process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                # Windows has accepted termination; kernel-mode I/O can finish
                # asynchronously. The pipe-reader owns its handle until EOF.
                threading.Thread(target=self.process.wait, name="camera-reap", daemon=True).start()
        self.reader.join(timeout=.25)


class CameraCapture:
    def __init__(self):
        self.backends = iter(("DirectShow", "MediaFoundation") if os.name == "nt" else ("default",))
        self.cancelled = threading.Event()
        self.driver = None
        self.backend = None
        self.stream_number = 0

    def cancel(self):
        # Called by the owner under its state lock; all process cleanup belongs to read/release.
        self.cancelled.set()

    def read(self):
        errors = []
        while not self.cancelled.is_set():
            first = self.driver is None
            if first:
                self.backend = next(self.backends, None)
                if self.backend is None:
                    detail = "；".join(errors)
                    raise RuntimeError("相机没有返回画面。请检查摄像头连接、系统权限及设备占用。" + detail)
            try:
                if first:
                    self.driver = DriverProcess([sys.executable, "-B", "-u", str(WORKER_SCRIPT),
                                                 self.backend, str(os.getpid())])
                    self.stream_number += 1
                return True, self.driver.frame(self.cancelled, OPEN_TIMEOUT if first else FRAME_TIMEOUT)
            except CaptureCancelled:
                raise
            except (OSError, RuntimeError) as exc:
                errors.append(f"{self.backend}：{exc}")
                self._close_driver()
        raise CaptureCancelled()

    def _close_driver(self):
        if self.driver is not None:
            try:
                self.driver.close()
            finally:
                self.driver = None

    def release(self):
        self.cancel()
        self._close_driver()
