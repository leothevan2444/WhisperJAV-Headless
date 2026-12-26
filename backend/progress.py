"""Progress for one attempt. No subtitle text, filenames or provider logs."""

import asyncio
import re
import time
import wave
from datetime import datetime, timedelta, timezone
from itertools import accumulate

from .eta import Forecast, Pace

SCENE = re.compile(r"Transcribing:\s*\[[^\]]*\]\s*(\d{1,9})/(\d{1,9})(?=\s)")
STAGES = {
    "Extracting the audio": "extracting",
    "Audio ready": "scene_detection",
    "Starting auditok scene detection": "scene_detection",
    "Initializing ASR model": "loading_model",
    "Transcribing": "transcribing",
    "Post-processing": "postprocessing",
}


def initial(t, stage):
    p = dict(
        percent=None,
        elapsed_seconds=0,
        eta_seconds=None,
        task_eta_seconds=None,
        estimated_completion_at=None,
    )
    if t["task_type"] == "transcribe":
        p["transcription"] = dict(
            percent=None,
            current_scene=None,
            total_scenes=None,
            processed_seconds=None,
            total_seconds=None,
        )
        if stage == "waiting_translation":
            p["transcription"].update(
                t.get("progress", {}).get("transcription", {}), percent=100
            )
    if t["task_type"] == "translate" or t["request"]["translation"]["enabled"]:
        p["translation"] = dict(percent=None, completed_lines=0, total_lines=None)
    return p


def elapsed(t):
    if t.get("started_at"):
        end = (
            datetime.fromisoformat(t["ended_at"])
            if t.get("ended_at")
            else datetime.now(timezone.utc)
        )
        t["progress"]["elapsed_seconds"] = max(
            0, int((end - datetime.fromisoformat(t["started_at"])).total_seconds())
        )
    return t


def snapshot(t):
    p = t["progress"]
    at = p.get("elapsed_seconds", 0)
    elapsed(t)
    age = max(0, p["elapsed_seconds"] - at)
    for key in ("eta_seconds", "task_eta_seconds"):
        left = (p.get(key) or 0) - age
        p[key] = left if t.get("status") == "running" and left > 0 else None
    if not p["task_eta_seconds"]:
        p["estimated_completion_at"] = None
    return t


def predict(t, seconds):
    snapshot(t)
    p = t["progress"]
    # Invalid metadata must never overflow datetime or fail the actual job.
    end = None
    if seconds:
        try:
            end = (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()
        except OverflowError:
            seconds = None
    p["task_eta_seconds"] = seconds
    p["estimated_completion_at"] = end


def timeline(root, total):
    # Only trust one complete, ordered series of actual ASR scene WAVs.
    try:
        files = {}
        for path in root.rglob("*_scene_*.wav"):
            match = re.fullmatch(r"(.+)_scene_(\d{4,9})\.wav", path.name)
            if match:
                files.setdefault((path.parent, match[1]), {})[int(match[2])] = path
        if len(files) != 1:
            return None
        group = next(iter(files.values()))
        if (
            len(group) != total
            or min(group) not in (0, 1)
            or max(group) - min(group) != total - 1
        ):
            return None
        durations = []
        for i in sorted(group):
            with wave.open(str(group[i]), "rb") as audio:
                seconds = audio.getnframes() / audio.getframerate()
                if seconds <= 0:
                    return None
                durations.append(seconds)
        return list(accumulate(durations, initial=0.0))
    except (OSError, EOFError, wave.Error, ValueError, ZeroDivisionError):
        return None


class Reporter:
    def __init__(self, db, t, path, token, forecast=None):
        self.forecast = forecast or Forecast()
        self.pace = Pace()
        self.offset = 0
        self.db, self.t, self.path, self.token = db, t, path, token
        self.times = None
        self.start = time.monotonic() if token else None
        self.last = self.start
        self.timer = None

    def flush(self):
        self.timer = None
        if self.t["status"] == "running":
            self.db.save_progress(self.t)
            self.last = time.monotonic()

    def close(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None

    def update(self, stage, done, total):
        t = self.t
        now = time.monotonic()
        if self.start is None:
            self.start = now
        seconds = now - self.start
        p = t["progress"]
        key = "translation" if stage == "translating" else "transcription"
        # Reserve 100 for verified output. The last batch can still fail validation.
        p[key]["percent"] = min(99.9, int(1000 * done / total) / 10)
        live = self.pace.remaining(seconds, done - self.offset, total - self.offset)
        if live is not None:
            raw = live
            live = max(1, round(raw * self.forecast.correction))
            predict(t, self.forecast.total(live))
            if 0.25 <= done / total <= 0.8:
                p[key].setdefault(
                    "timing_sample",
                    dict(
                        at=time.time(),
                        raw=raw,
                        estimate=live,
                        task_estimate=p["task_eta_seconds"],
                    ),
                )
            p["eta_seconds"] = live
        elif done >= total:
            predict(t, None)
            p["eta_seconds"] = None
        if stage != t["stage"]:
            self.close()
            self.db.set(t, "running", stage)
            self.last = now
        elif self.last is None or now - self.last >= 1:
            self.close()
            self.flush()
        elif self.timer is None:
            self.timer = asyncio.get_running_loop().call_later(
                1 - (now - self.last), self.flush
            )

    async def line(self, line):
        t = self.t
        if t["status"] != "running":
            return
        if self.token:
            match = re.fullmatch(self.token + r" (\d{1,9})/(\d{1,9})", line)
            if match:
                done, total = map(int, match.groups())
                tr = t["progress"]["translation"]
                if (
                    total
                    and done <= total
                    and done > tr["completed_lines"]
                    and tr["total_lines"] in (None, total)
                ):
                    tr.update(completed_lines=done, total_lines=total)
                    self.update("translating", done, total)
            return
        match = SCENE.search(line)
        if match:
            i, n = map(int, match.groups())
            part = t["progress"]["transcription"]
            if (
                not 1 <= i <= n
                or part["total_scenes"] not in (None, n)
                or i <= (part["current_scene"] or 0)
            ):
                return
            if not part["total_scenes"]:
                self.times = await asyncio.to_thread(
                    timeline, self.path / "temp" / "engine", n
                )
                if t["status"] != "running":
                    return
                if self.times:
                    estimate = self.forecast.scenes(self.times[-1])
                    if estimate and i == 1:
                        predict(t, estimate)
            part.update(current_scene=i, total_scenes=n)
            if self.times:
                done, total = self.times[i - 1], self.times[-1]
                part.update(
                    processed_seconds=round(done, 3), total_seconds=round(total, 3)
                )
            else:
                done, total = i - 1, n
            self.update("transcribing", done, total)
            return
        stage = next((s for word, s in STAGES.items() if word in line), None)
        if stage and stage != t["stage"]:
            if stage == "postprocessing":
                predict(t, self.forecast.cleanup())
            self.close()
            self.db.set(t, "running", stage)
