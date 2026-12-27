"""Bounded resource sampling, decoupled from the job scheduler."""

import asyncio
import json
import logging
import time
from collections import defaultdict
from statistics import mean

from .sampling import Reader, processes

MEASURES = (
    "cpu_cores",
    "memory_bytes",
    "read_bps",
    "write_bps",
    "gpu_percent",
    "vram_bytes",
)


def rollup(points):
    out = {"samples": len(points)}
    for key in MEASURES:
        values = [p[key] for p in points if p.get(key) is not None]
        if values:
            out[key] = round(mean(values), 4)
            out["peak_" + key] = max(values)
    return out


def combine(rows):
    if not rows:
        return None
    total = {
        k: sum(row[k] for row in rows)
        for k in ("samples", "seconds", "cpu_seconds", "rss_area")
    }
    for k in ("read_bytes", "write_bytes"):
        total[k] = (
            sum(row[k] for row in rows)
            if all(row[k] is not None for row in rows)
            else None
        )
    for k in ("peak_cpu", "peak_rss"):
        total[k] = max(row[k] for row in rows)
    return total


def summary(rows):
    result = combine(rows)
    if result:
        result["avg_cpu"] = result["cpu_seconds"] / result["seconds"]
        result["avg_rss"] = result.pop("rss_area") / result["seconds"]
    return result


class Worker:
    def __init__(self, t):
        self.owners = {t["id"]: t}
        self.phase = (
            "translation"
            if t["stage"] in ("translating", "finalizing")
            else "transcription"
        )
        self.last = time.monotonic()
        self.previous = {}

    def measure(self, now, processes, stage, records):
        dt = now - self.last
        if not processes or dt <= 0:
            return

        def delta(index):
            amount = 0
            for pid, values in processes.items():
                start = self.previous.get(pid, (0, 0, 0, 0))[index]
                if values[index] is None or start is None:
                    return None
                amount += max(0, values[index] - start)
            return amount

        cpu = delta(0)
        rss = sum(p[1] for p in processes.values())
        # Sample the PID tree once; divide shared CPU, memory and I/O
        # by the number of translation jobs attached at this sample.
        shares = len(self.owners)
        cpu /= shares
        rss /= shares
        for task in self.owners.values():
            row = records.setdefault(
                (task["id"], task["attempt"], self.phase, stage),
                dict(
                    samples=0,
                    seconds=0,
                    cpu_seconds=0,
                    rss_area=0,
                    peak_cpu=0,
                    peak_rss=0,
                    read_bytes=0,
                    write_bytes=0,
                ),
            )
            row["seconds"] += dt
            row["samples"] += 1
            row["cpu_seconds"] += cpu
            row["rss_area"] += dt * rss
            row["peak_rss"] = max(row["peak_rss"], rss)
            row["peak_cpu"] = max(row["peak_cpu"], cpu / dt)
            for k, i in (("read_bytes", 2), ("write_bytes", 3)):
                value = delta(i)
                if value is not None:
                    value /= shares
                row[k] = None if value is None or row[k] is None else row[k] + value
        self.previous = processes
        self.last = now


