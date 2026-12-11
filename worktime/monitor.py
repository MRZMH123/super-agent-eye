"""Single camera owner shared between native head tracking and browser preview leases."""
import ctypes
from dataclasses import dataclass
import os
from pathlib import Path
import threading
import time
import uuid

from .camera import CameraCapture, CaptureCancelled
from .detector import HeadDetector
from .activity import ActivityTotals
from .foreground import ForegroundReader
from .ledger import EYE_BONUS, MAX_SAMPLE_GAP, PRESENCE_THRESHOLD, WorkLedger, presence_score, reserve_record_file
from .reminder import show_until_click


LEASE_SECONDS = 15
DETECTION_INTERVAL = 0.4
ACTIVITY_INTERVAL = 1.0


@dataclass(frozen=True)
class HeadObservation:
    frame_id: int
    frame: object
    completed_at: float
    state: str
    box: dict | None
    eye_count: int


def desktop_unlocked():
    if os.name != "nt":
        return True
    user = ctypes.windll.user32
    user.OpenInputDesktop.restype = ctypes.c_void_p
    desktop = user.OpenInputDesktop(0, False, 0x0001)  # DESKTOP_READOBJECTS
    if not desktop:
        return False
    try:
        name = ctypes.create_unicode_buffer(256)
        needed = ctypes.c_uint()
        ok = user.GetUserObjectInformationW(ctypes.c_void_p(desktop), 2, name,
                                            ctypes.sizeof(name), ctypes.byref(needed))
        return bool(ok) and name.value.casefold() not in ("winlogon", "disconnect")
    finally:
        user.CloseDesktop(ctypes.c_void_p(desktop))


