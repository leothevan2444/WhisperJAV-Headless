import asyncio
import hashlib
import json
import shutil
import uuid
from collections import Counter
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from pathlib import Path, PureWindowsPath

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.openapi.utils import get_openapi
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from starlette.datastructures import UploadFile

from . import admin, auth, stream, webhooks
from .files import AUDIO, VIDEO, inspect, normalize_subtitle
from .metrics import summarize
from .progress import snapshot
from .runtime import Runtime
from .schema import (
    AppendTranslation,
    QueueChange,
    Submit,
    SubtitleUpload,
    TaskTags,
    TaskType,
    require,
    settings,
)
from .store import FINAL

API = "/api/v1"


class Guard:
    def __init__(self, app, cfg):
        self.app = app
        self.cfg = cfg

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        req = Request(scope)
        if scope["path"].startswith("/api/"):
            path = scope["path"]
            access = scope["app"].state.access
            origin = req.headers.get("origin")
            if req.method not in ("GET", "HEAD", "OPTIONS") and (
                (origin and origin != f"{req.url.scheme}://{req.headers.get('host')}")
                or req.headers.get("sec-fetch-site") in ("cross-site", "same-site")
            ):
                return await JSONResponse({"detail": "不允许跨站写入"}, 403)(
                    scope, receive, send
                )
            if path not in (
                auth.PREFIX + "/status",
                auth.PREFIX + "/login",
                auth.PREFIX + "/logout",
            ) and not access.authorized(req):
                return await JSONResponse(
                    {"detail": "请登录或提供有效的 API Key"}, 401
                )(scope, receive, send)
            if (
                access.record
                and path.startswith(API + "/admin/")
                and "authorization" in req.headers
            ):
                return await JSONResponse({"detail": "需要 Web 管理员会话"}, 403)(
                    scope, receive, send
                )
            if path.startswith((auth.PREFIX + "/", API + "/admin/")):
                original_send = send

                async def send(message):
                    if message["type"] == "http.response.start":
                        message["headers"].append((b"cache-control", b"no-store"))
                    await original_send(message)

        size = 0
        limit = 1024 * 1024
        if req.headers.get("content-type", "").startswith("multipart/form-data"):
            limit += self.cfg.storage.max_upload_mb * 1024 * 1024
        if int(req.headers.get("content-length", "0")) > limit:
            return await JSONResponse({"detail": "请求过大"}, 413)(scope, receive, send)

        async def limited():
            nonlocal size
            message = await receive()
            if scope["path"] in (
                API + "/transcribe",
                API + "/translate",
            ) and message.get("body"):
                req.app.state.runtime.admit(len(message["body"]))
            size += len(message.get("body", b""))
            require(size <= limit, "请求过大", 413)
            return message

        await self.app(scope, limited, send)


