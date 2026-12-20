"""Performance of retained final attempts. Report no user content."""

import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from statistics import mean

from .monitor import summary


def ratio(a, b):
    return round(a / b, 4) if b else None


def busy_time(windows):
    # Two simultaneous jobs only consume one wall-clock interval.
    end = 0
    total = 0
    for left, right in sorted(windows):
        total += max(0, right - max(end, left))
        end = max(end, right)
    return total


def summarize(db, days, offset):
    tz = timezone(timedelta(minutes=offset))
    since = None
    if days:
        start = datetime.now(tz).replace(
            hour=0, minute=0, second=0, microsecond=0
        ) - timedelta(days=days - 1)
        since = start.astimezone(timezone.utc).isoformat()
    states, errors = Counter(), Counter()
    waits = []
    windows = []
    groups = defaultdict(
        lambda: dict(
            count=0,
            units=0,
            seconds=0,
            windows=[],
            records=[],
            sample_units=0,
            measured=0,
        )
    )
    deviations = defaultdict(list)
    media = lines = asr_time = translation_time = 0
    for body, events in db.history_rows(since):
        t = json.loads(body)
        states[t["status"]] += 1
        if t["status"] == "failed":
            errors[t.get("error") or "unknown"] += 1
        points = json.loads(events)
        spans = defaultdict(list)
        queued = 0
        for (a, state, stage), (b, _, _) in zip(points, points[1:]):
            left, right = (
                datetime.fromisoformat(a).timestamp(),
                datetime.fromisoformat(b).timestamp(),
            )
            if right <= left:
                continue
            if state == "queued":
                queued += right - left
            if state == "running":
                phase = (
                    "translation"
                    if stage in ("translating", "finalizing")
                    else "transcription"
                )
                spans[phase].append((left, right))
        if spans:
            waits.append(queued)
        if t["status"] != "succeeded":
            continue
        e = t["effective"]
        for phase, intervals in spans.items():
            part = t["progress"].get(phase, {})
            sample = part.get("timing_sample")
            if sample:
                for key in (phase, "task"):
                    estimate = (
                        sample["estimate"] if key == phase else sample["task_estimate"]
                    )
                    if estimate is None:
                        continue
                    end = sample.get("end") if key == phase else None
                    at = sample["at"]
                    actual = sum(
                        max(0, min(b, end or b) - max(a, at))
                        for label, items in spans.items()
                        if key in ("task", label)
                        for a, b in items
                    )
                    if actual > 0:
                        deviations[key].append(abs(estimate - actual))
            seconds = busy_time(intervals)
            if phase == "transcription":
                units = e.get("media_seconds")
                if not units:
                    continue
                media += units
                asr_time += seconds
                windows.extend(intervals)
                label = (e["pipeline"], e["model"], e["device"], e["threads"])
            else:
                units = part.get("total_lines")
                if not units:
                    continue
                lines += units
                translation_time += seconds
                tr = t["request"]["translation"]
                label = (tr.get("provider"), tr.get("model"), tr.get("target"), None)
            row = groups[phase, *label, part.get("peak_parallel")]
            usage = [u["data"] for u in t.get("usage", []) if u["phase"] == phase]
            if usage:
                row["records"].extend(usage)
                row["sample_units"] += units
                row["measured"] += 1
            row["count"] += 1
            row["units"] += units
            row["seconds"] += seconds
            row["windows"].extend(intervals)
    breakdown = []
    for (phase, engine, model, device, threads, parallel), row in groups.items():
        factor = 60 if phase == "translation" else 1
        units = row["units"] * factor
        usage = summary(row["records"])
        if usage:
            usage["tasks"] = row["measured"]
            usage["cpu_per_media_hour"] = (
                ratio(usage["cpu_seconds"], row["sample_units"])
                if phase == "transcription"
                else None
            )
        breakdown.append(
            dict(
                phase=phase,
                resources=usage,
                engine=engine,
                model=model,
                device_or_target=device,
                threads=threads,
                parallel=parallel,
                count=row["count"],
                speed=ratio(units, row["seconds"]),
                throughput=ratio(units, busy_time(row["windows"])),
            )
        )
    return dict(
        days=days,
        since=since,
        counts=states,
        errors=errors,
        failure_rate=ratio(states["failed"], states["succeeded"] + states["failed"]),
        mean_wait_seconds=round(mean(waits), 2) if waits else None,
        media_seconds=round(media, 3),
        rtf=ratio(asr_time, media),
        speed=ratio(media, asr_time),
        throughput=ratio(media, busy_time(windows)),
        translated_lines=lines,
        lines_per_minute=ratio(lines * 60, translation_time),
        eta_errors={
            k: dict(samples=len(v), mean_absolute_seconds=round(mean(v), 2))
            for k, v in deviations.items()
        },
        groups=breakdown,
    )
