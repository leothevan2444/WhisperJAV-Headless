"""Editable runtime settings. The process owns the database directory exclusively."""

import asyncio
import json
import logging
import os
import tempfile
from copy import copy
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request
from pydantic import Field, PositiveInt, SecretStr

from .auth import require_admin
from .catalog import PRESETS, list_models
from .engine import LANG, MODES, SENS, fields, key, usable, validate_option
from .local_models import MODELS, cpu_limit
from .schema import (
    Defaults,
    Execution,
    Provider,
    ProviderLimits,
    ProviderType,
    Retention,
    Strict,
    Submit,
    TranslationConfig,
    TranslationDefaults,
    require,
)

router = APIRouter(
    prefix="/api/v1/admin", tags=["服务管理"], dependencies=[Depends(require_admin)]
)


class Upload(Strict):
    min_free_mb: int = Field(1024, ge=0)
    max_upload_mb: PositiveInt


class LogLevel(Strict):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


class ProviderForm(ProviderLimits):
    type: ProviderType
    enabled: bool
    models: list[str] = []
    default_model: str | None = None
    endpoint: str | None = None
    has_key: bool = False
    api_key: SecretStr | None = None
    clear_key: bool = False


class TranslationForm(TranslationDefaults):
    providers: dict[str, ProviderForm]


class CommonSettings(Strict):
    revision: int = Field(ge=0)
    execution: Execution
    storage: Upload
    defaults: Defaults
    retention: Retention
    logging: LogLevel


class ServiceForm(CommonSettings):
    translation: TranslationForm


class SavedSettings(CommonSettings):
    translation: TranslationConfig


def validate_defaults(d, c):
    require(d.pipeline in MODES and d.language in LANG, "默认流水线或源语言无效")
    require(
        d.sensitivity in SENS and d.output_format in ["srt", "vtt", "both"],
        "灵敏度或输出格式无效",
    )
    params = fields("balanced")
    for name, v in d.balanced.items():
        if name == "japanese_model":
            m = c.models.get(v) if isinstance(v, str) else None
            require(
                m and "balanced" in m.pipelines and "japanese" in m.languages,
                "日语模型未注册或不匹配",
            )
        elif name == "cpu_compute_type":
            require(
                v in ["auto", "int8", "int8_float32", "float32"], "CPU 计算精度无效"
            )
        else:
            validate_option(name, v, params)
    require(
        "scene_clustering_threshold" not in d.balanced
        or d.balanced.get("scene_detection_method", "semantic") == "semantic",
        "场景聚类阈值需要 semantic",
    )


def provider(name, form, old):
    require(
        name.strip() == name
        and name
        and len(name) <= 100
        and name not in ("__proto__", "constructor", "prototype"),
        "翻译服务名称无效",
    )
    require(
        all(m.strip() == m and m for m in form.models)
        and len(set(form.models)) == len(form.models),
        "翻译模型不能为空或重复",
    )
    require(
        form.default_model is None
        or (form.default_model and form.default_model.strip() == form.default_model),
        "默认模型不能为空或包含首尾空格",
    )
    endpoint = form.endpoint or PRESETS[form.type]["endpoint"]
    if form.type in ("custom", "ollama"):
        try:
            url = urlsplit(endpoint or "")
            valid = (
                url.scheme in ("http", "https")
                and url.hostname
                and not (url.username or url.password or url.query or url.fragment)
            )
            _ = url.port
        except ValueError:
            valid = False
        require(valid, "请填写有效的 HTTP(S) 翻译地址，不要包含凭据、查询参数或片段")
    else:
        require(not endpoint, "云供应商不能指定自定义地址")
    require(
        not form.default_model or not form.models or form.default_model in form.models,
        "默认翻译模型未获许可",
    )
    require(
        not form.enabled
        or form.models
        or form.default_model
        or PRESETS[form.type]["default_model"],
        "请指定默认翻译模型",
    )
    if form.type == "llama_cpp":
        require(not form.api_key and not form.rate_limit, "内置翻译不接受密钥和限速")
        require(
            all(m in MODELS for m in form.models)
            and (not form.default_model or form.default_model in MODELS),
            "内置翻译档位无效",
        )
    else:
        require(form.local is None, "只有内置翻译支持本地运行参数")
    p = Provider(
        local=form.local,
        type=form.type,
        enabled=form.enabled,
        models=form.models,
        default_model=form.default_model,
        endpoint=endpoint,
        rate_limit=form.rate_limit,
        max_retries=form.max_retries,
    )
    if form.api_key:
        require(
            not form.clear_key and form.api_key.get_secret_value().strip(),
            "请检查密钥和清除选项",
        )
        p.api_key = form.api_key
    elif (
        old and not form.clear_key and (old.type, old.endpoint) == (p.type, p.endpoint)
    ):
        p.key_env = old.key_env
        p.api_key = old.api_key
    require(not p.enabled or usable(p), f"翻译服务 {name} 缺少可用凭据或地址")
    return p


