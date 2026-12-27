import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import signal
import tempfile
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from . import local_translation
from .engine import Engine, config_ref, key, provider_ref, usable
from .eta import Forecast, forecast
from .files import cues, inspect, publish, validate
from .llama_server import LlamaServer
from .local_models import LocalError, cpu_limit, snapshot
from .monitor import Monitor
from .progress import SCENE, Reporter, predict
from .schema import TranslateOptions, require
from .store import FINAL, Store


class Failure(Exception):
    pass


worker = str(Path(__file__).with_name("worker.py").resolve())


class Runtime:
    def __init__(self, c, engine=None):
        self.cfg = c
        self.root = c.storage.data_dir
        self.db = Store(self.root / "database")
        rows = self.db.rows("SELECT value FROM controls WHERE name='scheduler'")
        self.mode = rows[0][0] if rows else "normal"
        self.monitor = Monitor(self.db, c)
        self.engine = engine or Engine(c)
        self.local = LlamaServer(self.engine.local, c, self.monitor)
        self.local_probe = False
        self.hooks_revision = 0
        self.active = {}
        self.probe_lock = asyncio.Lock()
        self.stopping = False
        self.last_sweep = 0
        self.update_limits()

    def update_limits(self):
        c = self.cfg.execution
        self.limits = dict(
            cpu=c.max_cpu_tasks,
            cuda=c.max_gpu_tasks,
            translation=c.max_translation_tasks,
        )

    def folder(self, t):
        return self.root / "tasks" / t["id"]

    def upload(self, t):
        ext = (
            ".srt"
            if t["task_type"] == "translate"
            else Path(t["input_name"]).suffix.lower()
        )
        return self.root / "uploads" / t["id"] / ("source" + ext)

    def input_available(self, t):
        p = self.upload(t)
        return not p.parent.is_symlink() and not p.is_symlink() and p.is_file()

    def attempt(self, t):
        return self.folder(t) / "attempts" / str(t["attempt"])

    def originals(self, t):
        return self.folder(t) / "original.srt"

    def set_mode(self, mode):
        with self.db.db.begin() as conn:
            conn.exec_driver_sql(
                "INSERT OR REPLACE INTO controls VALUES('scheduler',?)", (mode,)
            )
        self.mode = mode

    def disk(self):
        usage = shutil.disk_usage(self.root)
        floor = self.cfg.storage.min_free_mb * 1024**2
        return dict(
            free=usage.free,
            total=usage.total,
            reserve=floor,
            blocked=usage.free < floor,
        )

    def admit(self, size=0):
        require(self.mode != "maintenance", "维护中，暂不接受新任务", 503)
        disk = self.disk()
        require(disk["free"] >= disk["reserve"] + size, "数据盘可用空间不足", 507)

    def recover(self):
        # Only reap private UUID upload directories that have no committed task.
        known = {row[0] for row in self.db.rows("SELECT id FROM tasks")}
        for folder in (self.root / "uploads").glob("*"):
            if re.fullmatch("[a-f0-9]{32}", folder.name) and folder.name not in known:
                shutil.rmtree(folder, ignore_errors=True)
        for t in self.db.pending():
            if t["status"] == "queued":
                continue
            for src in (self.attempt(t) / "temp").glob("source.*"):
                src.unlink(missing_ok=True)
            if t["status"] == "canceling":
                self.db.set(t, "canceled", "canceled")
                self.clear_local(t)
            else:
                self.db.set(t, "failed", "interrupted", error="service_interrupted")
                if t.get("recoveries", 0) < self.cfg.execution.recovery_attempts and (
                    self.input_available(t) or self.translation_retry(t)
                ):
                    t["recoveries"] = t.get("recoveries", 0) + 1
                    self.requeue(t)

    def local_busy(self):
        return self.local_probe or any(
            slot == "translation" and t["effective"].get("local_translation")
            for _, slot, t in self.active.values()
        )

    def schedule(self):
        if self.mode == "paused" or self.disk()["blocked"]:
            return
        used = Counter(slot for _, slot, _ in self.active.values())
        pending = self.db.pending()
        # Include claims that have not entered their coroutine yet.
        local_specs = [
            task["effective"]["local_translation"]
            for _, slot, task in self.active.values()
            if slot == "translation" and task["effective"].get("local_translation")
        ]
        batch = local_specs[0] if local_specs else None
        # Resize only after current leases drain. A different profile at
        # the head of the local queue also stops refill until it can run.
        drain = self.local_probe or bool(
            batch and self.local.slots != self.limits["translation"]
        )
        used["translation"] += int(self.local_probe)
        cap = self.limits["cpu"]
        local = next(
            (
                p
                for p in self.cfg.translation.providers.values()
                if p.type == "llama_cpp" and usable(p)
            ),
            None,
        )
        if local and local.local.cpu_asr_limit:
            waiting = (
                self.mode != "pause_translation"
                and used["translation"] < self.limits["translation"]
                and any(
                    not t.get("held")
                    and t["status"] == "queued"
                    and t["stage"] == "waiting_translation"
                    and (spec := t["effective"].get("local_translation"))
                    and spec["profile"] in local.models
                    and self.engine.local.status(spec["profile"]) == "ready"
                    for t in pending
                )
            )
            if local_specs or self.local_probe or waiting:
                cap = min(cap, local.local.cpu_asr_limit)
        for t in pending:
            id = t["id"]
            if id in self.active or t.get("held"):
                continue
            tr = t["stage"] == "waiting_translation"
            if t["status"] != "queued":
                continue
            if self.mode == ("pause_translation" if tr else "pause_asr"):
                continue
            slot = "translation" if tr else t["effective"]["device"]
            if used[slot] >= self.limits[slot]:
                continue
            spec = t["effective"].get("local_translation") if tr else None
            if slot == "cpu" and used[slot] >= cap:
                continue
            if spec:
                if batch and spec != batch:
                    drain = True
                if (
                    drain
                    or used["cpu"] > cap
                    or self.engine.local.status(spec["profile"])
                    in ("checking", "unchecked")
                ):
                    continue
            if not self.db.claim(
                t,
                "running",
                "translating" if tr else "preparing",
            ):
                continue
            if spec:
                if not batch:
                    self.local.slots = self.limits["translation"]
                batch = spec
            used[slot] += 1
            job = asyncio.create_task(self.run(t, tr))
            self.active[id] = (job, slot, t)
            job.add_done_callback(lambda _, i=id: self.active.pop(i, None))

    async def measure_legacy(self):
        # Only legacy tasks lack the key. Process at most one local file at a time.
        for (task_id,) in self.db.rows("""SELECT id FROM tasks WHERE status='succeeded'
            AND json_extract(body,'$.task_type')='transcribe'
            AND json_type(body,'$.effective.media_seconds') IS NULL ORDER BY seq DESC"""):
            try:
                t = self.db.get(task_id)
                if not self.input_available(t):
                    continue
                seconds = await inspect(self.upload(t))
                if seconds:
                    with self.db.db.begin() as c:
                        c.exec_driver_sql(
                            """UPDATE tasks SET body=json_set(body,'$.effective.media_seconds',?)
                            WHERE id=? AND status='succeeded' AND json_type(body,'$.effective.media_seconds') IS NULL""",
                            (seconds, task_id),
                        )
            except Exception as ex:
                logging.warning(
                    "Historical duration unavailable (%s)", type(ex).__name__
                )
            await asyncio.sleep(0.1)

    async def loop(self):
        while True:
            try:
                await self.local.reap()
                self.schedule()
                if time.monotonic() - self.last_sweep >= 60 or not self.last_sweep:
                    self.sweep()
                    self.last_sweep = time.monotonic()
            except Exception:
                logging.exception("scheduler error")
            await asyncio.sleep(0.25)

    async def stop(self):
        self.stopping = True
        jobs = [j for j, _, _ in self.active.values()]
        for j in jobs:
            j.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        await self.local.close()
        self.monitor.flush()
        self.db.close()

    def edit_tags(self, id, body):
        # Scheduler and API share one event loop. Keep the live writer in sync
        # before yielding, including during cancellation and progress updates.
        t = self.db.edit_tags(id, body)
        if id in self.active:
            self.active[id][2]["tags"] = t["tags"]
        return dict(id=id, tags=t["tags"])

    def clear_local(self, t):
        if t["effective"].get("local_translation"):
            shutil.rmtree(self.folder(t) / "local-translation", ignore_errors=True)

    def cancel(self, id):
        t = self.db.get(id)
        if t["status"] in ("canceling", "canceled"):
            return t
        require(
            t["status"] not in FINAL and t["stage"] not in ("validating", "finalizing"),
            "已结束或正在提交产物",
            409,
        )
        if id in self.active and t["stage"] != "waiting_translation":
            job, _, t = self.active[id]
            self.db.set(t, "canceling", "canceling")
            job.cancel()

            def confirm(_):
                if self.db.get(id)["status"] == "canceling":
                    self.db.set(t, "canceled", "canceled")
                    self.clear_local(t)

            job.add_done_callback(confirm)
        else:
            self.db.set(t, "canceled", "canceled")
            self.clear_local(t)
        return t

    def has_original(self, t):
        return (
            t["task_type"] == "transcribe"
            and self.originals(t).is_file()
            and any(a["role"] == "original" for a in t["artifacts"])
        )

    def translation_retry(self, t):
        if t["task_type"] == "translate":
            return self.input_available(t)
        return t["request"]["translation"]["enabled"] and self.has_original(t)

    def retry(self, id):
        t = self.db.get(id)
        require(
            t["status"] == "failed" and id not in self.active,
            "只能重试已失败的任务",
            409,
        )
        self.admit()
        return self.requeue(t)

    def requeue(self, t):
        tr = self.translation_retry(t)
        require(tr or self.input_available(t), "输入已清理", 409)
        t["attempt"] += 1
        t["artifacts"] = [a for a in t["artifacts"] if tr and a["role"] == "original"]
        t["warnings"] = [w for w in t["warnings"] if tr and w in ("suspect", "empty")]
        self.db.set(t, "queued", "waiting_translation" if tr else "queued")
        return t

    def remove(self, t):
        require(
            t["status"] in FINAL and t["id"] not in self.active, "任务尚未结束", 409
        )
        for folder in [self.folder(t), self.root / "uploads" / t["id"]]:
            if folder.exists():
                shutil.rmtree(folder)
        self.db.delete(t["id"])

    def sweep(self):
        with self.db.db.begin() as c:
            c.exec_driver_sql(
                "DELETE FROM event_log WHERE created<?",
                (time.time() - 86400 * self.cfg.execution.sse_retention_days,),
            )
        r = self.cfg.retention
        for row in self.db.rows("SELECT body FROM tasks WHERE ended_at IS NOT NULL"):
            t = json.loads(row[0])
            if t["id"] in self.active:
                continue
            age = (
                datetime.now(timezone.utc) - datetime.fromisoformat(t["ended_at"])
            ).total_seconds() / 86400
            if age >= r.history_days:
                self.remove(t)
                continue
            if age * 24 >= r.failed_temp_hours and t["status"] == "failed":
                self.clear_local(t)
            if age >= r.uploads_days:
                shutil.rmtree(self.root / "uploads" / t["id"], ignore_errors=True)
            if age >= r.artifacts_days:
                shutil.rmtree(self.folder(t) / "artifacts", ignore_errors=True)
                self.originals(t).unlink(missing_ok=True)
                if t["artifacts"]:
                    self.db.set(
                        t, t["status"], t["stage"], artifacts=[], ended_at=t["ended_at"]
                    )
            for p in (self.folder(t) / "attempts").glob("*"):
                if age >= r.logs_days:
                    (p / "engine.log").unlink(missing_ok=True)
                if age * 24 >= r.failed_temp_hours:
                    for name in ("temp", "output", "home"):
                        shutil.rmtree(p / name, ignore_errors=True)

    def estimate(self, t, translating):
        slot = "translation" if translating else t["effective"]["device"]
        phase = "translation" if translating else "transcription"
        peers = [task for _, group, task in self.active.values() if group == slot]
        parallel = max(1, len(peers))
        for task in peers:
            part = task["progress"][phase]
            part["peak_parallel"] = max(part.get("peak_parallel", 0), parallel)
        tr_parallel = (
            parallel
            if translating
            else 1 + sum(group == "translation" for _, group, _ in self.active.values())
        )
        try:
            estimate = forecast(
                t, self.db.performance_history(), translating, parallel, tr_parallel
            )
        except (KeyError, TypeError, ValueError, OverflowError):
            # A malformed historical sample must not interrupt new work.
            logging.warning("Skipping incompatible timing history")
            estimate = Forecast(
                following=None
                if not translating and "translation" in t["progress"]
                else 0
            )
        predict(t, estimate.total())
        return estimate

    async def execute(self, t, args, params=None, estimate=None):
        path = self.attempt(t)
        env = self.engine.env()
        n = str(t["effective"]["threads"])
        env.update(
            HOME=str(path / "home"),
            TMPDIR=str(path / "temp"),
            OMP_NUM_THREADS=n,
            MKL_NUM_THREADS=n,
        )
        for k in ("HOME", "TMPDIR"):
            Path(env[k]).mkdir(exist_ok=True)
        token = secrets.token_hex(16) if params else None
        if token:
            env["HEADLESS_PROGRESS_TOKEN"] = token
        reporter = Reporter(self.db, t, path, token, estimate)
        track = args[1:3] != [worker, "vtt"]
        proc = await asyncio.create_subprocess_exec(
            *args,
            env=env,
            cwd=path,
            start_new_session=True,
            stdin=asyncio.subprocess.PIPE if params else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        self.monitor.attach(proc.pid, t)
        incomplete = False
        try:
            if params:
                proc.stdin.write(json.dumps(params).encode())
                await proc.stdin.drain()
                proc.stdin.close()
            with (path / "engine.log").open("a") as f:
                # Do not persist arbitrary upstream text, subtitle fragments or secrets.
                tail = ""
                while chunk := await proc.stdout.read(4096):
                    data = tail + chunk.decode(errors="replace")
                    if "TRANSLATION INCOMPLETE" in data:
                        incomplete = True
                    parts = re.split("[\r\n]", data)
                    tail = parts.pop()[-8192:]
                    if track:
                        before = t["stage"]
                        for line in parts:
                            await reporter.line(line)
                        # WhisperJAV flushes CR-prefixed counters without a newline.
                        if not params and SCENE.search(tail):
                            await reporter.line(tail)
                        if before != t["stage"]:
                            print(t["stage"], t["progress"], file=f, flush=True)
                if tail and track:
                    await reporter.line(tail)
                t["exit_code"] = await proc.wait()
                print(t["stage"], t["exit_code"], file=f)
            if proc.returncode:
                raise Failure("translation_failed" if params else "engine_failed")
            return incomplete
        finally:
            self.monitor.detach(proc.pid)
            reporter.close()
            if proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    await asyncio.wait_for(
                        proc.wait(), self.cfg.execution.cancel_timeout_seconds
                    )
                except TimeoutError:
                    pass
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await proc.wait()

    async def export(self, t, p, role, partial=False):
        fmt = t["request"]["output"]["format"]
        if fmt != "vtt":
            publish(t, self.folder(t), p, role, partial)
        if fmt != "srt":
            v = p.with_suffix(".vtt")
            await self.execute(t, [self.engine.python, worker, "vtt", str(p), str(v)])
            if not v.is_file() or not cues(v):
                raise Failure("conversion_failed")
            publish(t, self.folder(t), v, role, partial)

    def translation_params(self, tr, p, lang):
        context = "\n".join(
            f"{label}: {tr[field]}"
            for field, label in (
                ("movie_title", "Movie title"),
                ("names", "Names"),
                ("plot", "Plot"),
            )
            if tr.get(field)
        )
        ident = hashlib.sha256(tr["provider"].encode()).hexdigest()
        return dict(
            source_lang=lang,
            provider=p.type,
            model=tr["model"],
            target_lang=tr["target"],
            tone=tr["tone"],
            endpoint=p.endpoint,
            api_key=key(p),
            extra_context=context or None,
            **{
                k: tr.get(k)
                for k in ("scene_threshold", "max_batch_size", "temperature", "top_p")
            },
            max_retries=p.max_retries,
            rate_limit=p.rate_limit,
            rate_file=str(self.root / "database" / f"provider-{ident}.rate"),
        )

    async def test_provider(self, name, p, model):
        if p.type == "llama_cpp":
            require(
                not self.local_busy()
                and sum(slot == "translation" for _, slot, _ in self.active.values())
                < self.limits["translation"],
                "翻译槽忙，请稍后重试",
                409,
            )
            require(p.local.threads <= cpu_limit(), "翻译线程超过可用 CPU 数")
            self.local.slots = self.limits["translation"]
            self.local_probe = True
            try:
                async with self.local.session(p.local):
                    await self.local.ensure(snapshot(model, p.local.threads), p.local)
                    local_translation.clean(await self.local.generate("こんにちは。"))
            except Exception:
                require(False, "本地推理失败，请检查权重、线程和可用内存", 502)
            finally:
                self.local_probe = False
            return
        tr = TranslateOptions(
            provider=name, model=model, target="english", tone="standard"
        )
        params = self.translation_params(tr.model_dump(), p, "japanese")
        with tempfile.TemporaryDirectory(dir=self.root) as directory:
            src = Path(directory) / "test.srt"
            dst = Path(directory) / "result.srt"
            src.write_text(
                "1\n00:00:01,000 --> 00:00:03,000\nこんにちは\n", encoding="utf-8"
            )
            proc = await asyncio.create_subprocess_exec(
                self.engine.python,
                worker,
                "translate",
                str(src),
                str(dst),
                cwd=directory,
                env=self.engine.env() | dict(HOME=directory, TMPDIR=directory),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                start_new_session=True,
            )
            try:
                await asyncio.wait_for(
                    proc.communicate(json.dumps(params).encode()), timeout=60
                )
            except TimeoutError:
                require(False, "测试超时，请检查服务或限流设置", 504)
            finally:
                if proc.returncode is None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    await proc.wait()
            require(
                proc.returncode == 0 and dst.is_file() and cues(dst),
                "测试翻译失败，请检查服务地址、模型和密钥",
                502,
            )

    async def translate(self, t):
        tr = t["request"]["translation"]
        p = self.cfg.translation.providers.get(tr["provider"])
        ref = t["effective"]["provider_ref"]
        if (
            not p
            or not usable(p)
            or tr["model"] not in p.models
            or (ref != provider_ref(p) and ref != config_ref(p))
        ):
            raise Failure("translation_config_changed")
        src = self.attempt(t) / "temp" / "source.srt"
        original = (
            self.upload(t) if t["task_type"] == "translate" else self.originals(t)
        )
        if not original.is_file():
            raise Failure("input_missing")
        shutil.copyfile(original, src)
        out = self.attempt(t) / "output" / "translated.srt"
        total = len(cues(src))
        tr_progress = t["progress"]["translation"]
        tr_progress.update(total_lines=total, percent=0)
        estimate = self.estimate(t, True)
        self.db.save_progress(t)
        if p.type == "llama_cpp":
            spec = t["effective"].get("local_translation")
            if (
                not spec
                or spec["threads"] > cpu_limit()
                or snapshot(tr["model"], spec["threads"]) != spec
            ):
                raise Failure("translation_config_changed")
            await local_translation.translate(self, t, src, out, p, estimate)
            if cues(src) != cues(out):
                raise Failure("invalid_output")
            incomplete = False
        else:
            params = self.translation_params(tr, p, t["effective"]["language"])
            incomplete = await self.execute(
                t,
                [self.engine.python, worker, "translate", str(src), str(out)],
                params,
                estimate,
            )
        count = len(cues(out)) if out.is_file() else 0
        if not count:
            raise Failure("translation_missing")
        incomplete = incomplete or count < total
        if incomplete:
            done = min(count, total, tr_progress["completed_lines"])
            tr_progress.update(
                completed_lines=done,
                percent=min(99.9, round(100 * done / max(total, 1), 1)),
            )
        predict(t, estimate.cleanup())
        self.db.set(t, "running", "finalizing")
        if incomplete:
            t["warnings"].append("translation_incomplete")
        started = time.monotonic()
        await self.export(t, out, "translation", incomplete)
        if p.local:
            tr_progress["export_seconds"] = round(time.monotonic() - started, 3)
        if incomplete:
            raise Failure("translation_incomplete")
        tr_progress.update(percent=100, completed_lines=total)

    async def recognize(self, t):
        e = t["effective"]
        engine = self.engine
        m = self.cfg.models.get(e["model"])
        if (
            not m
            or m.version != e["version"]
            or config_ref(m) != e["model_ref"]
            or not engine.available(e["model"], e["pipeline"])
            or e["device"] not in engine.devices
        ):
            raise Failure("engine_config_changed")
        work = self.attempt(t)
        if not self.input_available(t):
            raise Failure("input_missing")
        src = self.upload(t)
        estimate = self.estimate(t, False)
        self.db.set(t, "running", "starting")
        await self.execute(t, engine.command(t, src, work), estimate=estimate)
        if t["stage"] != "postprocessing":
            predict(t, estimate.cleanup())
        self.db.set(t, "running", "validating")
        p = validate(work / "output", t)
        if p:
            await self.export(t, p, "original")
            shutil.copyfile(p, self.originals(t))
        part = t["progress"]["transcription"]
        part.update(
            percent=100,
            subtitle_lines=len(cues(p)) if p else 0,
            current_scene=part["total_scenes"],
            processed_seconds=part["total_seconds"],
        )
        if t["request"]["translation"]["enabled"]:
            if not p:
                raise Failure("nothing_to_translate")
            self.db.set(t, "queued", "waiting_translation")
            return False
        return True

    async def run(self, t, tr):
        path = self.attempt(t)
        try:
            for k in ("output", "temp"):
                (path / k).mkdir(parents=True, exist_ok=True)
            x = self.cfg.execution
            async with asyncio.timeout(
                x.translation_timeout_seconds if tr else x.task_timeout_seconds
            ):
                if tr:
                    await self.translate(t)
                elif not await self.recognize(t):
                    return
                self.db.set(t, "succeeded", "completed")
                self.clear_local(t)
        except asyncio.CancelledError:
            if t["status"] == "canceling":
                self.db.set(t, "canceled", "canceled")
                self.clear_local(t)
            elif not self.stopping:
                self.db.set(t, "failed", "interrupted", error="service_interrupted")
            # During shutdown leave running attempts for startup recovery.
        except Exception as ex:
            reason = (
                "timeout"
                if isinstance(ex, TimeoutError)
                else "invalid_output"
                if isinstance(ex, (KeyError, ValueError))
                else "worker_error"
            )
            if isinstance(ex, (Failure, LocalError)) or str(ex) in [
                "engine_failed",
                "engine_skipped",
                "missing_output",
                "bad_manifest",
            ]:
                reason = str(ex)
            logging.warning(
                "Task %s %s: %s (%s)", t["id"], t["stage"], reason, type(ex).__name__
            )
            self.db.set(t, "failed", t["stage"], error=reason)
        finally:
            self.monitor.release(t["id"], t["attempt"])
            for src in (path / "temp").glob("source.*"):
                src.unlink(missing_ok=True)
            if t["status"] != "failed":
                for k in ("output", "temp", "home"):
                    shutil.rmtree(path / k, ignore_errors=True)
