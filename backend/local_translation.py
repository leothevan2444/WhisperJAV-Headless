"""Stable cue identity, durable progress and deterministic rendering."""

import asyncio
import hashlib
import json
import os
import re
import time

import httpx

from .local_models import LocalError
from .progress import Reporter, predict

# Match kana letters, including half-width katakana. Separators, length
# marks, iteration marks and standalone diacritics carry no lexical content.
KANA = re.compile(r"[ぁ-ゖゟァ-ヺヿㇰ-ㇿｦ-ｯｱ-ﾝ]")
INVALID = re.compile(
    r"-->|</?(?:scene|summary|translation|original|subtitle)\b|(?:Original|翻译|Translation)>|\x60\x60\x60|^#\d+|[\x00-\x08\x0b-\x1f]",
    re.I | re.M,
)
CUE = re.compile(
    r"(?m)^(\d+)\s*\n(\d+:\d\d:\d\d[,.]\d{3}\s*-->\s*\d+:\d\d:\d\d[,.]\d{3})[ \t]*\n"
)


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def clean(text):
    if not isinstance(text, str) or not text.strip() or INVALID.search(text):
        raise ValueError("invalid_translation")
    return " ".join(text.splitlines()).strip()


def parse(text):
    parts = CUE.split(text.strip())
    if parts[0] or len(parts) == 1:
        raise LocalError("invalid_output")
    rows = []
    for n, stamp, body in zip(parts[1::3], parts[2::3], parts[3::3]):
        if not body.strip() or "-->" in body:
            raise LocalError("invalid_output")
        rows.append((n, stamp, " ".join(body.strip().splitlines())))
    return rows


def resume(directory, manifest, rows):
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / "manifest.json"
    journal = directory / "results.jsonl"
    result = {}
    try:
        if path.exists():
            if json.loads(path.read_text()) != manifest:
                raise ValueError()
        else:
            if journal.exists():
                raise ValueError()
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(manifest))
            tmp.replace(path)
        if journal.exists():
            with journal.open("r+b") as f:
                while line := f.readline():
                    if not line.endswith(b"\n"):
                        f.truncate(f.tell() - len(line))
                        break
                    record = json.loads(line)
                    if not isinstance(record, list):
                        raise ValueError()
                    i, source, value = record
                    if (
                        type(i) is not int
                        or not 0 <= i < len(rows)
                        or i > len(result)
                        or source != digest(rows[i][2])
                        or clean(value) != value
                        or result.get(i, value) != value
                    ):
                        raise ValueError()
                    result[i] = value
    except (ValueError, TypeError):
        raise LocalError("local_checkpoint_invalid") from None
    return journal, result


async def translate_cue(server, p, t, body, reporter, stall_seconds):
    spec = t["effective"]["local_translation"]
    part = t["progress"]["translation"]
    # A cue counts as progress only after validation. Model
    # loading, reconnects and retries share its time budget.
    deadline = asyncio.timeout(stall_seconds)
    try:
        async with deadline:
            for attempt in range(p.max_retries + 1):
                await server.ensure(spec, p.local, t)
                if "startup_seconds" not in part:
                    part["startup_seconds"] = round(
                        time.monotonic() - reporter.start, 3
                    )
                    reporter.start = time.monotonic()
                request_start = time.monotonic()
                try:
                    async with asyncio.timeout(p.local.request_timeout_seconds):
                        value = clean(await server.generate(body))
                    return value, time.monotonic() - request_start
                except (
                    ValueError,
                    KeyError,
                    IndexError,
                    TypeError,
                    httpx.HTTPError,
                    TimeoutError,
                ):
                    await server.retry()
                    if attempt == p.max_retries:
                        raise LocalError("translation_incomplete") from None
                    part["retries"] = part.get("retries", 0) + 1
    except TimeoutError:
        if not deadline.expired():
            raise
        raise LocalError("local_translation_stalled") from None


async def translate(rt, t, src, out, p, estimate):
    stall_seconds = rt.cfg.execution.local_translation_stall_seconds
    spec = t["effective"]["local_translation"]
    text = src.read_text(encoding="utf-8-sig")
    rows = parse(text)
    part = t["progress"]["translation"]
    total = len(rows)
    if total != part["total_lines"]:
        raise LocalError("invalid_output")
    manifest = dict(source=digest(text), spec=spec, total=total, language="ja-zh")
    directory = rt.folder(t) / "local-translation"
    if t["attempt"] > 1 and not directory.exists():
        t["warnings"].append("local_fresh_start")
    journal, results = resume(directory, manifest, rows)
    if estimate.phase and results:
        estimate.phase *= 1 - len(results) / total
        predict(t, estimate.total())
    part.update(restored_lines=len(results), completed_lines=len(results))
    reporter = Reporter(rt.db, t, rt.attempt(t), None, estimate)
    reporter.offset = len(results)
    reporter.update("translating", len(results), total)
    server = rt.local
    error = None
    generated = 0
    try:
        async with server.session(p.local, t):
            with journal.open("a") as f:
                flushed = time.monotonic()
                for i, (n, stamp, body) in enumerate(rows):
                    if i in results:
                        continue
                    if rt.disk()["blocked"]:
                        raise LocalError("local_disk_full")
                    value, duration = await translate_cue(
                        server, p, t, body, reporter, stall_seconds
                    )
                    if generated == 0:
                        part["first_line_seconds"] = round(duration, 3)
                    else:
                        part["warm_seconds"] = round(
                            part.get("warm_seconds", 0) + duration, 3
                        )
                    generated += 1
                    f.write(
                        json.dumps([i, digest(body), value], ensure_ascii=False) + "\n"
                    )
                    results[i] = value
                    if len(results) % 10 == 0 or time.monotonic() - flushed >= 5:
                        f.flush()
                        os.fsync(f.fileno())
                        flushed = time.monotonic()
                    part["completed_lines"] = len(results)
                    reporter.update("translating", len(results), total)
                f.flush()
                os.fsync(f.fileno())
    except LocalError as ex:
        part["failed_line"] = len(results) + 1
        error = ex
    finally:
        reporter.close()
    if results:
        kana = sum(bool(KANA.search(v)) for v in results.values())
        part["repeat_lines"] = sum(
            bool(re.search(r"(.{3,24})\1{3}", v)) for v in results.values()
        )
        part["length_lines"] = sum(
            len(v) > max(40, len(rows[i][2]) * 4) for i, v in results.items()
        )
        for name in ("repeat", "length"):
            if part[name + "_lines"]:
                t["warnings"].append("local_" + name)
        part["kana_lines"] = kana
        if kana:
            t["warnings"].append("local_kana")
        out.write_text(
            "".join(
                f"{n}\n{stamp}\n{results[i]}\n\n"
                for i, (n, stamp, _) in enumerate(rows)
                if i in results
            )
        )
    if error:
        if results:
            t["warnings"].append("translation_incomplete")
            await rt.export(t, out, "translation", True)
        raise error
