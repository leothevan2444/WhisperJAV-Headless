import asyncio
import json
import re
import shutil
import uuid
from pathlib import Path

from .schema import LANGUAGE_CODES, require

AUDIO = set(".wav .mp3 .flac .aac .m4a .m4b .ogg .opus .wma".split())
VIDEO = set(
    ".mp4 .mkv .avi .mov .webm .ts .m4v .wmv .flv .m2ts .vob .mpg .mpeg".split()
)


async def inspect(path):
    proc = await asyncio.create_subprocess_exec(
        "ffprobe",
        "-v",
        "error",
        "-protocol_whitelist",
        "file",
        "-format_whitelist",
        "mov,matroska,avi,mpeg,mpegts,asf,flv,wav,mp3,flac,aac,ogg",
        "-select_streams",
        "a",
        "-show_entries",
        "stream=index:format=duration",
        "-of",
        "json",
        str(path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), 30)
    except BaseException:
        proc.kill()
        await proc.wait()
        raise
    data = json.loads(out) if proc.returncode == 0 and out.strip() else {}
    require(data.get("streams"), "音轨缺失或容器格式不支持")
    try:
        duration = float(data["format"]["duration"])
    except (KeyError, TypeError, ValueError):
        return None
    return duration if 0 < duration < float("inf") else None


def cues(path):
    return re.findall(
        r"(?m)^\s*(\d+:\d\d:\d\d[,.]\d{3})\s+-->\s+(\d+:\d\d:\d\d[,.]\d{3})",
        path.read_text(encoding="utf-8-sig"),
    )


def validate(output, t):
    manifest = output / "whisperjav_run.json"
    if not manifest.is_file() or manifest.is_symlink():
        raise ValueError("bad_manifest")
    m = json.loads(manifest.read_text())
    if m["exit_status"] or len(m["files"]) != 1:
        raise ValueError("engine_failed")
    f = m["files"][0]
    state = f["state"]
    if state not in ("done", "suspect", "empty"):
        raise ValueError(
            "engine_" + state if state in ("failed", "skipped") else "bad_manifest"
        )
    if state != "done":
        t["warnings"].append(state)
    if state == "empty":
        return None
    p = Path(f["output"])
    if (
        p.resolve().parent != output
        or p.is_symlink()
        or p.suffix != ".srt"
        or not p.is_file()
        or not cues(p)
    ):
        raise ValueError("missing_output")
    return p


def publish(t, root, p, role, partial=False):
    directory = root / "artifacts"
    directory.mkdir(exist_ok=True)
    uid = uuid.uuid4().hex
    target = directory / uid
    tmp = directory / (uid + ".tmp")
    shutil.copyfile(p, tmp)
    tmp.replace(target)
    if role == "translation":
        language = LANGUAGE_CODES[t["request"]["translation"]["target"]]
    else:
        language = (
            "en"
            if t["effective"]["direct_to_english"]
            else LANGUAGE_CODES[t["effective"]["language"]]
        )
    a = dict(
        id=uid,
        role=role,
        language=language,
        name=f"{role}.{language}{p.suffix}",
        format=p.suffix[1:],
        size=target.stat().st_size,
        partial=partial,
        attempt=t["attempt"],
    )
    t["artifacts"].append(a)


def normalize_subtitle(src, dst):
    """Normalize UTF-8 SRT/WebVTT into the numbered SRT expected by the translator."""
    vtt = src.suffix == ".vtt"
    timestamp = r"(?:(\d{2,}):)?([0-5]\d):([0-5]\d)[,.](\d{3})"
    timing = re.compile(rf"{timestamp}\s+-->\s+{timestamp}(?:[ \t]+.*)?")

    def stamp(parts):
        h, m, s, ms = parts
        require(vtt or h is not None, "SRT 时间码缺少小时")
        return (int(h or 0), int(m), int(s), int(ms))

    def fmt(t):
        return "%02d:%02d:%02d,%03d" % t

    count = 0
    with src.open(encoding="utf-8-sig") as f, dst.open("x", encoding="utf-8") as out:
        if vtt:
            require(
                re.fullmatch(r"WEBVTT(?:[ \t].*)?", f.readline().strip()),
                "缺少 WEBVTT 文件头",
            )
            for line in f:
                if not line.strip():
                    break
                require("-->" not in line, "WEBVTT 文件头后需要空行")
        block = []

        def emit():
            nonlocal count
            if not block:
                return
            if vtt and block[0].split()[0] in ("NOTE", "STYLE", "REGION"):
                return
            i = 0 if "-->" in block[0] else 1
            require(
                len(block) > i + 1 and (vtt or i == 0 or block[0].isdigit()),
                "字幕缺少时间码或正文",
            )
            match = timing.fullmatch(block[i])
            require(match, "字幕时间码无效")
            start, end = stamp(match.groups()[:4]), stamp(match.groups()[4:])
            require(
                start < end and not any("-->" in line for line in block[i + 1 :]),
                "字幕时间范围或分段无效",
            )
            count += 1
            out.write(
                f"{count}\n{fmt(start)} --> {fmt(end)}\n"
                + "\n".join(block[i + 1 :])
                + "\n\n"
            )

        for line in f:
            require("\x00" not in line, "字幕必须使用 UTF-8 编码")
            if line.strip():
                block.append(line.strip())
            else:
                emit()
                block.clear()
        emit()
    require(count, "字幕没有有效内容")
