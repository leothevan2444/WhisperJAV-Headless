import asyncio
import hashlib
import json
import shutil
import uuid
from collections import Counter
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.openapi.utils import get_openapi
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from . import auth
from .files import AUDIO, VIDEO, inspect
from .runtime import Runtime
from .schema import Submit, require, settings

API = "/api/v1"


def public(t):
    return {k: v for k, v in t.items() if k != "source"} | {
        "input_name": t["source"]["name"]
    }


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
            if path.startswith(auth.PREFIX + "/"):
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
        rt.recover()
        app.state.runtime = rt
        app.state.access = auth.Access(rt.db, rt.root / "database" / "access.secret")
        loop = asyncio.create_task(rt.loop())
        try:
            yield
        finally:
            loop.cancel()
            with suppress(asyncio.CancelledError):
                await loop
            await rt.stop()

    rt = None
    app = FastAPI(
        title="WhisperJAV Headless",
        version="0.2.0",
        lifespan=lifetime,
        docs_url=None,
        redoc_url=None,
    )
    app.add_middleware(Guard, cfg=c)
    app.include_router(auth.router)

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

    @app.get(API + "/status")
    async def status():
        return dict(
            counts=rt.db.counts(),
            active=Counter(slot for _, slot, _ in rt.active.values()),
            limits=rt.limits,
            devices=rt.engine.devices,
            ready=(await ready()).status_code == 200,
        )

    @app.get(API + "/capabilities")
    async def caps():
        return rt.engine.capabilities() | dict(
            audio_extensions=sorted(AUDIO), video_extensions=sorted(VIDEO)
        )

    @app.get(API + "/settings")
    async def config():
        return c.model_dump(
            include={"defaults", "execution", "retention", "logging"}
        ) | {
            "storage": c.storage.model_dump(
                include={"allowed_input_roots", "max_upload_mb"}
            )
        }

    @app.post(API + "/tasks", status_code=202)
    async def submit(request: Request):
        task_id = uuid.uuid4().hex
        folder = rt.root / "uploads" / task_id
        keep = False
        try:
            digest = hashlib.sha256()
            if request.headers.get("content-type", "").startswith(
                "multipart/form-data"
            ):
                async with request.form(max_files=1, max_fields=1) as form:
                    body = json.loads(form.get("request", "{}"))
                    require(isinstance(body, dict), "request 应为 JSON 对象")
                    body.setdefault("input", {"type": "upload"})
                    q = Submit.model_validate(body)
                    file = form.get("file")
                    require(
                        q.input.type == "upload"
                        and not q.input.path
                        and hasattr(file, "filename"),
                        "请提交音频",
                    )
                    name = Path(file.filename or "").name
                    ext = Path(name).suffix.lower()
                    require(ext in AUDIO, "不支持的音频格式")
                    folder.mkdir(parents=True)
                    path = folder / ("source" + ext)
                    with path.open("xb") as f:
                        while chunk := await file.read(1024 * 1024):
                            require(
                                f.tell() + len(chunk)
                                <= c.storage.max_upload_mb * 1024**2,
                                "上传超过限制",
                                413,
                            )
                            digest.update(chunk)
                            await asyncio.to_thread(f.write, chunk)
                    digest.update(ext.encode())
                    roots = [rt.root / "uploads"]
            else:
                q = Submit.model_validate(await request.json())
                require(q.input.type == "path" and q.input.path, "请提供服务端路径")
                path = Path(q.input.path)
                name = path.name
                require(path.suffix.lower() in AUDIO | VIDEO, "不支持的媒体格式")
                roots = c.storage.allowed_input_roots
            digest.update(json.dumps(q.model_dump(), sort_keys=True).encode())
            key = request.headers.get("idempotency-key")
            require(key is None or 0 < len(key) <= 200, "幂等键无效")
            if prior := rt.db.existing(key, digest.hexdigest()):
                return public(prior)
            e = rt.engine.prepare(q)
            identity = await inspect(path, roots)
            if prior := rt.db.existing(key, digest.hexdigest()):
                return public(prior)
            t = rt.db.create(
                task_id,
                q,
                e,
                dict(path=str(path), name=name, identity=identity),
                key,
                digest.hexdigest(),
            )
            keep = True
            return public(t)
        except ValidationError as ex:
            raise HTTPException(
                422, [{"loc": x["loc"], "msg": x["msg"]} for x in ex.errors()]
            )
        except (ValueError, TypeError):
            raise HTTPException(422, "请求格式错误")
        except TimeoutError:
            raise HTTPException(422, "媒体探测超时")
        except OSError:
            raise HTTPException(503, "存储或媒体探测失败")
        finally:
            if not keep:
                shutil.rmtree(folder, ignore_errors=True)

    @app.get(API + "/tasks")
    async def listing(
        status: str | None = None,
        limit: int = Query(50, ge=1, le=200),
        offset: int = Query(0, ge=0),
        search: str = Query("", max_length=256),
        sort: str = Query(
            "created_at",
            description="created_at, name, priority, status, stage, pipeline, model, device, language",
        ),
        descending: bool = True,
    ):
        total, tasks = rt.db.tasks(status, limit, offset, search, sort, descending)
        return dict(total=total, items=[public(t) for t in tasks])

    @app.get(API + "/tasks/{id}")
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
        return public(t) | dict(
            stage_seconds=durations,
            attempts=rt.db.related(id, "attempts"),
            input_available=Path(t["source"]["path"]).is_file(),
            translation_retry=t["status"] == "failed"
            and bool(
                t["request"]["translation"]["enabled"]
                and rt.originals(t).is_file()
                and any(a["role"] == "original" for a in t["artifacts"])
            ),
        )

    @app.post(API + "/tasks/{id}/cancel")
    async def cancel(id: str):
        return public(rt.cancel(id))

    @app.post(API + "/tasks/{id}/retry", status_code=202)
    async def retry(id: str):
        return public(rt.retry(id))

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
        for path, ops in doc["paths"].items():
            if path.startswith(API) and not path.startswith(auth.PREFIX):
                for op in ops.values():
                    op["security"] = (
                        [{"token": []}]
                        if getattr(app.state, "access", None)
                        and app.state.access.record
                        else [{}, {"token": []}]
                    )
        post = doc["paths"][API + "/tasks"]["post"]
        post["summary"] = "提交单个音频或视频任务"
        post["description"] = (
            "[查看完整调用指南和 curl 示例](/docs/tasks)\n\n"
            "JSON 使用容器可读的绝对路径。multipart/form-data 仅上传音频，request 为可选的 JSON 字符串。返回 202 后通过任务 ID 查询状态。可用引擎、模型和翻译服务见 GET /api/v1/capabilities。"
        )
        post["parameters"] = [
            {"name": "Idempotency-Key", "in": "header", "schema": {"type": "string"}}
        ]
        post["requestBody"] = {
            "required": True,
            "content": {
                "application/json": {
                    "schema": s,
                    "examples": {
                        "默认原文字幕": {
                            "value": {
                                "input": {"type": "path", "path": "/media/example.mp4"}
                            }
                        },
                        "双格式日语字幕": {
                            "value": {
                                "input": {"type": "path", "path": "/media/example.mp4"},
                                "engine": {
                                    "pipeline": "balanced",
                                    "language": "japanese",
                                    "device": "cpu",
                                    "compute_type": "int8",
                                    "vad_threshold": 0.15,
                                },
                                "output": {"format": "both", "signature": False},
                            }
                        },
                    },
                },
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "required": ["file"],
                        "properties": {
                            "file": {"type": "string", "format": "binary"},
                            "request": {
                                "type": "string",
                                "description": "JSON task options",
                            },
                        },
                    }
                },
            },
        }
        doc["info"]["description"] = (
            "[提交任务调用指南](/docs/tasks)\n\n默认无需鉴权。启用后，程序调用使用 Bearer API Key，浏览器可使用已登录会话。访问控制变更需要 Web 密码。"
        )
        return doc

    app.openapi = schema
    if Path("web/dist").is_dir():
        app.mount("/", StaticFiles(directory="web/dist", html=True))
    return app


if __name__ == "__main__":
    import uvicorn

    config = settings()
    uvicorn.run(
        create_app(config),
        host=config.server.host,
        port=config.server.port,
        log_level=config.logging["level"].lower(),
        access_log=False,
    )
