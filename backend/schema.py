import os
from pathlib import Path
from typing import Annotated, Literal, get_args

import yaml
from fastapi import HTTPException
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    PositiveInt,
    SecretStr,
    StrictBool,
    StringConstraints,
    model_validator,
)

from .catalog import PRESETS
from .local_models import MODELS, cpu_limit


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Server(Strict):
    host: str = "0.0.0.0"
    port: PositiveInt = 8080


class Storage(Strict):
    data_dir: Path
    models_dir: Path
    cache_dir: Path
    min_free_mb: int = Field(1024, ge=0)
    max_upload_mb: PositiveInt = 2048


class Execution(Strict):
    sse_enabled: bool = True
    sse_max_connections: int = Field(100, ge=1, le=1000)
    sse_retention_days: int = Field(7, ge=1, le=90)
    sample_seconds: int = Field(2, ge=1, le=60)
    idle_sample_seconds: int = Field(15, ge=1, le=300)
    raw_hours: int = Field(24, ge=1, le=168)
    minute_days: int = Field(30, ge=1, le=365)
    device: Literal["cpu", "cuda", "auto"] = "cpu"
    recovery_attempts: int = Field(0, ge=0, le=10)
    max_cpu_tasks: PositiveInt = 1
    max_gpu_tasks: PositiveInt = 1
    max_translation_tasks: PositiveInt = 1
    cpu_threads_per_task: PositiveInt = 4
    cancel_timeout_seconds: PositiveInt = 15
    task_timeout_seconds: PositiveInt = 86400
    translation_timeout_seconds: PositiveInt = 14400
    local_translation_stall_seconds: PositiveInt = 300


class Retention(Strict):
    uploads_days: PositiveInt = 7
    artifacts_days: PositiveInt = 30
    logs_days: PositiveInt = 14
    history_days: PositiveInt = 90
    failed_temp_hours: PositiveInt = 24

    @model_validator(mode="after")
    def validate_history(self):
        minimum = max(
            self.uploads_days,
            self.artifacts_days,
            self.logs_days,
            (self.failed_temp_hours + 23) // 24,
        )
        if self.history_days < minimum:
            raise ValueError(f"任务历史至少需保留 {minimum} 天，不能短于其他保留期限")
        return self


class Model(Strict):
    path: str
    pipelines: list[str]
    languages: list[str] = ["japanese", "korean", "chinese", "english"]
    version: str = "local"


ProviderType = Literal[
    "llama_cpp",
    "deepseek",
    "openrouter",
    "gemini",
    "claude",
    "gpt",
    "glm",
    "groq",
    "ollama",
    "custom",
]
Tone = Literal["standard", "contextual", "pornify"]


SourceLanguage = Literal["japanese", "korean", "chinese", "english"]
TargetLanguage = Literal[
    "english",
    "chinese",
    "indonesian",
    "portuguese",
    "spanish",
    "french",
    "italian",
    "thai",
    "korean",
]
LANGUAGE_CODES = dict(
    japanese="ja",
    korean="ko",
    chinese="zh",
    english="en",
    indonesian="id",
    portuguese="pt",
    spanish="es",
    french="fr",
    italian="it",
    thai="th",
)
SOURCES = get_args(SourceLanguage)
TARGETS = get_args(TargetLanguage)
SceneThreshold = Annotated[float, Field(ge=1, le=300)]
BatchSize = Annotated[int, Field(ge=1, le=100)]
Temperature = Annotated[float, Field(ge=0, le=2)]
TopP = Annotated[float, Field(ge=0, le=1)]


class LocalOptions(Strict):
    threads: PositiveInt = Field(default_factory=lambda: min(8, cpu_limit()))
    idle_seconds: int = Field(300, ge=0, le=86400)
    startup_timeout_seconds: PositiveInt = 120
    request_timeout_seconds: PositiveInt = 120
    cpu_asr_limit: PositiveInt | None = None


class ProviderLimits(Strict):
    local: LocalOptions | None = None
    max_retries: int = Field(3, ge=1, le=10)
    rate_limit: int | None = Field(None, ge=1, le=1000)


class Provider(ProviderLimits):
    type: ProviderType
    api_key: SecretStr | None = Field(None, exclude=True)
    models: list[str] = []
    default_model: str | None = None
    endpoint: str | None = None
    key_env: str | None = None
    enabled: bool = False

    @model_validator(mode="after")
    def resolve_model(self):
        if self.type == "llama_cpp":
            if self.api_key or self.key_env or self.endpoint or self.rate_limit:
                raise ValueError("内置翻译不接受外部服务配置")
            if any(k not in MODELS for k in self.models) or (
                self.default_model and self.default_model not in MODELS
            ):
                raise ValueError("内置翻译仅支持 quality 和 speed")
            self.local = self.local or LocalOptions()
        elif self.local is not None:
            raise ValueError("只有内置翻译支持本地运行参数")
        preset = PRESETS[self.type]
        if self.type == "ollama" and not self.endpoint:
            self.endpoint = preset["endpoint"]
        if not self.default_model:
            self.default_model = (
                self.models[0] if self.models else preset["default_model"]
            )
        if not self.models and self.default_model:
            self.models = [self.default_model]
        if self.enabled and not self.models:
            raise ValueError("请指定默认翻译模型")
        if self.default_model and self.default_model not in self.models:
            raise ValueError("默认翻译模型未获许可")
        return self


