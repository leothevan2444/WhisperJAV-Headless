import os
from pathlib import Path
from typing import Literal

import yaml
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, PositiveInt


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Server(Strict):
    host: str = "0.0.0.0"
    port: PositiveInt = 8080
    api_key_env: str = "HEADLESS_API_KEY"


class Storage(Strict):
    data_dir: Path
    models_dir: Path
    cache_dir: Path
    allowed_input_roots: list[Path]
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


class Model(Strict):
    path: str
    pipelines: list[str]
    languages: list[str] = ["japanese", "korean", "chinese", "english"]
    version: str = "local"


class Provider(Strict):
    type: Literal[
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
    models: list[str] = Field(min_length=1)
    endpoint: str | None = None
    key_env: str | None = None
    enabled: bool = False


class TranslationConfig(Strict):
    enabled: bool = False
    providers: dict[str, Provider] = {}


class Defaults(Strict):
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


class Input(Strict):
    type: Literal["path", "upload"]
    path: str | None = None


class Translation(Strict):
    enabled: bool = False
    provider: str | None = None
    model: str | None = None
    target: Literal["chinese"] = "chinese"
    tone: Literal["standard", "contextual", "pornify"] = "standard"


class Output(Strict):
    format: Literal["srt", "vtt", "both"] | None = None
    signature: bool = True


class Submit(Strict):
    input: Input
    task_type: Literal["transcribe", "direct-to-english"] = "transcribe"
    priority: int = Field(0, ge=-100, le=100)
    client_id: str | None = Field(None, max_length=128)
    engine: dict[str, str | int | float] = {}
    translation: Translation = Translation()
    output: Output = Output()


def require(ok, why, code=422):
    if not ok:
        raise HTTPException(code, why)
