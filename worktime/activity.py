"""Aggregate foreground observations by local day without storing a browsing timeline."""
from datetime import datetime
import math

from .ledger import day_segments


MAX_ACTIVITY_GAP = 8.0
IMPORTANT_MIN_SECONDS = 60.0


class ActivityTotals:
    def __init__(self, days):
        self.days = days
        self.previous = None
        for day, groups in days.items():
            datetime.strptime(day, "%Y-%m-%d")
            for kind, records in groups.items():
                if kind not in ("app", "file", "website"):
                    raise ValueError("前台活动分类无效。")
                for row in records.values():
                    if not (isinstance(row, dict) and isinstance(row.get("name"), str)
                            and isinstance(row.get("apps"), list) and all(isinstance(a, str) for a in row["apps"])
                            and isinstance(row.get("visits"), int) and row["visits"] >= 0
                            and isinstance(row.get("seconds"), (int, float))
                            and math.isfinite(row["seconds"]) and row["seconds"] >= 0):
                        raise ValueError("前台活动记录格式无效。")

    def break_interval(self):
        self.previous = None

    def current(self, tick):
        if self.previous and tick - self.previous[0] <= MAX_ACTIVITY_GAP:
            return self.previous[2].copy()
        return None

    def _rows(self, day, sample):
        groups = self.days.setdefault(day, {})
        app = sample["app"]
        entries = [("app", app)]
        if sample["kind"] != "app":
            entries.append((sample["kind"], sample["name"]))
        for kind, name in entries:
            group = groups.setdefault(kind, {})
            row = group.setdefault(name.casefold(), {"name": name, "apps": [], "seconds": 0.0, "visits": 0})
            if app not in row["apps"]:
                row["apps"].append(app)
            yield kind, row

    def observe(self, tick, wall, sample):
        prior = self.previous
        if sample is None:
            self.break_interval()
            return
        self.previous = (tick, wall, sample.copy())
        today = datetime.fromtimestamp(wall).date().isoformat()
        previous_sample = None
        if prior:
            previous_tick, previous_wall, previous = prior
            elapsed = tick - previous_tick
            if 0 < elapsed <= MAX_ACTIVITY_GAP and 0 < wall - previous_wall <= MAX_ACTIVITY_GAP:
                # Attribute time up to this observation to the previously focused window.
                start_day = datetime.fromtimestamp(previous_wall).date().isoformat()
                for day, _, _, seconds in day_segments(previous_wall, wall, elapsed):
                    for _, row in self._rows(day, previous):
                        row["seconds"] += seconds
                        if day != start_day:
                            row["visits"] += 1
                    if day == today:
                        previous_sample = previous

        for kind, row in self._rows(today, sample):
            switched_app = previous_sample is None or previous_sample["app"] != sample["app"]
            if switched_app or (kind != "app" and previous_sample != sample):
                row["visits"] += 1

    def rankings(self, today):
        apps, items = [], []
        for kind, records in self.days.get(today, {}).items():
            target = apps if kind == "app" else items
            for row in records.values():
                target.append({"name": row["name"], "kind": kind, "app": "、".join(row["apps"]),
                               "seconds": row["seconds"], "visits": row["visits"], "important": False})
        for rows in (apps, items):
            rows.sort(key=lambda r: (-r["seconds"], -r["visits"], r["name"]))
            for index, (high, low) in enumerate(zip(rows, rows[1:])):
                if (high["seconds"] >= IMPORTANT_MIN_SECONDS and low["seconds"] > 0
                        and high["seconds"] >= 2 * low["seconds"]):
                    for important in rows[:index + 1]:
                        important["important"] = True
                    break
        return {"apps": apps, "items": items}
