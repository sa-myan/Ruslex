"""Stage estimates from completed work. Heartbeats are never samples."""

from collections import deque
from math import ceil


def duration(seconds):
    if seconds >= 86400:
        days, hours = divmod(round(seconds / 3600), 24)
        return f"{days}d {hours}h" if hours else f"{days}d"
    hours, minutes = divmod(ceil(seconds / 60), 60)
    if not hours:
        return f"{minutes} min"
    return f"{hours}h {minutes}m" if minutes else f"{hours}h"


class StageRate:
    """Keep recent (timestamp, count) checkpoints for one stage of one run."""

    def __init__(self):
        self.key = None
        self.points = deque(maxlen=360)

    def observe(self, stage, total, completed, at):
        key = (stage, total)
        if self.key != key or (self.points and completed < self.points[-1][1]):
            self.key = key
            self.points.clear()
        if self.points:
            previous, count = self.points[-1]
            if completed == count or at <= previous:
                return
        self.points.append((at, completed))
        # Keep a baseline even for stages with long gaps between batches.
        while len(self.points) > 2 and self.points[1][0] <= at - 3600:
            self.points.popleft()

    def message(self, now):
        if len(self.points) < 2:
            return None
        stage, total = self.key
        start, baseline = self.points[0]
        last, done = self.points[-1]
        elapsed = last - start
        if elapsed < 30 or done >= total or last > now:
            return None
        # Do not continue displaying an optimistic ETA through a long stall.
        interval = elapsed / (len(self.points) - 1)
        if now - last > max(300, 3 * interval):
            return "Waiting for fresh progress to update the estimate."
        speed = (done - baseline) / elapsed
        seconds = (total - done) / speed
        left = "Under a minute" if seconds < 60 else f"About {duration(seconds)}"
        unit = {
            "Learner entries": "entries",
            "Expression checks": "batches",
            "Expression cards": "cards",
            "Proofreading pages": "pages",
            "Verifying pages": "pages",
        }.get(stage, "items")
        per_hour = speed * 3600
        rate = f"{per_hour:,.0f}" if per_hour >= 10 else f"{per_hour:.1f}"
        return f"{left} left in this stage · {rate} {unit}/hour"


class HostLoad:
    """Small Linux host sample shared by the worker and the legacy watcher."""

    def __init__(self, proc):
        self.proc = proc
        self.previous = None
        self.sampled_at = None
        self.summary = ""

    def read(self, now):
        if self.sampled_at is not None and 0 <= now - self.sampled_at < 9:
            return self.summary
        self.sampled_at = now
        try:
            with (self.proc / "stat").open() as stream:
                # Exclude guest counters already included in user/nice.
                ticks = [int(v) for v in stream.readline().split()[1:9]]
            total, idle = sum(ticks), ticks[3] + ticks[4]
            memory = {}
            for line in (self.proc / "meminfo").read_text().splitlines():
                name, _, value = line.partition(":")
                if name in {"MemAvailable", "SwapTotal", "SwapFree"}:
                    memory[name] = int(value.split()[0])
            available = memory["MemAvailable"] // 1024
            swap = (memory["SwapTotal"] - memory["SwapFree"]) // 1024
        except (OSError, ValueError, KeyError, IndexError):
            # Monitoring must also work without Linux procfs.
            self.previous = None
            self.summary = ""
            return ""
        parts = []
        if self.previous:
            elapsed = total - self.previous[0]
            busy = elapsed - (idle - self.previous[1])
            if elapsed > 0 and 0 <= busy <= elapsed:
                parts.append(f"Host CPU {busy / elapsed:.0%}")
        self.previous = total, idle
        parts.extend([f"{available:,} MiB RAM available", f"{swap:,} MiB swap used"])
        self.summary = " · ".join(parts)
        return self.summary
