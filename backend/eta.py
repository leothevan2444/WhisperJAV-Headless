"""Local throughput estimates. Only successful, retained attempts are samples."""

from collections import deque
from dataclasses import dataclass
from statistics import median


class Pace:
    """Seconds per unit, blending the full run with the last five intervals."""

    def __init__(self):
        self.samples = deque(maxlen=6)
        self.cost = None

    def remaining(self, seconds, done, total):
        if done >= total:
            return None
        if self.samples and done <= self.samples[-1][1]:
            return None
        self.samples.append((seconds, done))
        if seconds < 5 or not done:
            return None
        cost = seconds / done
        start, at = self.samples[0]
        # Ignore bursts of buffered log messages when estimating recent speed.
        if at and seconds - start >= 5:
            recent = (seconds - start) / (done - at)
            cost = 0.6 * recent + 0.4 * cost
        if self.cost is not None:
            cost = 0.5 * self.cost + 0.5 * cost
        self.cost = cost
        return max(1, round(cost * (total - done)))


def signature(t, translate):
    e = t["effective"]
    if translate:
        tr = t["request"]["translation"]
        return (
            e.get("provider_ref"),
            tr.get("provider"),
            tr.get("model"),
            tr.get("target"),
            tuple(
                e.get("local_translation", {}).get(k)
                for k in ("model_sha256", "threads", "runtime_build", "prompt_version")
            ),
            e.get("language"),
        )
    return tuple(
        e.get(k)
        for k in (
            "pipeline",
            "model",
            "model_ref",
            "device",
            "threads",
            "language",
            "direct_to_english",
        )
    )


def typical(samples, parallel):
    matching = [value for count, value in samples if count == parallel]
    values = matching or [value for _, value in samples]
    return median(values) if values else None


@dataclass
class Forecast:
    # Full phase (including startup), cleanup after live counters, next phase.
    phase: float | None = None
    tail: float = 0
    following: float | None = 0

    correction: float = 1.0
    scene_cost: float | None = None
    scene_translation: float | None = None

    def scenes(self, seconds):
        # Older attempts recorded the length of speech slices, not the input.
        # Keep the two duration bases separate.
        if self.scene_translation is not None:
            self.following = seconds * self.scene_translation
        if self.scene_cost:
            return self.total(seconds * self.scene_cost)
        return None

    def cleanup(self):
        if self.tail or self.following:
            return self.total(0)
        return None

    def total(self, live=None):
        current = self.phase if live is None else live + self.tail
        if current is not None and self.following is not None:
            return max(1, round(current + self.following))
        return None


def forecast(t, history, translate, parallel, translation_parallel):
    p = t["progress"]
    media = t["effective"].get("media_seconds")
    asr, density, translation, tails = [], [], [], []
    startups = []
    scene_cost, scene_density = [], []
    ratios = []
    for old, durations in history:
        op = old["progress"]
        a = op.get("transcription", {})
        tr = op.get("translation", {})
        part = tr if translate else a
        sample = part.get("timing_sample")
        if (
            sample
            and sample.get("end")
            and durations.get("translating" if translate else "transcribing")
            and signature(t, translate) == signature(old, translate)
        ):
            actual = sample["end"] - sample["at"]
            if actual >= 5 and sample["raw"] >= 5:
                ratios.append((part.get("peak_parallel"), actual / sample["raw"]))
        if not translate and a and signature(t, False) == signature(old, False):
            length = old["effective"].get("media_seconds")
            count = a.get("peak_parallel")
            seconds = sum(
                v
                for k, v in durations.items()
                if k not in ("translating", "finalizing")
            )
            lines = a.get("subtitle_lines") or tr.get("total_lines")
            if seconds and length:
                asr.append((count, seconds / length))
                if lines:
                    density.append((count, lines / length))
            if durations.get("transcribing"):
                if a.get("total_seconds"):
                    scene_cost.append(
                        (count, durations["transcribing"] / a["total_seconds"])
                    )
                    if lines:
                        scene_density.append((count, lines / a["total_seconds"]))
                tails.append(
                    (
                        count,
                        durations.get("postprocessing", 0)
                        + durations.get("validating", 0),
                    )
                )
        if (
            "translation" in p
            and tr.get("total_lines")
            and durations.get("translating")
            and signature(t, True) == signature(old, True)
        ):
            count = tr.get("peak_parallel")
            tail = durations.get("finalizing", 0)
            lines = tr["total_lines"] - tr.get("restored_lines", 0)
            if lines:
                translation.append(
                    (
                        count,
                        (durations["translating"] - tr.get("startup_seconds", 0) + tail)
                        / lines,
                    )
                )
                if tr.get("startup_seconds"):
                    startups.append((count, tr["startup_seconds"]))
            if translate:
                tails.append((count, tail))
    result = Forecast(tail=typical(tails, parallel) or 0)
    matching = [ratio for count, ratio in ratios if count == parallel]
    if len(matching) >= 3:
        result.correction = min(1.25, max(0.75, median(matching)))
    rate = typical(translation, translation_parallel)
    if translate:
        if rate:
            result.phase = (typical(startups, translation_parallel) or 0) + rate * p[
                "translation"
            ]["total_lines"]
    else:
        result.scene_cost = typical(scene_cost, parallel)
        cost = typical(asr, parallel)
        if cost and media:
            result.phase = cost * media
        if "translation" in p:
            speech_lines = typical(scene_density, parallel)
            if speech_lines and rate:
                result.scene_translation = speech_lines * rate
            lines = typical(density, parallel)
            result.following = (
                media * lines * rate if media and lines and rate else None
            )
    return result