class ServiceSettings:
    def __init__(self, rt):
        self.rt = rt
        self.path = rt.root / "database" / "settings.json"
        self.revision = 0
        if self.path.exists():
            saved = SavedSettings.model_validate_json(
                self.path.read_text(encoding="utf-8")
            )
            self.apply(saved)

    def read(self):
        c = self.rt.cfg
        tr = c.translation.model_dump(exclude={"providers"})
        tr["providers"] = {
            name: p.model_dump(exclude={"key_env", "api_key"})
            | {"has_key": bool(key(p))}
            for name, p in c.translation.providers.items()
        }
        return c.model_dump(
            include={"execution", "retention", "defaults", "logging"}
        ) | dict(
            revision=self.revision,
            storage=c.storage.model_dump(include={"max_upload_mb", "min_free_mb"}),
            translation=tr,
        )

    def apply(self, form):
        self.revision = form.revision
        c = self.rt.cfg
        c.storage.min_free_mb = form.storage.min_free_mb
        c.storage.max_upload_mb = form.storage.max_upload_mb
        c.defaults = form.defaults
        c.execution = form.execution
        c.retention = form.retention
        c.logging = form.logging.model_dump()
        c.translation = form.translation
        self.rt.update_limits()
        self.rt.monitor.wake.set()
        for name in ["", "uvicorn", "uvicorn.error"]:
            logging.getLogger(name).setLevel(form.logging.level)

    def save(self, form):
        require(form.revision == self.revision, "配置已被其他窗口更新，请重新加载", 409)
        c = self.rt.cfg
        validate_defaults(form.defaults, c)
        if form.defaults != c.defaults or form.execution.device != c.execution.device:
            candidate = copy(self.rt.engine)
            candidate.cfg = c.model_copy(
                update={"defaults": form.defaults, "execution": form.execution}
            )
            candidate.prepare(Submit())
        t = form.translation
        providers = {
            n: provider(n, f, c.translation.providers.get(n))
            for n, f in t.providers.items()
        }
        if t.default_provider:
            selected = providers.get(t.default_provider)
            require(selected and usable(selected), "默认翻译服务必须已启用且可用")
        else:
            t.default_provider = next(
                (k for k, p in providers.items() if usable(p)), None
            )
        require(
            sum(p.type == "llama_cpp" for p in providers.values()) <= 1,
            "只能配置一个内置服务",
        )
        for name, p in providers.items():
            if p.type != "llama_cpp" or not p.enabled:
                continue
            if name == t.default_provider:
                require(
                    t.default_source == "japanese" and t.default_target == "chinese",
                    "默认内置翻译需要选择日语到简体中文",
                )
            old = c.translation.providers.get(name)
            if (
                not old
                or not old.enabled
                or old.type != p.type
                or old.local.threads != p.local.threads
            ):
                require(p.local.threads <= cpu_limit(), "翻译线程超过可用 CPU 数")
            for m in p.models:
                if (
                    not old
                    or not old.enabled
                    or old.type != p.type
                    or m not in old.models
                    or (p.default_model == m and old.default_model != m)
                ):
                    require(
                        self.rt.engine.local.status(m) == "ready",
                        f"内置模型 {m} 未通过校验",
                    )
        tr = TranslationConfig(
            **t.model_dump(exclude={"providers"}), providers=providers
        )
        # Keep environment references private. Do not copy their values into the file.
        saved = SavedSettings(
            **form.model_dump(exclude={"translation", "revision"}),
            revision=self.revision + 1,
            translation=tr,
        )
        data = saved.model_dump()
        for name, p in providers.items():
            if p.api_key:
                data["translation"]["providers"][name]["api_key"] = (
                    p.api_key.get_secret_value()
                )
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", dir=self.path.parent, delete=False, encoding="utf-8"
            ) as f:
                tmp = f.name
                json.dump(data, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except OSError:
            if tmp:
                Path(tmp).unlink(missing_ok=True)
            require(False, "无法写入服务配置，请检查数据目录权限和剩余空间", 503)
        self.apply(saved)
        return self.read()


@router.get("/settings", summary="读取服务配置，供应商密钥仅返回是否已设置")
async def read(request: Request):
    return request.app.state.settings.read()


@router.put("/settings", summary="保存并应用服务配置，需提供当前 revision")
async def save(request: Request, body: ServiceForm):
    saved = request.app.state.settings.save(body)
    request.app.state.hub.publish(
        None, dict(event="settings.changed", revision=saved["revision"])
    )
    return saved


class ProviderTest(Strict):
    provider: str
    model: str | None = None


@router.post(
    "/translation/test", summary="用合成字幕测试已保存的翻译服务，可能产生费用"
)
async def test_translation(request: Request, body: ProviderTest):
    rt = request.app.state.runtime
    tr = rt.cfg.translation
    p = tr.providers.get(body.provider)
    require(p and usable(p), "请先保存并启用该服务")
    model = body.model or p.default_model
    require(model in p.models, "翻译模型未许可")
    require(not rt.probe_lock.locked(), "另一个连接测试正在执行", 409)
    async with rt.probe_lock:
        await rt.test_provider(body.provider, p, model)
    return {"success": True, "model": model}


class ModelQuery(Strict):
    provider: str
    type: ProviderType
    endpoint: str | None = None
    api_key: SecretStr | None = None
    clear_key: bool = False


@router.post("/translation/models", summary="按需读取供应商模型列表，不修改许可范围")
async def models(request: Request, body: ModelQuery):
    if body.type == "llama_cpp":
        registry = request.app.state.runtime.engine.local
        await registry.scan(force=True)
        return dict(
            models=[k for k in MODELS if registry.status(k) == "ready"],
            local_translation=registry.describe(),
        )
    old = request.app.state.runtime.cfg.translation.providers.get(body.provider)
    form = ProviderForm(**body.model_dump(exclude={"provider"}), enabled=False)
    p = provider(body.provider, form, old)
    token = key(p)
    require(token or p.type in ("openrouter", "custom", "ollama"), "请填写供应商密钥")
    try:
        result = await asyncio.wait_for(
            asyncio.to_thread(list_models, p.type, p.endpoint, token), timeout=15
        )
    except (OSError, ValueError, TypeError, AttributeError, TimeoutError):
        require(False, "未能获取模型列表，请检查地址、密钥和网络，或手动输入模型", 502)
    return {"models": result}


class Scheduler(Strict):
    mode: Literal["normal", "paused", "pause_asr", "pause_translation", "maintenance"]
    cancel_active: bool = False


@router.post("/scheduler")
async def scheduler(request: Request, body: Scheduler):
    rt = request.app.state.runtime
    require(
        not body.cancel_active or body.mode == "paused", "停止运行任务前必须暂停调度"
    )
    rt.set_mode(body.mode)
    request.app.state.hub.publish(
        None, dict(event="scheduler.changed", scheduler=rt.mode)
    )
    stopped = []
    if body.cancel_active:
        for task, (_, _, t) in list(rt.active.items()):
            if t["status"] == "running" and t["stage"] not in (
                "validating",
                "finalizing",
            ):
                rt.cancel(task)
                stopped.append(task)
    return dict(mode=rt.mode, canceling=stopped)


def usage(root):
    size = 0
    for base, _, names in os.walk(root):
        for name in names:
            try:
                size += (Path(base) / name).lstat().st_size
            except OSError:
                continue
    return size


@router.get("/storage")
async def storage(request: Request):
    rt = request.app.state.runtime
    dirs = {key: rt.root / key for key in ("uploads", "tasks", "database")}
    dirs["cache"] = rt.cfg.storage.cache_dir
    return dict(
        usage=await asyncio.to_thread(lambda: {k: usage(v) for k, v in dirs.items()})
    )


@router.post("/storage/sweep")
async def sweep(request: Request):
    request.app.state.runtime.sweep()
    return await storage(request)