def create_app(cfg=None, engine=None):
    c = cfg or settings()

    @asynccontextmanager
    async def lifetime(app):
        nonlocal rt
        rt = Runtime(c, engine)
        app.state.settings = admin.ServiceSettings(rt)
        hub = app.state.hub = stream.Hub()
        rt.db.publish = hub.publish
        rt.recover()
        app.state.runtime = rt
        app.state.access = auth.Access(rt.db, rt.root / "database" / "access.secret")
        scan = asyncio.create_task(rt.engine.local.watch())
        loop = asyncio.create_task(rt.loop())
        measurements = asyncio.create_task(rt.measure_legacy())
        sampling = asyncio.create_task(rt.monitor.loop())
        watch = asyncio.create_task(hub.monitor(status))
        notify = asyncio.create_task(webhooks.loop(rt.db))
        try:
            yield
        finally:
            hub.close()
            watch.cancel()
            with suppress(asyncio.CancelledError):
                await watch
            sampling.cancel()
            with suppress(asyncio.CancelledError):
                await sampling
            measurements.cancel()
            with suppress(asyncio.CancelledError):
                await measurements
            notify.cancel()
            with suppress(asyncio.CancelledError):
                await notify
            loop.cancel()
            with suppress(asyncio.CancelledError):
                await loop
            scan.cancel()
            await asyncio.gather(scan, return_exceptions=True)
            await rt.stop()

    rt = None
    app = FastAPI(
        title="WhisperJAV Headless",
        version="0.14.0",
        lifespan=lifetime,
        docs_url=None,
        redoc_url=None,
    )
    app.add_middleware(Guard, cfg=c)
    app.include_router(auth.router)
    app.include_router(admin.router)
    app.include_router(webhooks.router)
    app.include_router(stream.router)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        return JSONResponse(
            {"detail": [{"loc": e["loc"], "msg": e["msg"]} for e in exc.errors()]}, 422
        )

    @app.get("/docs", include_in_schema=False)
    async def docs():
        return get_swagger_ui_html(
            openapi_url="/openapi.json",
            title=app.title,
            swagger_js_url="/swagger5/swagger-ui-bundle.js",
            swagger_css_url="/swagger5/swagger-ui.css",
            swagger_favicon_url="data:,",
            swagger_ui_parameters={"validatorUrl": None},
        )

    @app.get("/docs/tasks", include_in_schema=False, response_class=PlainTextResponse)
    async def task_guide():
        return (Path(__file__).resolve().parents[1] / "docs" / "tasks.md").read_text(
            encoding="utf-8"
        )

    @app.get("/healthz")
    async def health():
        return {"alive": True}

    @app.get("/readyz")
    async def ready():
        ok = any(
            p["available"] for p in rt.engine.capabilities()["pipelines"].values()
        ) and c.execution.device in ["auto", *rt.engine.devices]
        return JSONResponse({"ready": ok}, 200 if ok else 503)

    @app.get(API + "/statistics", summary="按结束日期统计保留任务的最后一次尝试")
    async def statistics(
        days: int = Query(7, ge=0, le=365), offset: int = Query(0, ge=-720, le=840)
    ):
        return await asyncio.to_thread(summarize, rt.db, days, offset)

    @app.get(
        API + "/resources",
        summary="容器资源时间序列，最近一小时使用原始采样，更长时间使用分钟均值",
    )
    async def resources(
        minutes: int = Query(60, ge=1, le=1440),
        until: float | None = Query(None, ge=0, allow_inf_nan=False),
        after: float = Query(0, ge=0, allow_inf_nan=False),
    ):
        return JSONResponse(rt.monitor.history(minutes, until, after))

    @app.get(API + "/status")
    async def status():
        counts = rt.db.counts()
        return dict(
            headless_version=app.version,
            resources=rt.monitor.latest,
            scheduler=rt.mode,
            disk=rt.disk(),
            drained=not rt.active
            and not any(counts.get(k) for k in ("running", "queued", "canceling")),
            local_revision=rt.engine.local.revision_id(),
            hooks_revision=rt.hooks_revision,
            tag_revision=str(rt.db.tag_revision),
            settings_revision=app.state.settings.revision,
            counts=counts,
            by_type=rt.db.by_type(),
            waiting=rt.db.waiting(),
            active=Counter(slot for _, slot, _ in rt.active.values()),
            limits=rt.limits,
            devices=rt.engine.devices,
            ready=(await ready()).status_code == 200,
        )

    @app.get(API + "/capabilities")
    async def caps(request: Request):
        result = rt.engine.capabilities()
        if app.state.access.record and "authorization" in request.headers:
            allowed = {
                m
                for p in result["providers"].values()
                if p["type"] == "llama_cpp"
                for m in p["models"]
            }
            result["local_translation"] = {
                k: v for k, v in result["local_translation"].items() if k in allowed
            }
        return result | dict(
            max_upload_mb=c.storage.max_upload_mb,
            webhooks=webhooks.targets(rt.db),
            audio_extensions=sorted(AUDIO),
            video_extensions=sorted(VIDEO),
        )

    @app.post(API + "/transcribe", status_code=202)
    async def transcribe(request: Request):
        return await submit(request, "transcribe")

    @app.post(API + "/translate", status_code=202)
    async def translate(request: Request):
        return await submit(request, "translate")

    def idempotency(request):
        key = request.headers.get("idempotency-key")
        require(key is None or 0 < len(key) <= 200, "幂等键无效")
        return key

    @app.post(
        API + "/tasks/{id}/translate",
        status_code=202,
        summary="复制已有原文字幕并创建独立翻译任务",
    )
    async def append_translation(
        id: str, request: Request, body: AppendTranslation | None = None
    ):
        q = body or AppendTranslation()
        key = idempotency(request)
        fingerprint = hashlib.sha256(
            json.dumps(["append", id, q.fingerprint_data()], sort_keys=True).encode()
        ).hexdigest()
        if prior := rt.db.existing(key, fingerprint):
            return prior
        source = rt.db.get(id)
        require(
            source["status"] in FINAL and rt.has_original(source),
            "需要已结束且保留原文字幕的转写任务",
            409,
        )
        lang = (
            "english"
            if source["effective"]["direct_to_english"]
            else source["effective"]["language"]
        )
        if "tags" not in q.model_fields_set:
            q.tags = source["tags"].copy()
        rt.admit(rt.originals(source).stat().st_size)
        effective = rt.engine.prepare_translation(q, lang)
        task_id = uuid.uuid4().hex
        folder = rt.root / "uploads" / task_id
        try:
            folder.mkdir(parents=True)
            shutil.copyfile(rt.originals(source), folder / "source.srt")
            name = Path(source["input_name"]).stem + ".srt"
            return rt.db.create(
                task_id,
                q,
                effective,
                name,
                key,
                fingerprint,
                task_type="translate",
                source_task_id=id,
            )
        except BaseException as error:
            shutil.rmtree(folder, ignore_errors=True)
            if isinstance(error, OSError):
                raise HTTPException(503, "字幕复制失败") from error
            raise

    async def submit(request: Request, kind: TaskType):
        rt.admit(int(request.headers.get("content-length", 0)))
        subtitle = kind == "translate"
        key = idempotency(request)
        task_id = uuid.uuid4().hex
        folder = rt.root / "uploads" / task_id
        keep = False
        try:
            require(
                request.headers.get("content-type", "")
                .partition(";")[0]
                .strip()
                .lower()
                == "multipart/form-data",
                "请使用 multipart/form-data 上传文件",
                415,
            )
            digest = hashlib.sha256(kind.encode())
            async with request.form(max_files=1, max_fields=1) as form:
                require(
                    set(form) <= {"file", "request"}
                    and len(form) == len(form.multi_items()),
                    "仅支持 file 和可选的 request 字段",
                )
                file = form.get("file")
                require(
                    isinstance(file, UploadFile) and file.filename,
                    "请上传一个文件",
                )
                name = PureWindowsPath(file.filename).name
                ext = Path(name).suffix.lower()
                if subtitle:
                    require(ext in {".srt", ".vtt"}, "请上传 SRT 或 VTT 字幕")
                    q = SubtitleUpload.model_validate_json(form.get("request", "{}"))
                else:
                    require(ext in AUDIO | VIDEO, "不支持的音频或视频格式")
                    q = Submit.model_validate_json(form.get("request", "{}"))
                limit = c.storage.max_upload_mb * 1024**2
                require(
                    file.size is not None and file.size <= limit, "上传超过限制", 413
                )
                rt.admit(file.size)
                folder.mkdir(parents=True)
                path = folder / (("uploaded" if subtitle else "source") + ext)
                with path.open("xb") as f:
                    while chunk := await file.read(1024 * 1024):
                        rt.admit(len(chunk))
                        digest.update(chunk)
                        await asyncio.to_thread(f.write, chunk)
                digest.update(ext.encode())
            digest.update(json.dumps(q.fingerprint_data(), sort_keys=True).encode())
            fingerprint = digest.hexdigest()
            if prior := rt.db.existing(key, fingerprint):
                return prior
            if subtitle:
                await asyncio.to_thread(normalize_subtitle, path, folder / "source.srt")
                path.unlink()
                e = rt.engine.prepare_translation(
                    q, q.language or c.translation.default_source
                )
            else:
                media_seconds = await inspect(path)
                e = rt.engine.prepare(q)
                e["media_seconds"] = media_seconds
            if prior := rt.db.existing(key, fingerprint):
                return prior
            rt.admit()
            t = rt.db.create(
                task_id,
                q,
                e,
                name,
                key,
                fingerprint,
                task_type=kind,
            )
            keep = True
            return t
        except ValidationError as ex:
            raise HTTPException(
                422, [{"loc": x["loc"], "msg": x["msg"]} for x in ex.errors()]
            )
        except UnicodeDecodeError:
            raise HTTPException(422, "字幕必须使用 UTF-8 编码")
        except (ValueError, TypeError):
            raise HTTPException(422, "请求格式错误")
        except TimeoutError:
            raise HTTPException(422, "媒体探测超时")
        except OSError:
            raise HTTPException(503, "存储或媒体探测失败")
        finally:
            if not keep:
                shutil.rmtree(folder, ignore_errors=True)

    @app.get(
        API + "/tasks", description="进度字段与阶段估时见 [调用指南](/docs/tasks)。"
    )
    async def listing(
        status: str | None = None,
        task_type: TaskType | None = None,
        tag: str | None = Query(
            None, max_length=64, description="精确匹配一个标签，空字符串表示无标签"
        ),
        limit: int = Query(50, ge=1, le=200),
        offset: int = Query(0, ge=0),
        task_id: str | None = None,
        client_id: str | None = None,
        search: str = Query("", max_length=256),
        sort: str = Query(
            "created_at",
            description="created_at, task_type, name, priority, status, stage, pipeline, model, device, language",
        ),
        descending: bool = True,
    ):
        total, tasks = rt.db.tasks(
            status,
            limit,
            offset,
            search,
            sort,
            descending,
            task_type,
            tag,
            task_id,
            client_id,
        )
        return dict(total=total, items=[snapshot(t) for t in tasks])

    @app.get(
        API + "/tasks/{id}",
        description="progress 分别报告转写和翻译进度，详见 [调用指南](/docs/tasks)。",
    )
    async def detail(id: str):
        t = rt.db.get(id)
        events = rt.db.related(id, "events")
        durations = {}
        for a, b in zip(events, events[1:]):
            if a["attempt"] != t["attempt"] or b["attempt"] != a["attempt"]:
                continue
            seconds = (
                datetime.fromisoformat(b["at"]) - datetime.fromisoformat(a["at"])
            ).total_seconds()
            durations[a["stage"]] = round(durations.get(a["stage"], 0) + seconds, 3)
        return snapshot(t) | dict(
            stage_seconds=durations,
            resources=rt.monitor.details(id),
            attempts=rt.db.related(id, "attempts"),
            input_available=rt.input_available(t),
            translation_retry=t["status"] == "failed" and rt.translation_retry(t),
            can_translate=t["status"] in FINAL and rt.has_original(t),
        )

    @app.patch(API + "/tasks/{id}/queue")
    async def adjust(id: str, body: QueueChange):
        require(
            rt.mode != "maintenance" or body.action != "pause",
            "维护中不能暂停任务",
            409,
        )
        return rt.db.adjust(id, body)

    @app.post(
        API + "/tasks/{id}/resubmit",
        status_code=202,
        summary="复用保留的输入，创建独立任务",
    )
    async def resubmit(id: str, request: Request, body: dict | None = None):
        key = idempotency(request)
        digest = hashlib.sha256(
            json.dumps(["resubmit", id, body], sort_keys=True).encode()
        ).hexdigest()
        if prior := rt.db.existing(key, digest):
            return prior
        old = rt.db.get(id)
        require(
            old["status"] in FINAL and rt.input_available(old),
            "需要已结束且保留输入的任务",
            409,
        )
        rt.admit()
        subtitle = old["task_type"] == "translate"
        model = SubtitleUpload if subtitle else Submit
        options = old["request"].copy() if body is None else body.copy()
        options.setdefault("tags", old["tags"])
        try:
            q = model.model_validate(options)
        except ValidationError as ex:
            raise RequestValidationError(ex.errors()) from ex
        if subtitle:
            effective = rt.engine.prepare_translation(
                q, q.language or old["effective"]["language"]
            )
        else:
            effective = rt.engine.prepare(q)
            effective["media_seconds"] = old["effective"].get("media_seconds")
        new_id = uuid.uuid4().hex
        folder = rt.root / "uploads" / new_id
        src = rt.upload(old)
        try:
            folder.mkdir(parents=True)
            # Immutable uploads share blocks but each task has its own lifetime.
            (folder / src.name).hardlink_to(src)
            return rt.db.create(
                new_id,
                q,
                effective,
                old["input_name"],
                key,
                digest,
                task_type=old["task_type"],
                source_task_id=id,
            )
        except BaseException as exc:
            shutil.rmtree(folder, ignore_errors=True)
            if isinstance(exc, OSError):
                raise HTTPException(
                    503, "复用输入失败，请检查数据盘硬链接支持"
                ) from exc
            raise

    @app.get(API + "/tags", summary="列出正在使用的标签和任务数")
    async def tags():
        return rt.db.tag_counts()

    @app.put(API + "/tasks/{id}/tags", summary="替换任务标签，传空数组清除")
    async def edit_tags(id: str, body: TaskTags):
        return rt.edit_tags(id, body)

    @app.post(API + "/tasks/{id}/cancel")
    async def cancel(id: str):
        return rt.cancel(id)

    @app.post(API + "/tasks/{id}/retry", status_code=202)
    async def retry(id: str):
        return rt.retry(id)

    @app.delete(API + "/tasks/{id}")
    async def delete(id: str):
        rt.remove(rt.db.get(id))
        return {"deleted": id}

    @app.get(API + "/tasks/{id}/events")
    async def events(id: str):
        rt.db.get(id)
        return rt.db.related(id, "events")

    @app.get(API + "/tasks/{id}/artifacts")
    async def artifacts(id: str):
        return rt.db.get(id)["artifacts"]

    @app.get(API + "/tasks/{id}/artifacts/{artifact_id}")
    async def download(id: str, artifact_id: str):
        t = rt.db.get(id)
        a = next((a for a in t["artifacts"] if a["id"] == artifact_id), None)
        require(a, "产物不存在", 404)
        p = rt.folder(t) / "artifacts" / a["id"]
        require(p.is_file() and not p.is_symlink(), "产物已清理", 410)
        return FileResponse(
            p, filename=id + "-" + a["name"], headers={"Cache-Control": "no-store"}
        )

    def schema():
        doc = get_openapi(title=app.title, version=app.version, routes=app.routes)
        comp = doc.setdefault("components", {})
        comp["securitySchemes"] = {"token": {"type": "http", "scheme": "bearer"}}
        s = Submit.model_json_schema(ref_template="#/components/schemas/{model}")
        comp.setdefault("schemas", {}).update(s.pop("$defs", {}))
        comp["securitySchemes"]["session"] = {
            "type": "apiKey",
            "in": "cookie",
            "name": auth.COOKIE,
        }
        secured = bool(getattr(app.state, "access", None) and app.state.access.record)
        private = {
            auth.PREFIX + "/" + action
            for action in ("password", "rotate", "disable", "reveal")
        }
        for path, ops in doc["paths"].items():
            if path.startswith(API + "/admin/") or path in private:
                schemes = [{"session": []}]
            elif path.startswith(API) and not path.startswith(auth.PREFIX):
                schemes = [{"token": []}, {"session": []}]
            else:
                continue
            for op in ops.values():
                op["security"] = schemes if secured else [{}, *schemes]
        comp["schemas"]["Submit"] = s
        sub = SubtitleUpload.model_json_schema(
            ref_template="#/components/schemas/{model}"
        )
        comp["schemas"].update(sub.pop("$defs", {}))
        comp["schemas"]["SubtitleUpload"] = sub
        for route in ("/transcribe", "/translate", "/tasks/{id}/translate"):
            post = doc["paths"][API + route]["post"]
            post.setdefault("parameters", []).append(
                {
                    "name": "Idempotency-Key",
                    "in": "header",
                    "schema": {"type": "string"},
                }
            )
            post["responses"].update(
                {
                    "422": {"description": "文件或任务参数无效"},
                    "409": {"description": "幂等键冲突或原字幕不可用"},
                }
            )
            if route.startswith("/tasks/"):
                continue
            tr = route == "/translate"
            label = "UTF-8 SRT 或 VTT 字幕" if tr else "音频或带音轨的视频"
            model = "SubtitleUpload" if tr else "Submit"
            post["summary"] = "上传字幕并翻译" if tr else "转写音视频"
            post["description"] = (
                f"[查看完整调用指南和 curl 示例](/docs/tasks)\n\n使用 multipart/form-data 上传{label}。request 为可选 JSON 字符串，见 {model}。返回 202 后通过任务 ID 查询状态。"
            )
            post["responses"].update(
                {
                    "415": {"description": "必须上传 multipart/form-data"},
                    "413": {"description": "上传超过限制"},
                }
            )
            example = (
                {"language": "japanese", "translation": {"target": "english"}}
                if tr
                else {
                    "engine": {"direct_to_english": False},
                    "output": {"format": "both"},
                }
            )
            post["requestBody"] = {
                "required": True,
                "content": {
                    "multipart/form-data": {
                        "schema": {
                            "type": "object",
                            "required": ["file"],
                            "additionalProperties": False,
                            "properties": {
                                "file": {
                                    "type": "string",
                                    "format": "binary",
                                    "description": label,
                                },
                                "request": {
                                    "type": "string",
                                    "description": model + " 选项 JSON 字符串",
                                    "example": json.dumps(example),
                                },
                            },
                        }
                    }
                },
            }
        doc["info"]["description"] = (
            "[提交任务调用指南](/docs/tasks)\n\n默认无需鉴权。启用后，程序调用使用 Bearer API Key，浏览器可使用已登录会话。启用鉴权后，/admin 下的配置接口仅限 Web 登录会话，使用 API Key 会返回 403。"
        )
        return doc

    app.openapi = schema
    if Path("web/dist").is_dir():
        app.mount("/", StaticFiles(directory="web/dist", html=True))
    return app


if __name__ == "__main__":
    import uvicorn

    config = settings()
    stream.Server(
        uvicorn.Config(
            create_app(config),
            host=config.server.host,
            port=config.server.port,
            log_level=config.logging["level"].lower(),
            access_log=False,
            timeout_graceful_shutdown=10,
        )
    ).run()
