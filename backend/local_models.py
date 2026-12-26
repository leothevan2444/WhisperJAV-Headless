"""Release-pinned local translation assets. No network or automatic downloads."""

import asyncio
import hashlib
import json
import os
from pathlib import Path

from .sampling import cgroup_root

MODELS = json.loads(Path(__file__).with_name("local_models.json").read_text())
SERVER = Path("/opt/llama/llama-server")
BUILD = "ollama-0.40.25-cpu"
PROMPT = "将以下文本翻译为简体中文，注意只需要输出翻译后的结果，不要额外解释：\n"
CONTEXT = 4096
MAX_OUTPUT = 1820


class LocalError(Exception):
    pass


def cpu_limit():
    count = len(os.sched_getaffinity(0))
    try:
        quota, period = (
            ((cgroup_root() or Path("/sys/fs/cgroup")) / "cpu.max").read_text().split()
        )
        return max(1, min(count, int(quota) // int(period)))
    except (OSError, ValueError):
        return count


def snapshot(profile, threads):
    m = MODELS[profile]
    return dict(
        profile=profile,
        model_id=m["model_id"],
        model_sha256=m["sha256"],
        threads=threads,
        runtime_build=BUILD,
        prompt_version="ja-zh-v1",
        temperature=0,
        context=CONTEXT,
        max_tokens=MAX_OUTPUT,
        top_p=0.8,
        top_k=20,
        repeat_penalty=1.05,
    )


def hash_block(f, h):
    chunk = f.read(4 * 1024**2)
    if chunk:
        h.update(chunk)
    return bool(chunk)


class Registry:
    def __init__(self, root):
        self.root = root / "translation"
        self.verified = {}
        self.lock = asyncio.Lock()
        self.scanning = False
        self.revision = 0
        self.previous = None

    def revision_id(self):
        statuses = tuple(self.status(k) for k in MODELS)
        if statuses != self.previous:
            self.revision += 1
            self.previous = statuses
        return self.revision

    async def watch(self):
        while True:
            await self.scan()
            await asyncio.sleep(30)

    def path(self, profile):
        return self.root / (MODELS[profile]["model_id"] + ".gguf")

    def identity(self, profile):
        p = self.path(profile)
        try:
            if self.root.is_symlink() or p.is_symlink() or not p.is_file():
                return None
            st = p.stat()
            return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns
        except OSError:
            return None

    def status(self, profile):
        if not os.access(SERVER, os.X_OK):
            return "engine_missing"
        identity = self.identity(profile)
        if identity is None:
            return "missing"
        if identity[2] != MODELS[profile]["bytes"]:
            return "invalid"
        saved, ok = self.verified.get(profile, (None, False))
        if identity != saved:
            return "checking" if self.scanning else "unchecked"
        return "ready" if ok else "invalid"

    def describe(self):
        return {
            k: dict(label=v["label"], model_id=v["model_id"], status=self.status(k))
            for k, v in MODELS.items()
        }

    def check(self, profile):
        state = self.status(profile)
        if state != "ready":
            raise LocalError(
                {
                    "engine_missing": "local_engine_unavailable",
                    "missing": "local_model_missing",
                }.get(state, "local_model_invalid")
            )

    async def scan(self, force=False):
        async with self.lock:
            if not force and not any(self.status(k) == "unchecked" for k in MODELS):
                return
            self.scanning = True
            try:
                for key, m in MODELS.items():
                    identity = self.identity(key)
                    if not identity or identity[2] != m["bytes"]:
                        self.verified.pop(key, None)
                        continue
                    if not force and identity == self.verified.get(key, (None,))[0]:
                        continue
                    try:
                        with self.path(key).open("rb") as f:
                            h = hashlib.sha256()
                            while await asyncio.to_thread(hash_block, f, h):
                                pass
                        ok = h.hexdigest() == m["sha256"]
                    except OSError:
                        ok = False
                    self.verified[key] = (identity, ok)
            finally:
                self.scanning = False
