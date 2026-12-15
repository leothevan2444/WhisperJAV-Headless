import os
from pathlib import Path
from typing import Literal

import yaml
from fastapi import HTTPException
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveInt,
    SecretStr,
    StrictBool,
    model_validator,
)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Server(Strict):
    host: str = "0.0.0.0"
    port: PositiveInt = 8080


class Storage(Strict):
    data_dir: Path
    models_dir: Path
    cache_dir: Path
    max_upload_mb: PositiveInt = 2048


class Execution(Strict):
    device: Literal["cpu", "cuda", "auto"] = "cpu"
    max_cpu_tasks: PositiveInt = 1
    max_gpu_tasks: PositiveInt = 1
    max_translation_tasks: PositiveInt = 1
    cpu_threads_per_task: PositiveInt = 4
    cancel_timeout_seconds: PositiveInt = 15
    task_timeout_seconds: PositiveInt = 86400
    translation_timeout_seconds: PositiveInt = 3600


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


class Provider(Strict):
    type: ProviderType
    api_key: SecretStr | None = Field(None, exclude=True)
    models: list[str] = Field(min_length=1)
    endpoint: str | None = None
    key_env: str | None = None
    enabled: bool = False


class TranslationConfig(Strict):
    default_provider: str | None = None
    default_model: str | None = None
    tone: Tone = "standard"
    enabled: bool = False
    providers: dict[str, Provider] = {}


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
    model: str | None = None
    target: Literal["chinese"] = "chinese"
    tone: Tone | None = None


class Translation(TranslateOptions):
    enabled: bool = False


class SubtitleOutput(Strict):
    format: Literal["srt", "vtt", "both"] | None = None


class Output(SubtitleOutput):
    signature: bool = True


class Job(Strict):
    priority: int = Field(0, ge=-100, le=100)
    client_id: str | None = Field(None, max_length=128)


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
    language: Literal["japanese", "korean", "english"] | None = None


def require(ok, why, code=422):
    if not ok:
        raise HTTPException(code, why)