class TranslationDefaults(Strict):
    default_source: SourceLanguage = "japanese"
    default_target: TargetLanguage = "chinese"
    scene_threshold: SceneThreshold = 60
    max_batch_size: BatchSize = 30
    temperature: Temperature | None = None
    top_p: TopP | None = None
    default_provider: str | None = None
    tone: Tone = "standard"

    @model_validator(mode="after")
    def different_languages(self):
        if self.default_source == self.default_target:
            raise ValueError("字幕默认源语言与默认目标语言必须不同")
        return self


class TranslationConfig(TranslationDefaults):
    providers: dict[str, Provider] = {}

    @model_validator(mode="before")
    @classmethod
    def read_saved_defaults(cls, data):
        # v0.4 stored settings only. Never turn a globally disabled installation on.
        if not isinstance(data, dict) or "enabled" not in data:
            return data
        data = dict(data)
        enabled = data.pop("enabled")
        model = data.pop("default_model", None)
        providers = {k: dict(p) for k, p in data.get("providers", {}).items()}
        default = data.get("default_provider")
        if model and default in providers:
            providers[default]["default_model"] = model
        if enabled is not True:
            for p in providers.values():
                p["enabled"] = False
            data["default_provider"] = None
        return data | {"providers": providers}

    @model_validator(mode="after")
    def resolve_provider(self):
        if sum(p.type == "llama_cpp" for p in self.providers.values()) > 1:
            raise ValueError("仅允许配置一个内置翻译服务")
        if not self.default_provider:
            self.default_provider = next(
                (k for k, p in self.providers.items() if p.enabled), None
            )
        elif (
            self.default_provider not in self.providers
            or not self.providers[self.default_provider].enabled
        ):
            raise ValueError("默认翻译服务必须已启用")
        if (
            self.default_provider
            and self.providers[self.default_provider].local
            and (self.default_source, self.default_target) != ("japanese", "chinese")
        ):
            raise ValueError("默认内置翻译需要选择日语到简体中文")
        return self


class Defaults(Strict):
    model: str | None = None
    pipeline: str = "balanced"
    language: str = "japanese"
    sensitivity: str = "aggressive"
    output_format: str = "srt"
    balanced: dict = {}


class Settings(Strict):
    server: Server = Server()
    storage: Storage
    execution: Execution = Execution()
    defaults: Defaults = Defaults()
    models: dict[str, Model]
    translation: TranslationConfig = TranslationConfig()
    retention: Retention = Retention()
    logging: dict = {"level": "INFO"}


def settings():
    p = Path(os.getenv("HEADLESS_CONFIG", "config/example.yaml"))
    return Settings.model_validate(yaml.safe_load(p.read_text()))


TaskType = Literal["transcribe", "translate"]


class TranslateOptions(Strict):
    provider: str | None = None
    model: str | None = Field(
        None,
        description="供应商许可模型。内置日中翻译使用 quality 或 speed，省略时沿用默认档位。",
    )
    target: TargetLanguage | None = None
    movie_title: str | None = Field(None, max_length=512)
    names: str | None = Field(None, max_length=4096)
    plot: str | None = Field(None, max_length=8192)
    scene_threshold: SceneThreshold | None = None
    max_batch_size: BatchSize | None = None
    temperature: Temperature | None = None
    top_p: TopP | None = None
    tone: Tone | None = None


class Translation(TranslateOptions):
    enabled: bool = False


class SubtitleOutput(Strict):
    format: Literal["srt", "vtt", "both"] | None = None


class Output(SubtitleOutput):
    signature: bool = True


Tag = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=64,
        pattern=r"^[^,，\x00-\x1f\x7f]+$",
    ),
]
Tags = Annotated[
    list[Tag],
    Field(max_length=32),
    AfterValidator(lambda tags: list(dict.fromkeys(tags))),
]


class QueueChange(Strict):
    action: Literal["front", "back", "pause", "resume", "priority"]
    priority: int | None = Field(None, ge=-100, le=100)


class TaskTags(Strict):
    tags: Tags
    expected_tags: Tags | None = None


class Job(Strict):
    webhooks: list[str] | None = Field(None, max_length=32)
    priority: int = Field(0, ge=-100, le=100)
    client_id: str | None = Field(None, max_length=128)
    tags: Tags = Field(
        default_factory=list, description="任务标签，追加翻译省略时继承来源标签"
    )

    def fingerprint_data(self):
        # Preserve pre-tag request digests and distinguish explicit [] from inheritance.
        return self.model_dump(exclude={"tags", "webhooks"} - self.model_fields_set)


class EngineOptions(Strict):
    model_config = ConfigDict(extra="allow")
    __pydantic_extra__: dict[str, str | int | float] = Field(init=False)
    direct_to_english: StrictBool = False


class Submit(Job):
    engine: EngineOptions = EngineOptions()
    translation: Translation = Translation()
    output: Output = Output()


class AppendTranslation(Job):
    translation: TranslateOptions = TranslateOptions()
    output: SubtitleOutput = SubtitleOutput()


class SubtitleUpload(AppendTranslation):
    language: SourceLanguage | None = None


def require(ok, why, code=422):
    if not ok:
        raise HTTPException(code, why)
