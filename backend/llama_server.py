"""One private, CPU-only inference process per scheduling runtime."""

import asyncio
import os
import secrets
import signal
import socket
import tempfile
from contextlib import asynccontextmanager, suppress

import httpx

from .local_models import CONTEXT, MAX_OUTPUT, PROMPT, SERVER, LocalError


class LlamaServer:
    def __init__(self, registry, config, monitor):
        self.registry = registry
        self.config = config
        self.monitor = monitor
        self.proc = self.client = self.loaded = None
        self.lock = asyncio.Lock()
        self.deadline = None

    async def close(self):
        self.deadline = self.loaded = None
        if self.proc:
            proc = self.proc
            self.monitor.detach(proc.pid)
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGTERM)
            try:
                await asyncio.wait_for(
                    proc.wait(), self.config.execution.cancel_timeout_seconds
                )
            except TimeoutError:
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                await proc.wait()
            self.proc = None
        if self.client:
            await self.client.aclose()
            self.client = None

    async def reap(self):
        if (
            self.proc
            and not self.lock.locked()
            and (
                self.proc.returncode is not None
                or self.deadline is not None
                and asyncio.get_running_loop().time() >= self.deadline
            )
        ):
            async with self.lock:
                await self.close()

    @asynccontextmanager
    async def session(self, options):
        async with self.lock:
            try:
                yield
            except BaseException:
                await self.close()
                raise
            finally:
                if self.proc:
                    self.monitor.detach(self.proc.pid)
                    if options.idle_seconds:
                        self.deadline = (
                            asyncio.get_running_loop().time() + options.idle_seconds
                        )
                    else:
                        await self.close()

    async def ensure(self, spec, options, task=None):
        profile = spec["profile"]
        self.registry.check(profile)
        if self.proc and self.proc.returncode is None and self.loaded == spec:
            if task and self.proc.pid not in self.monitor.workers:
                self.monitor.attach(self.proc.pid, task, reused=True)
            return
        await self.close()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        token = secrets.token_hex(32)
        self.client = httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{port}",
            headers={"Authorization": f"Bearer {token}"},
            trust_env=False,
            follow_redirects=False,
            timeout=options.request_timeout_seconds,
        )
        n = str(spec["threads"])
        try:
            with tempfile.NamedTemporaryFile(mode="w", dir="/tmp") as f:
                f.write(token + "\n")
                f.flush()
                self.proc = await asyncio.create_subprocess_exec(
                    str(SERVER),
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                    "--api-key-file",
                    f.name,
                    "--offline",
                    "--no-webui",
                    "--log-disable",
                    "-ngl",
                    "0",
                    "-np",
                    "1",
                    "-m",
                    str(self.registry.path(profile)),
                    "--alias",
                    spec["model_id"],
                    "-c",
                    str(CONTEXT),
                    "-t",
                    n,
                    "-tb",
                    n,
                    "-b",
                    "512",
                    "-ub",
                    "512",
                    "--keep",
                    "4",
                    "--load-mode",
                    "none",
                    "--jinja",
                    "--repeat-penalty",
                    "1.05",
                    "--top-k",
                    "20",
                    "--top-p",
                    "0.8",
                    "--min-p",
                    "0",
                    env={
                        "HOME": "/tmp",
                        "OMP_NUM_THREADS": n,
                        "LD_LIBRARY_PATH": str(SERVER.parent),
                    },
                    start_new_session=True,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                if task:
                    self.monitor.attach(self.proc.pid, task)
                async with asyncio.timeout(options.startup_timeout_seconds):
                    while self.proc.returncode is None:
                        try:
                            r = await self.client.get("/v1/models", timeout=2)
                            if r.status_code == 200 and any(
                                x["id"] == spec["model_id"] for x in r.json()["data"]
                            ):
                                break
                        except httpx.TransportError:
                            pass
                        await asyncio.sleep(0.25)
                    else:
                        raise LocalError("local_engine_unavailable")
                    self.loaded = spec
                    if not (await self.generate("こんにちは。")).strip():
                        raise LocalError("local_engine_unavailable")
        except (
            OSError,
            httpx.HTTPError,
            TimeoutError,
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            AttributeError,
        ) as e:
            raise LocalError("local_engine_unavailable") from e

    async def generate(self, text):
        if len(text) > CONTEXT * 4:
            raise LocalError("local_input_too_long")
        messages = [dict(role="user", content=PROMPT + text)]
        # Byte length conservatively bounds short inputs. Tokenize long ones
        # with the running GGUF's template, reserving space for the completion.
        if len(text.encode()) > CONTEXT - MAX_OUTPUT - 256:
            r = await self.client.post("/apply-template", json={"messages": messages})
            r.raise_for_status()
            r = await self.client.post(
                "/tokenize", json=dict(content=r.json()["prompt"], parse_special=True)
            )
            r.raise_for_status()
            if len(r.json()["tokens"]) + MAX_OUTPUT > CONTEXT:
                raise LocalError("local_input_too_long")
        r = await self.client.post(
            "/v1/chat/completions",
            json=dict(
                model=self.loaded["model_id"],
                messages=messages,
                temperature=0,
                max_tokens=MAX_OUTPUT,
                stream=False,
            ),
        )
        r.raise_for_status()
        choice = r.json()["choices"][0]
        if choice["finish_reason"] != "stop":
            raise ValueError("incomplete")
        return choice["message"]["content"]
