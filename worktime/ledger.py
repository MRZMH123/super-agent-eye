"""Work totals from consecutive observations; no images or per-frame logs are saved."""
from datetime import datetime, time as civil_time, timedelta
import json
import math
import os
from pathlib import Path
import tempfile
import uuid


PRESENCE_THRESHOLD = 0.12
EYE_BONUS = 0.02
REMINDER_SECONDS = 4 * 60 * 60
MAX_SAMPLE_GAP = 2.0


def presence_score(ratio, eye_count):
    """The raw visible box area and at most two matched eyes determine presence."""
    return min(ratio + EYE_BONUS * max(0, min(2, eye_count)), 1.0)


def local_iso(stamp):
    return datetime.fromtimestamp(stamp).astimezone().isoformat(timespec="milliseconds")


def day_segments(start, end, elapsed):
    cursor = start
    while cursor < end:
        day = datetime.fromtimestamp(cursor).date()
        midnight = datetime.combine(day + timedelta(days=1), civil_time.min).timestamp()
        finish = min(end, midnight)
        yield day.isoformat(), cursor, finish, elapsed * ((finish - cursor) / (end - start))
        cursor = finish


def reserve_record_file(directory):
    """Hold an OS-released, non-blocking writer lock even across atomic data replacements."""
    directory.mkdir(parents=True, exist_ok=True)
    stream = (directory / "worktime.lock").open("a+b")
    if os.name == "nt":
        import msvcrt
        def claim():
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        def claim():
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        claim()
        return stream
    except OSError as exc:
        stream.close()
        raise OSError("另一个程序实例正持有工作记录，请使用原实例或关闭它后重试。") from exc


class WorkLedger:
    def __init__(self, path, *, load=True):
        self.path = Path(path)
        self.data = {
            "version": 1, "days": {}, "total": 0.0, "ackTotal": 0.0,
            "pending": False, "reminders": 0, "sessionId": None,
            "sessionOpen": False, "sessionSeconds": 0.0,
        }
        if load and self.path.exists():
            stored = json.loads(self.path.read_text(encoding="utf-8"))
            if stored.get("version") != 1 or self.data.keys() - stored.keys():
                raise ValueError("工作记录格式无法识别，请保留原始 JSON 以便恢复。")
            for field in ("total", "ackTotal", "sessionSeconds", "reminders"):
                value = stored[field]
                if not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                    raise ValueError("工作记录中的时长或次数格式无效。")
            if not isinstance(stored["days"], dict):
                raise ValueError("每日工作区间格式无效。")
            for day, segments in stored["days"].items():
                datetime.strptime(day, "%Y-%m-%d")
                for a, b, seconds in segments:
                    if not all(math.isfinite(v) for v in (a, b, seconds)) or b < a or seconds < 0:
                        raise ValueError("工作区间起止或时长无效。")
            self.data = stored
        self.ack_tick = None
        self.break_interval()

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=self.path.parent, delete=False,
                                         prefix=".work-", suffix=".tmp", encoding="utf-8") as out:
            temp = Path(out.name)
            try:
                json.dump(self.data, out, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
                out.flush()
                os.fsync(out.fileno())
            except BaseException:
                out.close()
                temp.unlink(missing_ok=True)
                raise
        try:
            os.replace(temp, self.path)
        finally:
            temp.unlink(missing_ok=True)

    def start_session(self):
        if not self.data["sessionOpen"]:
            self.data.update(sessionId=uuid.uuid4().hex, sessionOpen=True, sessionSeconds=0.0)
        self.break_interval()

    def end_session(self):
        self.data["sessionOpen"] = False
        self.break_interval()

    def break_interval(self):
        self.previous = None
        self.continuing = False

    def observe(self, monotonic, wall, ratio, eye_count=0):
        """Credit intervals bracketed by qualifying, fresh observations on both clocks."""
        if not math.isfinite(ratio) or ratio <= 0 or presence_score(ratio, eye_count) < PRESENCE_THRESHOLD:
            self.break_interval()
            return False
        prev = self.previous
        self.previous = (monotonic, wall)
        if prev is None:
            return False
        delta, wall_delta = monotonic - prev[0], wall - prev[1]
        if not (0 < delta <= MAX_SAMPLE_GAP and 0 < wall_delta <= MAX_SAMPLE_GAP):
            self.continuing = False
            return False
        self._append_segments(prev[1], wall, delta)
        self.data["total"] += delta
        self.data["sessionSeconds"] += delta
        # A click may occur between two qualifying captures (or during inference).
        # Preserve the whole worked interval but count only its post-click tail in the new cycle.
        if self.ack_tick is not None:
            self.data["ackTotal"] += min(delta, max(0, self.ack_tick - prev[0]))
            if monotonic >= self.ack_tick:
                self.ack_tick = None
        triggered = not self.data["pending"] and self.data["total"] - self.data["ackTotal"] > REMINDER_SECONDS
        if triggered:
            self.data["pending"] = True
            self.data["reminders"] += 1
        return triggered

    def _append_segments(self, start, end, elapsed):
        for day, cursor, finish, seconds in day_segments(start, end, elapsed):
            segments = self.data["days"].setdefault(day, [])
            if self.continuing and segments and segments[-1][1] == cursor:
                segments[-1][1] = finish
                segments[-1][2] += seconds
            else:
                segments.append([cursor, finish, seconds])
            self.continuing = True

    def acknowledge(self, monotonic=None):
        if self.data["pending"]:
            self.data["pending"] = False
            self.data["ackTotal"] = self.data["total"]
            self.ack_tick = monotonic

    def summary(self, now):
        today = datetime.fromtimestamp(now).date().isoformat()
        spans = self.data["days"].get(today, [])
        return {
            "todayDate": today, "todaySeconds": sum(span[2] for span in spans),
            "todayIntervals": [{"start": local_iso(a), "end": local_iso(b), "seconds": t}
                               for a, b, t in spans],
            "workedSeconds": self.data["sessionSeconds"], "sessionId": self.data["sessionId"],
            "cycleSeconds": self.data["total"] - self.data["ackTotal"],
            "reminderPending": self.data["pending"], "reminderCount": self.data["reminders"],
        }
