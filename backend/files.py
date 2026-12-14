import asyncio
import json
import os
import re
import shutil
import stat
import uuid
from pathlib import Path

from .schema import require

AUDIO = set(".wav .mp3 .flac .aac .m4a .m4b .ogg .opus .wma".split())
VIDEO = set(
    ".mp4 .mkv .avi .mov .webm .ts .m4v .wmv .flv .m2ts .vob .mpg .mpeg".split()
)


def open_source(path, roots):
    p = Path(path)
    require(p.is_absolute() and ".." not in p.parts, "需要允许目录中的绝对路径")
    root = next((r for r in roots if p.is_relative_to(r)), None)
    require(root is not None and p != root, "路径不在允许范围")
    fd = os.open(root, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        for name in p.relative_to(root).parts:
            nxt = os.open(name, os.O_NOFOLLOW | os.O_RDONLY | os.O_NONBLOCK, dir_fd=fd)
            os.close(fd)
            fd = nxt
        s = os.fstat(fd)
        require(stat.S_ISREG(s.st_mode), "只支持普通文件")
        f = os.fdopen(fd, "rb")
        fd = None
        return f, [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns]
    finally:
        if fd is not None:
            os.close(fd)


async def inspect(path, roots):
    try:
        f, identity = open_source(path, roots)
    except (OSError, ValueError):
        require(False, "无法访问输入文件或路径含符号链接")
    with f:
        p = await asyncio.create_subprocess_exec(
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
            "stream=index",
            "-of",
            "csv=p=0",
            f"/proc/self/fd/{f.fileno()}",
            pass_fds=(f.fileno(),),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            out, _ = await asyncio.wait_for(p.communicate(), 30)
        except BaseException:
            if p.returncode is None:
                p.kill()
            await p.wait()
            raise
        require(p.returncode == 0 and out.strip(), "音轨缺失或容器格式不支持")
    return identity


async def prepare_source(t, dst, roots):
    f, i = open_source(t["source"]["path"], roots)
    with f, dst.open("xb") as out:
        if i != t["source"]["identity"]:
            raise ValueError("input_changed")
        while chunk := await asyncio.to_thread(f.read, 1024 * 1024):
            await asyncio.to_thread(out.write, chunk)
        s = os.fstat(f.fileno())
        if [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns] != i:
            raise ValueError("input_changed")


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
    language = (
        "zh"
        if role == "translation"
        else (
            "en"
            if t["request"]["task_type"] == "direct-to-english"
            else t["effective"]["language"]
        )
    )
    a = dict(
        id=uid,
        role=role,
        language=language,
        name=role + p.suffix,
        format=p.suffix[1:],
        size=target.stat().st_size,
        partial=partial,
        attempt=t["attempt"],
    )
    t["artifacts"].append(a)
