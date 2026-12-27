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
        self.slots = config.execution.max_translation_tasks
        self.loaded_slots = 0
        self.users = {}
        self.tainted = False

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
            and not self.users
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
    async def session(self, options, task=None):
        # The scheduler reserves capacity before claim. Never hold the
        # lifecycle lock across inference: requests use separate HTTP streams.
        owner = asyncio.current_task()
        self.users[owner] = task["effective"]["local_translation"] if task else None
        self.deadline = None
        try:
            yield
        except BaseException:
            self.tainted = True
            raise
        finally:
            self.users.pop(owner)
            if self.proc and task:
                self.monitor.detach(self.proc.pid, task)
            if not self.users:
                async with self.lock:
                    if not self.users and self.proc:
                        if self.tainted or not options.idle_seconds:
                            await self.close()
                        else:
                            self.deadline = (
                                asyncio.get_running_loop().time() + options.idle_seconds
                            )

    async def retry(self):
        # A closed HTTP stream cancels its request. Do not kill a peer's
        # process. Recycle a suspect server when its last lease exits.
        async with self.lock:
            if len(self.users) <= 1:
                await self.close()
            else:
                self.tainted = True

    async def ensure(self, spec, options, task=None):
        self.registry.check(spec["profile"])
        async with self.lock:
            if self.ready(spec):
                if task:
                    self.monitor.share(self.proc.pid, task)
                return
            if any(peer and peer != spec for peer in self.users.values()):
                raise LocalError("translation_config_changed")
            await self.close()
            self.tainted = False
            try:
                await self.start(spec, options, task)
            except BaseException:
                await self.close()
                raise

    def ready(self, spec):
        return (
            self.proc is not None
            and self.proc.returncode is None
            and self.loaded == spec
            and self.loaded_slots == self.slots
        )

    async def start(self, spec, options, task):
        profile = spec["profile"]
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
                    str(self.slots),
                    "-m",
                    str(self.registry.path(profile)),
                    "--alias",
                    spec["model_id"],
                    "-c",
                    str(CONTEXT * self.slots),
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
                    self.loaded_slots = self.slots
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
        client, model = self.client, self.loaded["model_id"]
        messages = [dict(role="user", content=PROMPT + text)]
        # Byte length conservatively bounds short inputs. Tokenize long ones
        # with the running GGUF's template, reserving space for the completion.
        if len(text.encode()) > CONTEXT - MAX_OUTPUT - 256:
            r = await client.post("/apply-template", json={"messages": messages})
            r.raise_for_status()
            r = await client.post(
                "/tokenize", json=dict(content=r.json()["prompt"], parse_special=True)
            )
            r.raise_for_status()
            if len(r.json()["tokens"]) + MAX_OUTPUT > CONTEXT:
                raise LocalError("local_input_too_long")
        r = await client.post(
            "/v1/chat/completions",
            json=dict(
                model=model,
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