class Monitor:
    def __init__(self, db, config):
        self.db = db
        self.config = config
        self.reader = Reader()
        self.workers = {}
        self.records = {}
        self.pending = []
        self.latest = None
        self.wake = asyncio.Event()
        self.last_flush = self.last_sweep = 0

    def attach(self, pid, t, reused=False):
        self.workers[pid] = Worker(t)
        if reused:
            self.workers[pid].previous = processes([pid])[pid]
        self.wake.set()

    def share(self, pid, t):
        worker = self.workers.get(pid)
        if not worker:
            self.attach(pid, t, reused=True)
        else:
            worker.owners[t["id"]] = t

    def detach(self, pid, task=None):
        worker = self.workers.get(pid)
        if task and worker:
            worker.owners.pop(task["id"], None)
            if worker.owners:
                return
        self.workers.pop(pid, None)

    def release(self, task, attempt):
        self.flush()
        for key in list(self.records):
            if key[:2] == (task, attempt):
                self.records.pop(key)

    async def loop(self):
        while True:
            self.wake.clear()
            workers = {
                pid: (w, next(iter(w.owners.values()))["stage"])
                for pid, w in self.workers.items()
            }
            try:
                now, point, groups = await asyncio.to_thread(
                    self.reader.sample, list(workers)
                )
                self.latest = point
                if self.db.publish:
                    self.db.publish(None, dict(event="resources.sample", sample=point))
                self.pending.append(point)
                for pid, (worker, stage) in workers.items():
                    if self.workers.get(pid) is worker:
                        worker.measure(now, groups[pid], stage, self.records)
                if now - self.last_flush >= 10:
                    self.flush()
            except Exception:
                logging.exception("Resource sampling unavailable")
            interval = (
                self.config.execution.sample_seconds
                if self.workers
                else self.config.execution.idle_sample_seconds
            )
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=interval)
                await asyncio.sleep(0.25)
            except TimeoutError:
                pass

    def flush(self):
        try:
            self.save(time.time())
            self.last_flush = time.monotonic()
        except Exception:
            logging.exception("Resource samples could not be saved")
            self.pending = self.pending[-60:]

    def save(self, now):
        config = self.config.execution
        sweep = now - self.last_sweep >= 600
        with self.db.db.begin() as c:
            sql = c.exec_driver_sql
            if self.pending:
                sql(
                    "INSERT OR REPLACE INTO resource_series VALUES(0,?,?)",
                    [(p["at"], json.dumps(p)) for p in self.pending],
                )
                for minute in {int(p["at"] // 60) * 60 for p in self.pending}:
                    points = [
                        json.loads(row[0])
                        for row in sql(
                            "SELECT body FROM resource_series WHERE resolution=0 AND at>=? AND at<?",
                            (minute, minute + 60),
                        )
                    ]
                    sql(
                        "INSERT OR REPLACE INTO resource_series VALUES(60,?,?)",
                        (minute, json.dumps(dict(at=minute, **rollup(points)))),
                    )
            if self.records:
                sql(
                    "INSERT OR REPLACE INTO resource_usage VALUES(?,?,?,?,?)",
                    [(*key, json.dumps(value)) for key, value in self.records.items()],
                )
            if sweep:
                for res, age in (
                    (0, config.raw_hours * 3600),
                    (60, config.minute_days * 86400),
                ):
                    sql(
                        "DELETE FROM resource_series WHERE resolution=? AND at<?",
                        (res, now - age),
                    )
        self.pending.clear()
        if sweep:
            self.last_sweep = now

    def history(self, minutes, until=None, after=0):
        resolution = 0 if minutes <= 60 else 60
        end = min(time.time(), until) if until is not None else time.time()
        start = end - minutes * 60
        points = [
            json.loads(body)
            for (body,) in self.db.rows(
                "SELECT body FROM resource_series WHERE resolution=? AND at>=? AND at<=? AND at>? ORDER BY at",
                resolution,
                start,
                end,
                after,
            )
        ]
        if not resolution:
            points.extend(
                p for p in self.pending if start <= p["at"] <= end and p["at"] > after
            )
        return dict(
            resolution=resolution,
            points=points,
            latest=self.latest,
            until=end,
            interval=max(
                self.config.execution.sample_seconds,
                self.config.execution.idle_sample_seconds,
            ),
        )

    def details(self, task):
        rows = {
            (task, i, p, s): json.loads(b)
            for i, p, s, b in self.db.rows(
                "SELECT attempt,phase,stage,body FROM resource_usage WHERE task=? ORDER BY attempt, rowid",
                task,
            )
        }
        rows.update({key: v for key, v in self.records.items() if key[0] == task})
        result = defaultdict(list)
        for (_, attempt, phase, stage), data in rows.items():
            result[attempt].append(dict(phase=phase, stage=stage, **data))
        return [
            dict(
                attempt=i,
                total=summary(parts),
                stages=[
                    dict(stage=p["stage"], phase=p["phase"], **summary([p]))
                    for p in parts
                ],
            )
            for i, parts in result.items()
        ]
