"""Progress for one attempt. No subtitle text, filenames or provider logs."""

import asyncio
import re
import time
import wave
from datetime import datetime, timezone
from itertools import accumulate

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
    p = dict(percent=None, elapsed_seconds=0, eta_seconds=None)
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
    # Called on a fresh database row only. Age the estimate between worker updates.
    p = t["progress"]
    at = p.get("elapsed_seconds", 0)
    elapsed(t)
    if p.get("eta_seconds") is not None:
        remaining = p["eta_seconds"] - max(0, p["elapsed_seconds"] - at)
        p["eta_seconds"] = remaining if remaining > 0 else None
    return t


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
    def __init__(self, db, t, path, token):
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
        p["eta_seconds"] = (
            max(1, round(seconds * (total - done) / done))
            if 0 < done < total and seconds >= 5
            else None
        )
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
                if total and done <= total and tr["total_lines"] in (None, total):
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
            self.close()
            self.db.set(t, "running", stage)
