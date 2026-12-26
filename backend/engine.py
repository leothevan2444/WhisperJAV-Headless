import hashlib
import json
import os
import shutil
import subprocess

from .catalog import PRESETS
from .local_models import Registry, cpu_limit, snapshot
from .schema import LANGUAGE_CODES, SOURCES, TARGETS, require

VERSION = "1.10.3"
MODES = ["balanced", "fast", "faster", "fidelity", "transformers", "qwen"]
LANG = {lang: LANGUAGE_CODES[lang] for lang in SOURCES}
SENS = ["aggressive", "balanced", "conservative"]
SCENE = ["semantic", "silero", "auditok"]
SEG = ["none", "silero", "silero-v4.0", "ten", "firered-vad"]
CT = MODES[:3]


def number(low, high, kind="number"):
    return dict(type=kind, min=low, max=high)


def integer(low, high):
    return number(low, high, "integer")


def fields(mode):
    f = {}
    if mode in CT + ["fidelity"]:
        f.update(
            sensitivity=SENS, vad_threshold=number(0, 1), speech_pad_ms=integer(0, 5000)
        )
        if mode != "faster":
            f.update(
                scene_detection_method=SCENE, scene_clustering_threshold=number(0, 2)
            )
        if mode in CT:
            f["compute_type"] = [
                "auto",
                "int8",
                "int8_float32",
                "float32",
                "float16",
                "int8_float16",
            ]
        if mode in ["balanced", "fidelity"]:
            f["model_refresh_audio_minutes"] = number(0, 1440)
        if mode == "balanced":
            f["vad_version"] = ["4.0", "3.1", "6.2"]
        else:
            f.update(speech_segmenter=SEG, max_group_duration=number(0.1, 120))
    elif mode == "transformers":
        f.update(
            hf_scene=["none", "auditok", "silero"],
            hf_chunk_length=integer(1, 120),
            hf_stride=number(0, 60),
            hf_batch_size=integer(1, 64),
            hf_beam_size=integer(1, 32),
            hf_temperature=number(0, 2),
            hf_timestamps=["segment", "word"],
            hf_attn=["sdpa", "eager"],
        )
    else:
        f.update(
            qwen_dtype=["auto", "float32", "float16", "bfloat16"],
            qwen_attn=["auto", "sdpa", "eager"],
            qwen_scene=SCENE + ["none"],
            qwen_segmenter=SEG + ["whisperseg"],
            qwen_enhancer=["none", "ffmpeg-dsp"],
            qwen_sensitivity=SENS,
            qwen_vad_threshold=number(0, 1),
            qwen_vad_padding=integer(0, 5000),
            qwen_max_group_duration=number(0.1, 120),
            qwen_batch_size=integer(1, 32),
            qwen_max_tokens=integer(1, 8192),
            qwen_repetition_penalty=number(0.1, 5),
            qwen_timestamp_mode=[
                "vad_only",
                "aligner_interpolation",
                "aligner_vad_fallback",
                "aligner_only",
            ],
            qwen_aligner=["wav2vec2-ja", "qwen3-fa-gguf", "parakeet-ctc-ja"],
        )
    return f


def validate_option(name, value, params):
    rule = params.get(name)
    require(rule, f"不支持参数 {name}")
    if isinstance(rule, list):
        ok = value in rule
    else:
        kinds = (int,) if rule["type"] == "integer" else (int, float)
        ok = type(value) in kinds and rule["min"] <= value <= rule["max"]
    require(ok, f"参数值无效 {name}")


def provider_ref(p):
    # A queued translation pins its destination. Model permission is checked live.
    return hashlib.sha256(
        p.model_dump_json(include={"type", "endpoint"}).encode()
    ).hexdigest()


def config_ref(p):
    # ASR model registrations and pre-0.5.1 translations used this full hash.
    return hashlib.sha256(
        p.model_dump_json(exclude={"default_model", "local"}).encode()
    ).hexdigest()


def key(p):
    if p.api_key:
        return p.api_key.get_secret_value()
    return os.getenv(p.key_env, "") if p.key_env else ""


def usable(p):
    if not p.enabled or (p.key_env and not key(p)):
        return False
    if p.type == "llama_cpp":
        return True
    if p.type in ["custom", "ollama"]:
        return bool(p.endpoint and p.endpoint.startswith(("http://", "https://")))
    return bool(key(p)) and not p.endpoint