class WorkMonitor:
    def __init__(self, data_dir=None, *, camera_factory=CameraCapture, detector_factory=HeadDetector,
                 reminder=show_until_click, is_desktop_active=desktop_unlocked,
                 foreground_factory=ForegroundReader):
        if data_dir is None:
            data_dir = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "SuperAgentEye"
        self._record_path = Path(data_dir) / "worktime.json"
        self._record_guard = self._record_error = None
        self.ledger = WorkLedger(self._record_path, load=False)
        self._activity = ActivityTotals(self.ledger.data.setdefault("activityDays", {}))
        self._foreground_factory = foreground_factory
        self._activity_cancel = self._activity_worker = self._activity_error = None
        self._camera_factory, self._detector_factory = camera_factory, detector_factory
        self._reminder, self._is_desktop_active = reminder, is_desktop_active
        self._cv = threading.Condition()
        self._shutdown = threading.Event()
        self._worker = self._notice_worker = None
        self._active_capture = None
        self._leases = {}
        self._working = False
        self._generation = 0
        self._frame = self._head = None
        self._capture_sequence = 0
        self._frame_at = -float("inf")
        self._camera_state, self._work_state = "closed", "stopped"
        self._camera_error = self._work_error = self._notice_error = self._save_error = None
        self._last_saved = time.monotonic()
        with self._cv:
            self._load_records()
            self._ensure_notice()

    def _load_records(self):
        try:
            if self._record_guard is None:
                self._record_guard = reserve_record_file(self._record_path.parent)
            ledger = WorkLedger(self._record_path)
            activity = ActivityTotals(ledger.data.setdefault("activityDays", {}))
            self.ledger, self._activity = ledger, activity
            self._record_error = None
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            # Preserve existing records; preview and the other app scenes can still run.
            self._record_error = "工作记录暂时无法打开：" + str(exc)

    def _save(self):
        # All calls hold _cv: a reminder acknowledgement cannot race a checkpoint.
        if self._record_error:
            return False
        try:
            self.ledger.save()
            self._save_error = None
            self._last_saved = time.monotonic()
            return True
        except OSError as exc:
            self._save_error = "工作记录写入失败：" + str(exc)
            return False

    def _ensure_notice(self):
        if self.ledger.data["pending"] and self._notice_worker is None and not self._shutdown.is_set():
            self._notice_worker = threading.Thread(target=self._notice_loop, name="work-reminder", daemon=True)
            self._notice_worker.start()

    def _notice_loop(self):
        try:
            while not self._shutdown.is_set():
                try:
                    clicked = self._reminder(self._shutdown)
                    if not clicked:
                        return
                    with self._cv:
                        if self._shutdown.is_set():
                            return
                        self.ledger.acknowledge(time.monotonic())
                        self._notice_error = None
                        self._save()
                    return
                except Exception as exc:
                    with self._cv:
                        self._notice_error = "桌面提醒暂时无法显示：" + str(exc)
                    self._shutdown.wait(3)
        finally:
            with self._cv:
                self._notice_worker = None

    def _ensure_worker(self):
        if self._shutdown.is_set():
            raise RuntimeError("工作服务已关闭。")
        if self._worker is None:
            self._worker = threading.Thread(target=self._camera_loop, name="shared-camera", daemon=True)
            self._worker.start()
        self._cv.notify_all()

    def start(self, activity_consent=False):
        with self._cv:
            if self._shutdown.is_set():
                raise RuntimeError("工作服务已关闭。")
            if self._record_error:
                self._load_records()
                self._ensure_notice()
                if self._record_error:
                    self._work_state = "error"
                    return self.status()
            self._ensure_worker()
            if not self._working:
                self.ledger.start_session()
                self._generation += 1
                self._working = True
                self._work_state, self._work_error = "starting", None
                self._save()
                self._cv.notify_all()
            if activity_consent is True and self._foreground_factory.supported and self._activity_cancel is None:
                self._activity_cancel = threading.Event()
                self._activity_worker = threading.Thread(target=self._activity_loop, args=(self._activity_cancel,),
                                                         name="foreground-activity", daemon=True)
                self._activity_worker.start()
            return self.status()

    def _end_activity(self):
        if self._activity_cancel is not None:
            self._activity_cancel.set()
        worker = self._activity_worker
        self._activity_cancel = self._activity_worker = self._activity_error = None
        self._activity.break_interval()
        return worker

    def _activity_loop(self, cancel):
        reader = None
        try:
            while not cancel.is_set():
                error = sample = None
                try:
                    if self._is_desktop_active() and not cancel.is_set():
                        if reader is None:
                            reader = self._foreground_factory()
                        sample = reader.read()
                except OSError as exc:
                    error = str(exc)
                except Exception:
                    error = "暂时无法读取前台活动，正在重试。"
                with self._cv:
                    if cancel.is_set():
                        return
                    self._activity_error = error
                    tick = time.monotonic()
                    self._activity.observe(tick, time.time(), sample)
                    if tick - self._last_saved >= 5.0:
                        self._save()
                cancel.wait(ACTIVITY_INTERVAL)
        finally:
            if reader is not None:
                reader.close()

    def stop(self):
        with self._cv:
            worker = self._end_activity()
            if self._working or self.ledger.data["sessionOpen"]:
                self._working = False
                self._generation += 1
                self.ledger.end_session()
                self._save()
            self._work_state, self._work_error = "stopped", None
            self._head = None
            self._cancel_if_idle()
            self._cv.notify_all()
            result = self.status()
        if worker is not None:
            worker.join()
        return result

    def acquire_preview(self):
        with self._cv:
            self._ensure_worker()
            key = uuid.uuid4().hex
            self._leases[key] = time.monotonic() + LEASE_SECONDS
            self._cv.notify_all()
            return key

    def release_preview(self, lease):
        with self._cv:
            self._leases.pop(lease, None)
            self._cancel_if_idle()
            self._cv.notify_all()

    def preview_frame(self, lease):
        return self.preview_snapshot(lease)[1]

    def preview_snapshot(self, lease):
        """Renew the lease and return the sequence and pixels of the same capture."""
        with self._cv:
            self._renew_preview(lease, time.monotonic())
            return self._capture_sequence, self.latest_frame()

    def _renew_preview(self, lease, now):
        if self._leases.get(lease, -float("inf")) <= now:
            self._leases.pop(lease, None)
            raise KeyError("预览会话已过期。")
        self._leases[lease] = now + LEASE_SECONDS

    def preview_head_snapshot(self, lease):
        with self._cv:
            now = time.monotonic()
            self._renew_preview(lease, now)
            result = self._head_status(now)
            if result["headState"] in ("detected", "no_head"):
                return self._head.frame_id, self._head.frame.copy(), result
            return self._capture_sequence, self.latest_frame(), result

    def _head_status(self, tick):
        sample = self._head
        if not self._working:
            state = "stopped"
        elif self._work_state == "error":
            state = "error"
        elif sample is None:
            state = "waiting"
        elif tick - sample.completed_at > MAX_SAMPLE_GAP:
            state = "stale"
        else:
            state = sample.state
        box = sample.box.copy() if state == "detected" else None
        ratio = 0.0 if state == "no_head" else None
        eyes = 0 if state == "no_head" else None
        if box is not None:
            ratio = box["width"] * box["height"]
            eyes = sample.eye_count
        score = presence_score(ratio, eyes) if ratio is not None else None
        return {"headState": state, "headBox": box, "presenceRatio": ratio,
                "eyeCount": eyes, "bonus": EYE_BONUS * eyes if eyes is not None else None,
                "score": score, "threshold": PRESENCE_THRESHOLD,
                "qualifying": score is not None and score >= PRESENCE_THRESHOLD}

    def latest_frame(self, max_age_s=2.0):
        with self._cv:
            if self._frame is None or time.monotonic() - self._frame_at > max_age_s:
                return None
            return self._frame.copy()

    def status(self):
        with self._cv:
            tick = time.monotonic()
            summary = self.ledger.summary(time.time())
            return {
                **summary, "running": self._working, "state": self._work_state,
                "activity": {**self._activity.rankings(summary["todayDate"]), "current": self._activity.current(tick),
                             "supported": self._foreground_factory.supported, "enabled": self._activity_cancel is not None,
                             "error": self._activity_error},
                **self._head_status(tick), "cameraState": self._camera_state,
                "lastError": self._record_error or self._save_error or self._notice_error or self._work_error or self._camera_error,
            }

    def _camera_failure(self, exc):
        with self._cv:
            self._frame = self._head = None
            self._camera_state, self._camera_error = "error", str(exc)
            if self._working:
                self._work_state = "error"
            self.ledger.break_interval()
            if not self._shutdown.is_set() and self._want_camera():
                self._cv.wait(timeout=2.0)

    def _want_camera(self):
        now = time.monotonic()
        self._leases = {k: end for k, end in self._leases.items() if end > now}
        return self._working or bool(self._leases)

    def _cancel_if_idle(self):
        if not self._want_camera():
            self._frame = self._head = None
            if isinstance(self._active_capture, CameraCapture):
                self._active_capture.cancel()

    def _camera_loop(self):
        cap = detector = None
        next_detect = 0.0
        try:
            while not self._shutdown.is_set():
                with self._cv:
                    wanted = self._want_camera()
                    generation = self._generation
                    if wanted and cap is None:
                        self._camera_state = "opening"
                if not wanted:
                    if cap is not None:
                        cap.release()
                        cap = None
                    with self._cv:
                        self._active_capture = None
                        self._frame = self._head = None
                        self._camera_state, self._camera_error = "closed", None
                        self._cv.wait_for(lambda: self._shutdown.is_set() or self._want_camera())
                    continue
                try:
                    if cap is None:
                        cap = self._camera_factory()
                        with self._cv:
                            self._active_capture = cap
                            self._cancel_if_idle()
                    stream_before = getattr(cap, "stream_number", None)
                    ok, frame = cap.read()
                    if not ok or frame is None or not frame.size:
                        raise RuntimeError("摄像头没有返回画面。工作计时已暂停，正在尝试重新连接。")
                except CaptureCancelled:
                    cap.release()
                    cap = None
                    with self._cv:
                        self._active_capture = None
                        self._frame = self._head = None
                        self.ledger.break_interval()
                    continue
                except Exception as exc:
                    if cap is not None:
                        cap.release()
                        cap = None
                    self._camera_failure(exc)
                    continue
                now, wall = time.monotonic(), time.time()
                with self._cv:
                    if not self._want_camera() or (isinstance(cap, CameraCapture) and cap.cancelled.is_set()):
                        continue
                    if stream_before != getattr(cap, "stream_number", None):
                        self.ledger.break_interval()
                        self._head = None
                    self._camera_state, self._camera_error = "open", None
                    self._capture_sequence += 1
                    self._frame, self._frame_at = frame, now
                    detect = self._working and generation == self._generation and now >= next_detect
                if detect:
                    next_detect = now + DETECTION_INTERVAL
                    try:
                        active = self._is_desktop_active()
                        if active:
                            if detector is None:
                                detector = self._detector_factory()
                            head = detector(frame)
                            state = "detected" if head else "no_head"
                        else:
                            head = None
                            state = "locked"
                        box = {k: head[k] for k in ("x", "y", "width", "height")} if head else None
                        eyes = max(0, min(2, int(head.get("eyeCount", 0)))) if head else 0
                        with self._cv:
                            if self._working and generation == self._generation:
                                # Display the last completed inference on its input frame.
                                # Accounting below still uses the original capture clocks.
                                self._head = HeadObservation(self._capture_sequence, frame.copy() if active else None,
                                                             time.monotonic(), state, box, eyes)
                                self._work_state, self._work_error = "tracking", None
                                ratio = box["width"] * box["height"] if box else 0.0
                                triggered = self.ledger.observe(now, wall, ratio, eyes)
                                if triggered or now - self._last_saved >= 5.0:
                                    self._save()
                                if triggered:
                                    self._ensure_notice()
                    except Exception as exc:
                        with self._cv:
                            self.ledger.break_interval()
                            self._head = None
                            if self._working and generation == self._generation:
                                self._work_state, self._work_error = "error", "头部识别失败：" + str(exc)
                        next_detect = time.monotonic() + 2.0
                with self._cv:
                    self._cv.wait(timeout=max(0, now + 1 / 16 - time.monotonic()))
        finally:
            if cap is not None:
                cap.release()
            with self._cv:
                self._active_capture = None
                self._frame = self._head = None
                self._camera_state = "closed"

    def close(self):
        with self._cv:
            if self._shutdown.is_set():
                return
            self._shutdown.set()
            activity_worker = self._end_activity()
            self._working = False
            self._generation += 1
            self._work_state = "stopped"
            self._leases.clear()
            self._cancel_if_idle()
            self.ledger.break_interval()
            self._save()
            self._cv.notify_all()
            threads = (self._worker, self._notice_worker, activity_worker)
        for thread in threads:
            if thread and thread != threading.current_thread():
                thread.join(timeout=2.0)
        if self._record_guard:
            self._record_guard.close()