class Engine:
    def __init__(self, c):
        self.cfg = c
        self.python = os.getenv("ENGINE_PYTHON", "/engine/bin/python")
        self.home = os.getenv("ENGINE_SOURCE", "/upstream")
        self.devices = ["cpu"]
        self.modules = set()
        self.root = c.storage.models_dir.resolve()
        self.local = Registry(self.root)
        self.refresh()

    def refresh(self):
        code = """import importlib.util as u, json,torch
print(json.dumps([torch.cuda.is_available(),[x for x in ['whisperjav','faster_whisper','stable_whisper','whisper','transformers','qwen_asr','PySubtrans','fireredvad','crispasr'] if u.find_spec(x)]]))"""
        try:
            p = subprocess.run(
                [self.python, "-c", code],
                env=self.env(),
                capture_output=True,
                timeout=60,
                check=True,
            )
            cuda, mods = json.loads(p.stdout.splitlines()[-1])
            if cuda:
                self.devices.append("cuda")
            self.modules = set(mods)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass

    def env(self):
        n = str(self.cfg.execution.cpu_threads_per_task)
        cache = str(self.cfg.storage.cache_dir)
        return dict(
            {
                k: os.environ[k]
                for k in [
                    "PATH",
                    "LD_LIBRARY_PATH",
                    "CUDA_VISIBLE_DEVICES",
                    "NVIDIA_VISIBLE_DEVICES",
                    "SSL_CERT_FILE",
                ]
                if k in os.environ
            },
            USER="worker",
            LANG="C.UTF-8",
            HOME=cache,
            OMP_NUM_THREADS=n,
            MKL_NUM_THREADS=n,
            OPENBLAS_NUM_THREADS="1",
            NUMBA_NUM_THREADS="1",
            NUMBA_CACHE_DIR=cache + "/jit",
            PYTHONPATH=self.home,
            PYTHONDONTWRITEBYTECODE="1",
            HF_HUB_OFFLINE="1",
            HF_HOME=cache + "/hf",
            TORCH_HOME=str(self.root / "torch"),
            WHISPERJAV_FIREREDVAD_MODEL_DIR=str(self.root / "fire"),
        )

    def model_path(self, name):
        p = (self.root / self.cfg.models[name].path).resolve()
        require(p.is_relative_to(self.root), "模型路径越界")
        return p

    def available(self, name, mode):
        p = self.model_path(name)
        if mode in CT:
            return all(
                (p / name).is_file()
                for name in ("model.bin", "config.json", "tokenizer.json")
            )
        if mode == "fidelity":
            return p.is_file()
        return (p / "config.json").is_file() and any(p.glob("*.safetensors"))

    def capabilities(self):
        pipes = {}
        for m in MODES:
            need = {
                "whisperjav",
                {
                    "qwen": "qwen_asr",
                    "transformers": "transformers",
                    "fidelity": "whisper",
                }.get(m, "faster_whisper"),
            }
            missing = sorted(need - self.modules)
            models = {
                k: dict(
                    available=self.available(k, m),
                    languages=v.languages,
                    version=v.version,
                )
                for k, v in self.cfg.models.items()
                if m in v.pipelines
            }
            if m in CT + ["fidelity"] and "stable_whisper" not in self.modules:
                missing.append("stable_whisper")
            if not any(x["available"] for x in models.values()):
                missing.append("模型权重")
            if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
                missing.append("ffmpeg/ffprobe")
            pipes[m] = dict(
                available=not missing,
                missing=missing,
                models=models,
                parameters=fields(m),
                cpu_benchmark=m != "qwen",
                cuda_benchmark=False,
            )
        tr = self.cfg.translation
        providers = {
            k: dict(type=p.type, models=p.models, default_model=p.default_model)
            for k, p in tr.providers.items()
            if p.type != "llama_cpp" and usable(p) and "PySubtrans" in self.modules
        }
        for name, p in tr.providers.items():
            if p.type == "llama_cpp" and usable(p):
                ready = [k for k in p.models if self.local.status(k) == "ready"]
                if ready and p.local.threads <= cpu_limit():
                    providers[name] = dict(
                        type=p.type,
                        models=ready,
                        default_model=p.default_model
                        if p.default_model in ready
                        else None,
                        languages={"japanese": ["chinese"]},
                        parameters=["model", "target"],
                    )
        return dict(
            version=VERSION,
            devices=self.devices,
            languages=list(LANG),
            pipelines=pipes,
            providers=providers,
            translation_presets=PRESETS,
            local_translation=self.local.describe(),
            local_cpu_limit=cpu_limit(),
            translation_sources=SOURCES,
            translation_targets=TARGETS,
            translation_defaults=tr.model_dump(exclude={"providers"}),
            formats=["srt", "vtt", "both"],
            task_types=["transcribe", "translate"],
            subtitle_extensions=[".srt", ".vtt"],
        )

    def prepare(self, q):
        c = self.cfg
        defaults = c.defaults
        direct = q.engine.direct_to_english
        e = q.engine.model_dump(exclude={"direct_to_english"})
        m = e.pop("pipeline", defaults.pipeline)
        lang = e.pop("language", defaults.language)
        device = e.pop("device", c.execution.device)
        if device == "auto":
            device = self.devices[-1]
        require(device in self.devices, "设备不可用")
        require(m in MODES and lang in LANG, "流水线或语言无效")
        caps = self.capabilities()
        pipe = caps["pipelines"][m]
        require(pipe["available"], "流水线缺少 " + ",".join(pipe["missing"]))
        jp = m == "balanced" and lang == "japanese"
        preferred = (
            defaults.model
            if (m, lang) == (defaults.pipeline, defaults.language)
            else None
        )
        model = e.pop(
            "model",
            preferred or (defaults.balanced.get("japanese_model") if jp else None),
        )
        if model is None:
            model = next(
                (
                    k
                    for k, v in pipe["models"].items()
                    if v["available"] and lang in v["languages"]
                ),
                None,
            )
        v = pipe["models"].get(model)
        require(
            v and v["available"] and lang in v["languages"],
            "模型未安装或与语言、流水线不匹配",
        )
        if e.get("qwen_segmenter") == "whisperseg":
            require(
                (
                    self.cfg.storage.cache_dir
                    / "hf"
                    / "hub"
                    / "models--TransWithAI--Whisper-Vad-EncDec-ASMR-onnx"
                ).is_dir(),
                "缺少 WhisperSeg 缓存",
            )
        if (
            e.get("qwen_timestamp_mode", "vad_only") != "vad_only"
            or "qwen_aligner" in e
        ):
            require("crispasr" in self.modules, "当前镜像未安装 CrispASR 对齐后端")
        if m in CT + ["fidelity"]:
            e.setdefault("sensitivity", defaults.sensitivity)
        if m == "balanced":
            for k, val in defaults.balanced.items():
                if k == "cpu_compute_type" and device == "cpu":
                    e.setdefault("compute_type", val)
                if k in fields(m) and (jp or k != "vad_threshold"):
                    e.setdefault(k, val)
        if (
            (
                m == "fidelity"
                and e.get("speech_segmenter", "firered-vad") == "firered-vad"
            )
            or e.get("speech_segmenter") == "firered-vad"
            or e.get("qwen_segmenter") == "firered-vad"
        ):
            require(
                all(
                    (self.root / "fire" / file).is_file()
                    for file in ["cmvn.ark", "model.pth.tar"]
                ),
                "缺少 FireRedVAD 权重",
            )
        if m == "qwen":
            e.setdefault("qwen_segmenter", "silero-v4.0")
            require(not direct, "Qwen 仅转写")
        for k, val in e.items():
            validate_option(k, val, pipe["parameters"])
        require(
            "scene_clustering_threshold" not in e
            or e.get("scene_detection_method", "semantic") == "semantic",
            "聚类阈值需要 semantic",
        )
        require(
            device != "cpu"
            or (
                e.get("compute_type") not in ("float16", "int8_float16")
                and e.get("qwen_dtype") != "float16"
            ),
            "CPU 不支持 FP16",
        )
        require(e.get("hf_stride", 0) * 2 < e.get("hf_chunk_length", 15), "步幅过大")
        require(
            "qwen_aligner" not in e or e.get("qwen_timestamp_mode") != "vad_only",
            "对齐器与 vad_only 冲突",
        )
        if "none" in (e.get("speech_segmenter"), e.get("qwen_segmenter")):
            require(
                not any(
                    k.startswith(("vad_", "qwen_vad_"))
                    or k in ("speech_pad_ms", "max_group_duration")
                    for k in e
                ),
                "已关闭语音检测",
            )
        ref = None
        if q.translation.enabled:
            require(not direct, "直接英译与附带字幕翻译互斥")
            ref = self.translation_options(q.translation, lang)
        q.output.format = q.output.format or defaults.output_format
        require(q.output.format in caps["formats"], "格式无效")
        return dict(
            direct_to_english=direct,
            pipeline=m,
            language=lang,
            device=device,
            model=model,
            version=v["version"],
            model_ref=config_ref(self.cfg.models[model]),
            engine_version=VERSION,
            options=e,
            threads=c.execution.cpu_threads_per_task,
            provider_ref=ref,
            **(self.local_effective(q.translation) if ref else {}),
        )

    def local_effective(self, t):
        p = self.cfg.translation.providers[t.provider]
        return (
            dict(local_translation=snapshot(t.model, p.local.threads))
            if p.type == "llama_cpp"
            else {}
        )

    def translation_options(self, t, lang):
        c = self.cfg.translation
        t.target = t.target or c.default_target
        require(lang in SOURCES and lang != t.target, "字幕源语言与目标语言必须不同")
        t.provider = t.provider or c.default_provider
        p = c.providers.get(t.provider)
        if p and p.type == "llama_cpp":
            require(usable(p), "内置翻译未启用")
            require(
                lang == "japanese" and t.target == "chinese",
                "内置翻译仅支持日语到简体中文",
            )
            for name in (
                "tone",
                "scene_threshold",
                "max_batch_size",
                "temperature",
                "top_p",
                "names",
                "movie_title",
                "plot",
            ):
                require(getattr(t, name) is None, f"内置翻译不支持 {name}")
            t.model = t.model or p.default_model
            require(t.model in p.models, "翻译档位未许可")
            require(p.local.threads <= cpu_limit(), "翻译线程超过可用 CPU 数")
            require(
                self.local.status(t.model) == "ready",
                f"内置翻译模型 {t.model} 不可用，请检查挂载和校验状态",
            )
            return provider_ref(p)
        for field in ("scene_threshold", "max_batch_size", "temperature", "top_p"):
            if getattr(t, field) is None:
                setattr(t, field, getattr(c, field))
        require(t.provider, "请先在服务设置中启用翻译服务")
        t.tone = t.tone or c.tone
        require(
            p and usable(p) and "PySubtrans" in self.modules,
            "翻译未启用或配置不可用",
        )
        t.model = t.model or p.default_model
        require(t.model in p.models, "翻译模型未许可")
        return provider_ref(p)

    def prepare_translation(self, q, lang):
        q.output.format = q.output.format or self.cfg.defaults.output_format
        require(q.output.format in ("srt", "vtt", "both"), "格式无效")
        return dict(
            language=lang,
            provider_ref=self.translation_options(q.translation, lang),
            **self.local_effective(q.translation),
            threads=self.cfg.execution.cpu_threads_per_task,
        )

    def command(self, task, source, work):
        a = task["effective"]
        m = a["pipeline"]
        q = task["request"]
        args = [
            self.python,
            "-u",
            "-m",
            "whisperjav.main",
            str(source),
            "--mode",
            m,
            "--language",
            a["language"],
            "--subs-language",
            "direct-to-english" if a["direct_to_english"] else "native",
            "--device",
            a["device"],
            "--output-format",
            "srt",
            "--output-dir",
            str(work / "output"),
            "--temp-dir",
            str(work / "temp" / "engine"),
            {"transformers": "--hf-model-id", "qwen": "--qwen-model-id"}.get(
                m, "--model"
            ),
            str(self.model_path(a["model"])),
        ]
        if m == "transformers":
            args += ["--hf-language", LANG[a["language"]]]
        if m == "qwen":
            args += ["--qwen-language", a["language"].capitalize()]
        if not q["output"]["signature"]:
            args.append("--no-signature")
        for k, v in a["options"].items():
            args += ["--" + k.replace("_", "-"), str(v)]
        return args
