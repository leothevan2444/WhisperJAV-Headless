import io
import json
import subprocess
import sys
import time
import wave
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import backend.runtime
from backend.engine import MODES, Engine
from backend.main import API, create_app
from backend.runtime import Runtime
from backend.schema import Provider, Submit, settings
from backend.store import Store

fake = Path(__file__).with_name("fake.py").resolve()


class Fake(Engine):
    def refresh(self):
        self.python = sys.executable
        self.modules = {
            "whisperjav",
            "PySubtrans",
            "faster_whisper",
            "transformers",
            "qwen_asr",
            "whisper",
            "stable_whisper",
            "fireredvad",
        }

    def command(self, t, src, work):
        assert src.is_file()
        return [
            sys.executable,
            str(fake),
            str(work / "output"),
            t["request"]["client_id"] or "ok",
        ]


def wav():
    data = io.BytesIO()
    with wave.open(data, "wb") as f:
        f.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        f.writeframes(bytes(64000))
    return data.getvalue()


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("PROVIDER_SECRET", "hidden")
    monkeypatch.setattr(backend.runtime, "worker", str(fake))
    c = settings()
    s = c.storage
    s.data_dir = tmp_path / "data"
    s.cache_dir = tmp_path / "cache"
    s.models_dir = tmp_path / "models"
    s.max_upload_mb = 1
    for m in c.models.values():
        p = s.models_dir / m.path
        if p.suffix == ".pt":
            p.touch()
            continue
        p.mkdir(parents=True)
        for k in ["model.bin", "config.json", "tokenizer.json", "model.safetensors"]:
            (p / k).touch()
    (s.models_dir / "fire").mkdir()
    for file in ["cmvn.ark", "model.pth.tar"]:
        (s.models_dir / "fire" / file).touch()
    c.translation.default_provider = "demo"
    c.translation.providers["demo"] = Provider(
        type="custom",
        models=["A"],
        endpoint="http://localhost:9999",
        key_env="PROVIDER_SECRET",
        enabled=True,
    )
    return c, Fake(c)


url = API + "/tasks"
create = API + "/transcribe"


@pytest.fixture
def client(env):
    c, e = env
    with TestClient(create_app(c, e)) as h:
        yield h


def wait(h, t, states=("succeeded", "failed", "canceled")):
    for _ in range(150):
        d = h.get(url + "/" + t["id"]).json()
        if d["status"] in states:
            return d
        time.sleep(0.05)
    raise AssertionError(d)


def upload(h, options, **kwargs):
    return h.post(
        create,
        files={"file": ("file.wav", wav())},
        data={"request": json.dumps(options)},
        **kwargs,
    )


def submit(h, q=None):
    r = upload(h, q or {})
    assert r.status_code == 202, r.text
    return r.json()


def test_audio(client, env):
    t = wait(client, submit(client))
    assert (
        t["status"] == "succeeded"
        and t["effective"]["options"]["vad_threshold"] == 0.15
    )
    link = url + "/" + t["id"]
    a = client.get(link + "/artifacts").json()[0]
    assert b"hello" in client.get(link + "/artifacts/" + a["id"]).content
    assert client.get(link + "/artifacts/nonexistent").status_code == 404
    assert len(client.get(link + "/events").json()) >= 4
    assert client.delete(link).status_code == 200
    assert not (env[0].storage.data_dir / "uploads" / t["id"]).exists()


def test_video(client, tmp_path):
    video = tmp_path / "demo.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=size=64x64:duration=1",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=d=1",
            "-c:v",
            "mpeg4",
            "-c:a",
            "aac",
            str(video),
        ],
        check=True,
    )
    result = client.post(create, files={"file": ("demo.MP4", video.read_bytes())})
    assert result.status_code == 202
    t = wait(client, result.json())
    assert t["status"] == "succeeded" and t["input_name"] == "demo.MP4"
    assert t["input_available"]
    silent = tmp_path / "silent.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-i",
            str(video),
            "-an",
            "-c",
            "copy",
            str(silent),
        ],
        check=True,
    )
    assert (
        client.post(
            create, files={"file": ("silent.mp4", silent.read_bytes())}
        ).status_code
        == 422
    )


def test_upload_only(client):
    assert upload(client, {"unsupported": True}).status_code == 422
    assert (
        client.post(
            create, files={"file": ("file.wav", wav())}, data={"extra": "value"}
        ).status_code
        == 422
    )
    assert (
        client.post(
            create, files={"file": ("file.wav", wav())}, data={"request": "invalid"}
        ).status_code
        == 422
    )
    assert client.post(create, files={"file": ("test.srt", wav())}).status_code == 422
    assert (
        client.post(
            create, files=[("file", ("a.wav", wav())), ("file", ("b.wav", wav()))]
        ).status_code
        == 400
    )
    assert client.get(url).json()["total"] == 0


def test_validation(client):
    for opts in [
        dict(device="cuda"),
        dict(model="/foo"),
        dict(speech_segmenter="none"),
        dict(vad_threshold=2),
        dict(hf_temperature=0.5),
        dict(output_dir="x"),
    ]:
        assert upload(client, dict(engine=opts)).status_code == 422
    assert (
        upload(
            client, dict(translation={"enabled": True, "provider": "unknown"})
        ).status_code
        == 422
    )
    assert client.get(url).status_code == 200
    assert "hidden" not in client.get(API + "/admin/settings").text
    spec = client.get("/openapi.json").json()
    assert (
        client.get(API + "/status").json()["headless_version"]
        == spec["info"]["version"]
    )
    post = spec["paths"][create]["post"]
    assert "/docs/tasks" in post["description"]
    assert "Idempotency-Key" in client.get("/docs/tasks").text
    content = post["requestBody"]["content"]
    assert list(content) == ["multipart/form-data"]
    Submit.model_validate_json(
        content["multipart/form-data"]["schema"]["properties"]["request"]["example"]
    )
    assert client.get(API + "/admin/settings").json()["storage"]["max_upload_mb"] == 1
    assert client.get("/readyz").status_code == 200
    assert client.post(create, files={"file": ("bad.wav", b"evil")}).status_code == 422
    assert (
        client.post(create, files={"file": ("bad.wav", bytes(1100000))}).status_code
        == 413
    )


def test_upload(client, env):
    kw = dict(files={"file": ("file.wav", wav())}, headers={"Idempotency-Key": "one"})
    t = client.post(create, **kw).json()
    assert client.post(create, **kw).json()["id"] == t["id"]
    assert upload(client, {"priority": 1}, headers=kw["headers"]).status_code == 409
    assert wait(client, t)["status"] == "succeeded"
    assert len(list((env[0].storage.data_dir / "uploads").iterdir())) == 1


def test_cancel(client):
    a = submit(client, dict(client_id="slow"))
    wait(client, a, ["running"])
    b = submit(client)
    assert client.get(url + "/" + b["id"]).json()["status"] == "queued"
    for t in [b, a]:
        assert client.post(url + "/" + t["id"] + "/cancel").status_code == 200
        assert wait(client, t)["status"] == "canceled"


def test_translation(client):
    q = dict(
        translation={"enabled": True, "provider": "demo"},
        output={"format": "both"},
    )
    t = wait(client, submit(client, q))
    assert t["error"] == "translation_incomplete" and t["translation_retry"]
    assert t["progress"]["transcription"]["percent"] == 100
    assert t["progress"]["translation"]["percent"] == 50
    assert [a["partial"] for a in t["artifacts"]] == [False, False, True, True]
    client.app.state.runtime.cfg.translation.providers["demo"].rate_limit = 17
    assert client.post(url + "/" + t["id"] + "/retry").status_code == 202
    t = wait(client, t)
    assert t["status"] == "succeeded" and t["attempt"] == 2
    [(sample, durations)] = client.app.state.runtime.db.performance_history()
    assert "translating" in durations and "starting" not in durations
    assert sample["progress"]["task_eta_seconds"] is None
    assert [a["attempt"] for a in t["artifacts"]] == [1, 1, 2, 2]
    assert t["progress"]["translation"]["percent"] == 100
    assert t["progress"]["transcription"]["percent"] == 100


@pytest.mark.parametrize(
    "name,state",
    [
        ("empty", "succeeded"),
        ("suspect", "succeeded"),
        ("missing", "failed"),
        ("fail", "failed"),
    ],
)
def test_engine_outcomes(client, name, state):
    t = wait(client, submit(client, dict(client_id=name)))
    assert t["status"] == state
    if name == "empty":
        assert not t["artifacts"]
    if state == "succeeded":
        assert name in t["warnings"]


def test_recovery(env):
    c, e = env
    db = Store(c.storage.data_dir / "database")
    for i in range(3):
        req = Submit(priority=i)
        t = db.create(str(i), req, e.prepare(req), "demo.wav", None, "")
    db.set(t, "running", "transcribing")
    db.close()
    rt = Runtime(c, e)
    rt.recover()
    assert rt.db.get("2")["error"] == "service_interrupted"
    assert [t["id"] for t in rt.db.pending()] == ["1", "0"]
    rt.db.close()


def test_commands(env):
    c, e = env
    for m in MODES:
        req = Submit(engine={"pipeline": m})
        args = Engine.command(
            e,
            dict(request=req.model_dump(), effective=e.prepare(req)),
            Path("file"),
            Path("/work"),
        )
        assert args[args.index("--mode") + 1] == m
        assert {"qwen": "--qwen-model-id", "transformers": "--hf-model-id"}.get(
            m, "--model"
        ) in args


def test_parallel_and_expiry(client, env):
    c, e = env
    rt = client.app.state.runtime
    rt.limits["cpu"] = 2
    a, b = [submit(client, dict(client_id="slow")) for _ in range(2)]
    for t in [a, b]:
        wait(client, t, ["running"])
    assert client.get(API + "/status").json()["active"]["cpu"] == 2
    pending = submit(client)
    assert client.get(url + "/" + pending["id"]).json()["status"] == "queued"
    client.post(url + "/" + a["id"] + "/cancel")
    assert wait(client, pending)["status"] == "succeeded"
    assert client.get(url + "/" + b["id"]).json()["status"] == "running"
    client.post(url + "/" + b["id"] + "/cancel")
    wait(client, b)
    t = rt.db.get(pending["id"])
    from datetime import datetime, timedelta, timezone

    rt.db.set(
        t,
        "succeeded",
        "completed",
        ended_at=(datetime.now(timezone.utc) - timedelta(days=31)).isoformat(),
    )
    rt.sweep()
    assert not rt.db.get(t["id"])["artifacts"]
    assert not rt.input_available(t)


def test_config_and_timeout(client, env):
    c, e = env
    c.execution.task_timeout_seconds = 1
    t = wait(client, submit(client, dict(client_id="slow")))
    assert t["error"] == "timeout"
    assert client.post(url + "/" + t["id"] + "/cancel").status_code == 409
    assert (
        upload(
            client,
            {
                "engine": {
                    "pipeline": "qwen",
                    "qwen_segmenter": "none",
                    "qwen_vad_threshold": 0.4,
                },
            },
        ).status_code
        == 422
    )
    assert (
        upload(
            client,
            {
                "engine": {
                    "scene_detection_method": "auditok",
                    "scene_clustering_threshold": 0.4,
                },
            },
        ).status_code
        == 422
    )
    assert (
        upload(
            client,
            {
                "translation": {"enabled": True, "provider": "demo", "model": "denied"},
            },
        ).status_code
        == 422
    )


def test_access_flow(env):
    cfg, engine = env
    auth = API + "/auth/"
    pw = {"password": "test password"}

    def bearer(key):
        return {"Authorization": "Bearer " + key}

    with TestClient(create_app(cfg, engine)) as c:
        assert c.get(url).status_code == 200
        assert (
            c.post(
                auth + "enable", json=pw, headers={"Origin": "https://other.invalid"}
            ).status_code
            == 403
        )
        assert c.post(auth + "enable", json={"password": " "}).status_code == 422
        assert c.post(auth + "enable", json=pw).json() == {"changed": True}
        key = c.post(auth + "reveal")
        assert "no-store" in key.headers["cache-control"]
        old = key.json()["api_key"]
        assert old not in c.get(auth + "status").text
        assert c.get(url, headers=bearer("wrong")).status_code == 401
        assert c.post(auth + "rotate", json={"password": "bad"}).status_code == 403
        assert c.post(auth + "rotate", json=pw).status_code == 200
        assert c.get(url, headers=bearer(old)).status_code == 401
        new = c.post(auth + "reveal").json()["api_key"]
        assert (
            c.post(
                auth + "password", json=dict(**pw, new_password="changed")
            ).status_code
            == 200
        )
        assert c.get(url, headers=bearer(new)).status_code == 200
        cookie = c.cookies.get("wj_session")
    with TestClient(create_app(cfg, engine)) as c:
        assert c.get(url, headers={"cookie": "wj_session=" + cookie}).status_code == 401
        assert c.get(url, headers=bearer(new)).status_code == 200
        assert c.post(auth + "reveal", headers=bearer(new)).status_code == 403
        assert c.post(auth + "login", json=pw).status_code == 403
        pw["password"] = "changed"
        assert c.post(auth + "login", json=pw).status_code == 200
        assert c.post(auth + "reveal").json()["api_key"] == new
        assert c.post(auth + "logout").status_code == 200
        assert c.get(url).status_code == 401
        assert c.post(auth + "login", json=pw).status_code == 200
        assert c.post(auth + "disable", json=pw).status_code == 200
        assert c.get(url).status_code == 200
        assert c.post(auth + "enable", json=pw).status_code == 200
        assert c.get(url, headers=bearer(new)).status_code == 401


def test_search_and_sort(client):
    for priority in [2, 7, 3]:
        assert (
            upload(
                client, dict(client_id=f"job_{priority}", priority=priority)
            ).status_code
            == 202
        )
    result = client.get(url + "?search=FILE.wav&limit=1&sort=priority&offset=1").json()
    assert result["total"] == 3 and result["items"][0]["priority"] == 3
    assert client.get(url + "?search=JOB_7").json()["total"] == 1
    assert client.get(url + "?search=%25").json()["total"] == 0
    assert (
        client.get(url + "?sort=priority&descending=false").json()["items"][0][
            "priority"
        ]
        == 2
    )
    assert client.get(url + "?sort=unknown").status_code == 422


admin = API + "/admin/settings"
auth = API + "/auth/"


def test_admin_permissions(client):
    initial = client.get(admin).json()
    assert client.put(admin, json=initial).status_code == 200
    assert (
        client.post(auth + "enable", json={"password": "admin-password"}).status_code
        == 200
    )
    token = client.post(auth + "reveal").json()["api_key"]
    headers = {"Authorization": "Bearer " + token}
    config = client.get(admin).json()
    assert client.get(admin, headers=headers).status_code == 403
    assert client.put(admin, json=config, headers=headers).status_code == 403
    assert client.post(auth + "reveal", headers=headers).status_code == 403
    assert client.put(admin, json=config).status_code == 200
    client.post(auth + "logout")
    assert client.get(admin).status_code == 401
    assert client.put(admin, json=config).status_code == 401
    assert client.get(admin, headers=headers).status_code == 403
    assert client.put(admin, json=config, headers=headers).status_code == 403
    assert client.get(API + "/capabilities", headers=headers).status_code == 200
    assert not client.get(API + "/capabilities", headers=headers).json()[
        "local_translation"
    ]
    assert (
        client.post(
            API + "/admin/translation/models",
            headers=headers,
            json={"type": "llama_cpp", "provider": "test"},
        ).status_code
        == 403
    )
    assert upload(client, {}, headers=headers).status_code == 202
    assert client.get(API + "/settings", headers=headers).status_code == 404


def test_saved_settings(env):
    cfg, engine = env
    clean = cfg.model_copy(deep=True)
    with TestClient(create_app(cfg, engine)) as c:
        form = c.get(admin).json()
        assert form["translation"]["providers"]["demo"]["has_key"]
        assert "key_env" not in form["translation"]["providers"]["demo"]
        form["execution"].update(
            max_cpu_tasks=3, cpu_threads_per_task=2, max_translation_tasks=4
        )
        form["storage"]["max_upload_mb"] = 2
        form["defaults"].update(model="small", output_format="both")
        form["defaults"]["balanced"]["vad_threshold"] = 0.3
        form["retention"]["history_days"] = 120
        tr = form["translation"]
        tr["providers"]["cloud"] = dict(
            type="gpt",
            enabled=True,
            models=["first", "second"],
            api_key="new-private-value",
        )
        tr["providers"]["cloud"]["default_model"] = "second"
        tr.update(default_provider="cloud", tone="contextual")
        response = c.put(admin, json=form)
        assert response.status_code == 200, response.text
        assert c.put(admin, json=form).status_code == 409
        assert "new-private-value" not in response.text
        assert "hidden" not in response.text
        assert "new-private-value" not in c.get(API + "/capabilities").text
        assert c.get(API + "/status").json()["limits"] == dict(
            cpu=3, cuda=1, translation=4
        )
        assert c.get(API + "/capabilities").json()["max_upload_mb"] == 2
        t = submit(c)
        assert t["effective"]["model"] == "small" and t["effective"]["threads"] == 2
        assert t["effective"]["options"]["vad_threshold"] == 0.3
        assert t["request"]["output"]["format"] == "both"
        assert not t["request"]["translation"]["enabled"]
        q = Submit(translation={"enabled": True})
        engine.prepare(q)
        assert (q.translation.provider, q.translation.model, q.translation.tone) == (
            "cloud",
            "second",
            "contextual",
        )
        assert wait(c, t)["status"] == "succeeded"
    from backend.engine import key

    with TestClient(create_app(clean, Fake(clean))) as c:
        assert c.get(admin).json() == response.json()
        assert c.get(API + "/status").json()["limits"]["cpu"] == 3
        assert key(clean.translation.providers["cloud"]) == "new-private-value"
        assert key(clean.translation.providers["demo"]) == "hidden"
        private = clean.storage.data_dir / "database" / "settings.json"
        assert private.stat().st_mode & 0o077 == 0
        assert "hidden" not in private.read_text()
        f = c.get(admin).json()
        f["translation"]["providers"]["demo"]["endpoint"] = "http://localhost:2222"
        assert c.put(admin, json=f).status_code == 200
        assert not key(clean.translation.providers["demo"])
        assert key(clean.translation.providers["cloud"]) == "new-private-value"


def test_settings_validation(client):
    original = client.get(admin).json()
    for group, field, value in [
        ("translation", "default_target", "japanese"),
        ("translation", "default_source", "chinese"),
        ("translation", "max_batch_size", 101),
        ("translation", "temperature", -1),
        ("execution", "max_cpu_tasks", 0),
        ("execution", "device", "cuda"),
        ("defaults", "pipeline", "unknown"),
        ("defaults", "model", "unknown"),
        ("defaults", "balanced", {"vad_threshold": 2}),
        ("storage", "data_dir", "/tmp"),
        ("translation", "default_provider", "unknown"),
        (
            "translation",
            "providers",
            {
                "x": {
                    "type": "gpt",
                    "models": ["gpt"],
                    "key_env": "SECRET",
                    "enabled": True,
                }
            },
        ),
        (
            "translation",
            "providers",
            {
                "x": {
                    "type": "custom",
                    "models": ["a"],
                    "endpoint": "file:///tmp",
                    "enabled": True,
                }
            },
        ),
    ]:
        form = client.get(admin).json()
        form[group][field] = value
        assert client.put(admin, json=form).status_code == 422
        assert client.get(admin).json() == original


@pytest.mark.parametrize(
    "field,limit",
    [
        ("uploads_days", 90),
        ("artifacts_days", 90),
        ("logs_days", 90),
        ("failed_temp_hours", 2160),
    ],
)
def test_history_covers_files(client, field, limit):
    form = client.get(admin).json()
    form["retention"][field] = limit + 1
    response = client.put(admin, json=form)
    assert response.status_code == 422
    assert "至少需保留 91 天" in response.text
    assert client.get(admin).json()["revision"] == form["revision"]
    form["retention"][field] = limit
    assert client.put(admin, json=form).status_code == 200


def test_live_concurrency(client):
    first = submit(client, {"client_id": "slow"})
    wait(client, first, ["running"])
    second = submit(client, {"client_id": "slow"})
    before = client.get(admin).json()
    before["execution"].update(max_cpu_tasks=2, cpu_threads_per_task=1)
    saved = client.put(admin, json=before).json()
    running = wait(client, second, ["running"])
    assert running["effective"]["threads"] == 4
    saved["execution"]["max_cpu_tasks"] = 1
    assert client.put(admin, json=saved).status_code == 200
    last = submit(client)
    assert last["effective"]["threads"] == 1
    assert client.get(API + "/status").json()["active"]["cpu"] == 2
    client.post(url + "/" + first["id"] + "/cancel")
    wait(client, first)
    time.sleep(0.4)
    assert client.get(url + "/" + last["id"]).json()["status"] == "queued"
    client.post(url + "/" + second["id"] + "/cancel")
    assert wait(client, last)["status"] == "succeeded"


def test_failed_save(client, monkeypatch):
    state = client.get(admin).json()
    saved = client.put(admin, json=state).json()

    def unavailable(*args):
        raise OSError("no space")

    monkeypatch.setattr("backend.admin.os.replace", unavailable)
    state = client.get(admin).json()
    state["storage"]["max_upload_mb"] = 22
    assert client.put(admin, json=state).status_code == 503
    assert client.get(admin).json() == saved
    path = client.app.state.settings.path
    assert json.loads(path.read_text())["storage"] == saved["storage"]


translate = API + "/translate"
subtitles = (
    b"1\n00:00:01,000 --> 00:00:02,000\nOne\n\n2\n00:00:03,000 --> 00:00:04,000\nTwo\n"
)


def translate_file(c, data=subtitles, name="example.srt", options=None, **kwargs):
    return c.post(
        translate,
        files={"file": (name, data)},
        data={
            "request": json.dumps(
                options
                if options is not None
                else {"translation": {"provider": "demo"}}
            )
        },
        **kwargs,
    )


def test_direct(client, env):
    assert client.post(url).status_code == 405
    spec = client.get("/openapi.json").json()
    assert "post" not in spec["paths"][url]
    assert set(client.get(API + "/capabilities").json()["task_types"]) == {
        "transcribe",
        "translate",
    }
    assert submit(client)["request"]["engine"]["direct_to_english"] is False
    for bad in ["true", 1, 0, None]:
        assert upload(client, {"engine": {"direct_to_english": bad}}).status_code == 422
    for extra in [
        {"engine": {"pipeline": "qwen", "direct_to_english": True}},
        {
            "engine": {"direct_to_english": True},
            "translation": {"enabled": True, "provider": "demo"},
        },
        {"task_type": "translate"},
    ]:
        assert upload(client, extra).status_code == 422
    t = wait(client, submit(client, {"engine": {"direct_to_english": True}}))
    assert t["task_type"] == "transcribe" and t["artifacts"][0]["language"] == "en"
    args = Engine.command(env[1], t, Path("source.wav"), Path("work"))
    assert (
        args[args.index("--subs-language") + 1] == "direct-to-english"
        and "--direct-to-english" not in args
    )


def test_subtitles(client, env):
    env[0].translation.default_provider = "demo"
    vtt = b"WEBVTT\n\nNOTE a\ncomment\n\nline1\n00:01.000 --> 00:02.000 align:start\nOne\n\n00:03.000 --> 00:04.000\nTwo\n"
    result = translate_file(
        client, vtt, "demo.vtt", {"language": "english", "output": {"format": "both"}}
    )
    assert result.status_code == 202, result.text
    t = result.json()
    assert t["task_type"] == "translate" and t["source_task_id"] is None
    assert t["effective"]["language"] == "english"
    assert client.app.state.runtime.upload(t).read_bytes().strip() == subtitles.strip()
    t = wait(client, t)
    assert t["translation_retry"] and t["warnings"] == ["translation_incomplete"]
    assert client.post(url + "/" + t["id"] + "/retry").status_code == 202
    t = wait(client, t)
    assert t["status"] == "succeeded" and t["attempt"] == 2
    assert [a["name"] for a in t["artifacts"]] == [
        "translation.zh.srt",
        "translation.zh.vtt",
    ]
    assert not t["can_translate"]
    for data, name in [
        (b"invalid", "demo.srt"),
        (vtt, "demo.txt"),
        (b"\xff", "demo.srt"),
        (subtitles, "demo.vtt"),
        (b"", "demo.srt"),
    ]:
        assert translate_file(client, data, name).status_code == 422
    for opts in [
        {"language": "chinese"},
        {"translation": {"enabled": True}},
        {"engine": {}},
        {"translation": {"provider": "bad"}},
    ]:
        assert translate_file(client, options=opts).status_code == 422


def test_append(client, env):
    env[0].translation.default_provider = "demo"
    src = wait(
        client,
        submit(
            client, {"engine": {"direct_to_english": True}, "output": {"format": "vtt"}}
        ),
    )
    assert src["can_translate"]
    link = url + "/" + src["id"]
    h = {"Idempotency-Key": "again"}
    resp = client.post(link + "/translate", headers=h)
    assert resp.status_code == 202, resp.text
    t = resp.json()
    assert t["source_task_id"] == src["id"] and t["effective"]["language"] == "english"
    assert (
        client.post(link + "/translate", headers=h, json={"priority": 1}).status_code
        == 409
    )
    assert client.get(link).json()["status"] == "succeeded"
    assert client.delete(link).status_code == 200
    assert client.post(link + "/translate", headers=h).json()["id"] == t["id"]
    assert client.post(link + "/translate").status_code == 404
    assert wait(client, t)["translation_retry"]
    assert client.post(url + "/" + t["id"] + "/retry").status_code == 202
    assert wait(client, t)["status"] == "succeeded"
    assert client.post(url + "/" + t["id"] + "/translate").status_code == 409


def test_shared_queue(client):
    rt = client.app.state.runtime
    rt.limits["translation"] = 0
    h = {"Idempotency-Key": "subtitles"}
    t = translate_file(client, headers=h).json()
    assert translate_file(client, headers=h).json()["id"] == t["id"]
    assert upload(client, {}, headers=h).status_code == 409
    combo = submit(client, {"translation": {"enabled": True, "provider": "demo"}})
    for _ in range(100):
        info = client.get(url + "/" + combo["id"]).json()
        if info["stage"] == "waiting_translation":
            break
        time.sleep(0.05)
    assert info["status"] == "queued" and info["started_at"]
    assert info["progress"]["transcription"]["percent"] == 100
    assert info["progress"]["translation"]["percent"] is None
    a = submit(client, {"client_id": "slow"})
    wait(client, a, ["running"])
    b = submit(client)
    report = client.get(API + "/status").json()
    assert report["by_type"] == {"transcribe": 3, "translate": 1}
    assert report["waiting"] == {"cpu": 1, "translation": 2}
    assert report["counts"] == {"running": 1, "queued": 3}
    assert client.get(url + "?task_type=translate&status=queued").json()["total"] == 1
    assert client.get(url + "?task_type=transcribe&status=queued").json()["total"] == 2
    rt.limits["translation"] = 1
    assert wait(client, t)["status"] == "failed"
    assert client.get(url + "/" + a["id"]).json()["status"] == "running"
    assert client.post(url + "/" + b["id"] + "/cancel").status_code == 200
    client.post(url + "/" + a["id"] + "/cancel")
    assert wait(client, combo)["started_at"] == info["started_at"]


def test_translation_defaults_and_languages(client, env):
    rt = client.app.state.runtime
    rt.limits["translation"] = 0
    form = client.get(admin).json()
    tr = form["translation"]
    tr.update(
        default_provider="demo",
        default_source="chinese",
        default_target="french",
        scene_threshold=25,
        max_batch_size=12,
        temperature=0.7,
        top_p=0.8,
    )
    tr["providers"]["demo"].update(rate_limit=17, max_retries=2)
    assert client.put(admin, json=form).status_code == 200
    rt.limits["translation"] = 0
    caps = client.get(API + "/capabilities").json()
    assert (
        len(caps["translation_targets"]) == 9
        and "chinese" in caps["translation_sources"]
    )
    assert "providers" not in caps["translation_defaults"]
    t = translate_file(
        client,
        options={
            "translation": {
                "movie_title": "Movie",
                "names": "Alice\nBob",
                "plot": "Story",
                "temperature": 0,
                "top_p": 0,
            }
        },
    ).json()
    assert t["effective"]["language"] == "chinese"
    q = t["request"]["translation"]
    assert (
        q["target"] == "french"
        and q["scene_threshold"] == 25
        and q["max_batch_size"] == 12
    )
    assert q["temperature"] == q["top_p"] == 0
    params = rt.translation_params(q, env[0].translation.providers["demo"], "chinese")
    assert (
        params["target_lang"] == "french"
        and params["max_retries"] == 2
        and params["rate_limit"] == 17
    )
    assert (
        "Alice\nBob" in params["extra_context"] and "Story" in params["extra_context"]
    )
    form = client.get(admin).json()
    form["translation"].update(default_target="korean", max_batch_size=15)
    assert client.put(admin, json=form).status_code == 200
    rt.limits["translation"] = 0
    assert client.get(url + "/" + t["id"]).json()["request"]["translation"] == q
    for field, value in [
        ("target", "japanese"),
        ("target", "chinese"),
        ("max_retries", 2),
        ("rate_limit", 5),
        ("temperature", 2.1),
        ("top_p", -1),
        ("scene_threshold", 301),
        ("max_batch_size", 0),
        ("names", "x" * 4097),
    ]:
        assert (
            translate_file(client, options={"translation": {field: value}}).status_code
            == 422
        )
    assert (
        translate_file(client, options={}).json()["request"]["translation"]["target"]
        == "korean"
    )


def test_multilingual_append_and_combined(client, env):
    env[0].translation.default_provider = "demo"
    t = wait(
        client,
        submit(
            client,
            {
                "engine": {"language": "chinese", "model": "small"},
                "translation": {"enabled": True, "target": "spanish"},
            },
        ),
    )
    assert t["can_translate"]
    assert [a["name"] for a in t["artifacts"]] == [
        "original.zh.srt",
        "translation.es.srt",
    ]
    link = url + "/" + t["id"] + "/translate"
    assert (
        client.post(link, json={"translation": {"target": "chinese"}}).status_code
        == 422
    )
    for target, code in [("korean", "ko"), ("portuguese", "pt")]:
        r = client.post(link, json={"translation": {"target": target}})
        assert r.status_code == 202, r.text
        child = wait(client, r.json())
        assert child["effective"]["language"] == "chinese"
        assert child["artifacts"][0]["language"] == code


def test_translation_probe(client):
    path = API + "/admin/translation/test"
    assert (
        client.post(path, json={"provider": "demo", "model": "other"}).status_code
        == 422
    )
    assert client.post(path, json={"provider": "demo"}).json() == {
        "success": True,
        "model": "A",
    }
    assert client.get(url).json()["total"] == 0
    client.post(auth + "enable", json={"password": "admin-password"})
    token = client.post(API + "/auth/reveal", json={}).json()["api_key"]
    assert (
        client.post(
            path,
            json={"provider": "demo"},
            headers={"Authorization": "Bearer " + token},
        ).status_code
        == 403
    )


@pytest.mark.parametrize(
    "target,code",
    [
        ("english", "en"),
        ("chinese", "zh"),
        ("indonesian", "id"),
        ("portuguese", "pt"),
        ("spanish", "es"),
        ("french", "fr"),
        ("italian", "it"),
        ("thai", "th"),
        ("korean", "ko"),
    ],
)
def test_translation_artifact_language(client, env, target, code):
    env[0].translation.providers["demo"].models = ["sample"]
    env[0].translation.providers["demo"].default_model = "sample"
    response = translate_file(
        client, options={"translation": {"provider": "demo", "target": target}}
    )
    assert response.status_code == 202
    task = wait(client, response.json())
    assert task["status"] == "succeeded"
    (artifact,) = task["artifacts"]
    assert artifact["language"] == code
    assert artifact["name"] == f"translation.{code}.srt"


def test_server_owned_defaults(client):
    rt = client.app.state.runtime
    form = client.get(admin).json()
    tr = form["translation"]
    assert "enabled" not in tr and "default_model" not in tr
    tr.update(default_provider=None, providers={})
    saved = client.put(admin, json=form).json()
    upload = {"file": ("test.srt", subtitles)}
    assert client.post(translate, files=upload).status_code == 422
    saved["translation"]["providers"] = {
        "primary": dict(type="deepseek", enabled=True, api_key="internal-secret"),
        "other": dict(
            type="custom",
            endpoint="http://localhost:9900/v1",
            enabled=True,
            models=["one", "two"],
            default_model="two",
        ),
    }
    res = client.put(admin, json=saved)
    assert res.status_code == 200 and "internal-secret" not in res.text
    rt.limits["translation"] = 0
    caps = client.get(API + "/capabilities").json()
    assert len(caps["translation_presets"]) == 10
    model = caps["translation_presets"]["deepseek"]["default_model"]
    assert caps["providers"]["primary"]["models"] == [model]
    assert caps["translation_defaults"]["default_provider"] == "primary"
    minimal = client.post(translate, files=upload)
    assert minimal.status_code == 202
    assert minimal.json()["request"]["translation"]["model"] == model
    for overrides, expected in [
        ({}, model),
        ({"provider": "other"}, "two"),
        ({"provider": "other", "model": "one"}, "one"),
    ]:
        q = Submit(translation={"enabled": True, **overrides})
        rt.engine.prepare(q)
        assert q.translation.model == expected
    assert (
        translate_file(
            client, options={"translation": {"model": "unknown"}}
        ).status_code
        == 422
    )


def test_admin_model_discovery(client, monkeypatch):
    captured = []

    def stub(*args):
        captured.append(args)
        return ["new"]

    monkeypatch.setattr("backend.admin.list_models", stub)
    path = API + "/admin/translation/models"
    opts = dict(provider="demo", type="custom", endpoint="http://localhost:9999")
    before = client.get(admin).json()
    assert client.post(path, json=opts).json() == {"models": ["new"]}
    assert captured[-1][-1] == "hidden"
    assert (
        client.post(path, json=opts | {"endpoint": "http://localhost:9998"}).status_code
        == 200
    )
    assert captured[-1][-1] == ""
    assert client.get(admin).json() == before
    client.post(auth + "enable", json={"password": "admin-password"})
    token = client.post(auth + "reveal", json={}).json()["api_key"]
    assert (
        client.post(
            path, json=opts, headers={"Authorization": "Bearer " + token}
        ).status_code
        == 403
    )
    assert len(captured) == 2


def test_only_model_override(client):
    form = client.get(admin).json()
    form["translation"]["providers"]["demo"]["models"].append("alternate")
    assert client.put(admin, json=form).status_code == 200
    q = Submit(translation={"enabled": True, "model": "alternate"})
    client.app.state.runtime.engine.prepare(q)
    assert q.translation.provider == "demo" and q.translation.model == "alternate"


@pytest.mark.parametrize("enabled", [False, True])
def test_saved_translation_policy(enabled):
    from backend.schema import TranslationConfig

    cfg = TranslationConfig.model_validate(
        dict(
            enabled=enabled,
            default_provider="cloud",
            default_model="second",
            providers={
                "cloud": dict(type="gpt", enabled=True, models=["first", "second"])
            },
        )
    )
    assert cfg.providers["cloud"].enabled is enabled
    assert cfg.providers["cloud"].default_model == "second"
    assert cfg.default_provider == ("cloud" if enabled else None)


def test_queued_translation_uses_current_limits(client, monkeypatch):
    rt = client.app.state.runtime
    p = rt.cfg.translation.providers["demo"]
    p.models = ["sample", "A", "remove"]
    p.default_model = "sample"
    rt.limits["translation"] = 0
    t = translate_file(client, options={}).json()
    seen = []
    original = rt.translation_params

    def capture(*args):
        params = original(*args)
        seen.append((params["model"], params["rate_limit"], params["max_retries"]))
        return params

    monkeypatch.setattr(rt, "translation_params", capture)
    form = client.get(admin).json()
    tr = form["translation"]
    tr["providers"]["demo"].update(
        models=["A", "new", "sample"],
        default_model="A",
        max_retries=6,
        rate_limit=42,
        api_key="hidden",
    )
    tr["providers"]["second"] = dict(
        type="custom", enabled=True, endpoint="http://localhost:9998", models=["other"]
    )
    tr["default_provider"] = "second"
    assert client.put(admin, json=form).status_code == 200
    assert wait(client, t)["status"] == "succeeded"
    assert seen == [("sample", 42, 6)]


@pytest.mark.parametrize(
    "change", ["disabled", "removed", "endpoint", "type", "model", "credentials"]
)
def test_queued_translation_checks_destination(client, change):
    rt = client.app.state.runtime
    rt.limits["translation"] = 0
    t = translate_file(client).json()
    services = rt.cfg.translation.providers
    p = services["demo"]
    if change == "disabled":
        p.enabled = False
    elif change == "removed":
        del services["demo"]
    elif change == "endpoint":
        p.endpoint = "http://localhost:9998"
    elif change == "type":
        p.type = "ollama"
    elif change == "model":
        p.models = ["new"]
        p.default_model = "new"
    else:
        p.key_env = "ABSENT_TEST_TOKEN"
    rt.limits["translation"] = 1
    assert wait(client, t)["error"] == "translation_config_changed"


@pytest.mark.parametrize("changed", [False, True])
def test_legacy_translation_destination(client, monkeypatch, changed):
    import hashlib

    rt = client.app.state.runtime
    rt.limits["translation"] = 0
    p = rt.cfg.translation.providers["demo"]
    p.models = ["sample"]
    p.default_model = "sample"

    # Simulate a task persisted before 0.5.1.
    def old_ref(provider):
        raw = provider.model_dump_json(exclude={"default_model", "local"})
        return hashlib.sha256(raw.encode()).hexdigest()

    with monkeypatch.context() as patch:
        patch.setattr("backend.engine.provider_ref", old_ref)
        task = translate_file(client).json()
    if changed:
        p.endpoint = "http://localhost:9998"
    rt.limits["translation"] = 1
    result = wait(client, task)
    if changed:
        assert result["error"] == "translation_config_changed"
    else:
        assert result["status"] == "succeeded"


def test_live_scene_progress(client):
    task = submit(client, dict(client_id="scenes"))
    link = url + "/" + task["id"]
    for _ in range(80):
        info = client.get(link).json()
        p = info["progress"]
        if p["percent"] == 50:
            break
        time.sleep(0.05)
    assert p["transcription"]["current_scene"] == 3 and p["percent"] == 50
    assert p["elapsed_seconds"] >= 1 and p["eta_seconds"] is None
    assert client.get(url).json()["items"][0]["progress"]["percent"] == 50
    assert client.post(link + "/cancel").status_code == 200
    assert wait(client, task)["progress"]["transcription"]["percent"] == 50


def test_weighted_progress(tmp_path):
    import asyncio
    from unittest.mock import Mock

    from backend.progress import Reporter, initial

    root = tmp_path / "temp" / "engine"
    root.mkdir(parents=True)
    for i, n in enumerate([2, 6, 2]):
        with wave.open(str(root / f"file_scene_{i:04}.wav"), "wb") as audio:
            audio.setparams((1, 2, 8000, 0, "NONE", ""))
            audio.writeframes(bytes(16000 * n))
    t = dict(
        task_type="transcribe",
        request={"translation": {"enabled": False}},
        stage="transcribing",
        status="running",
    )
    t["progress"] = initial(t, "queued")
    db = Mock()

    async def run():
        reporter = Reporter(db, t, tmp_path, None)
        await reporter.line("Transcribing: [--] 1/3 [33%]")
        reporter.start -= 8
        await reporter.line("Transcribing: [=-] 2/3 [66%]")
        assert t["progress"]["eta_seconds"] == 32
        assert t["progress"]["task_eta_seconds"] == 32
        assert t["progress"]["estimated_completion_at"]
        await reporter.line("Transcribing: [==] 3/3 [100%]")
        await reporter.line("Transcribing: [==] 4/3 [100%]")
        reporter.close()

    asyncio.run(run())
    part = t["progress"]["transcription"]
    assert (
        part["processed_seconds"] == 8
        and part["total_seconds"] == 10
        and part["percent"] == 80
    )
    db.save_progress.assert_called_once()


def test_batch_events_are_not_success_counts(capsys):
    from types import SimpleNamespace as Row

    from backend.translation_policy import batch_counter

    report = batch_counter("marker", 3)
    batch = Row(originals=[Row(number=1), Row(number=2)], translated=[])
    report(None, batch)
    batch.translated = [
        Row(number=1, text="ok"),
        Row(number=2, text=" "),
        Row(number=9, text="other"),
    ]
    report(None, batch)
    report(None, batch)
    assert capsys.readouterr().out.split() == [
        "marker",
        "0/3",
        "marker",
        "1/3",
        "marker",
        "1/3",
    ]


def test_eta_expires_between_samples():
    from datetime import datetime, timedelta, timezone

    from backend.progress import snapshot

    t = dict(
        started_at=(datetime.now(timezone.utc) - timedelta(seconds=90)).isoformat(),
        progress=dict(elapsed_seconds=30, eta_seconds=20),
    )
    assert snapshot(t)["progress"]["eta_seconds"] is None
    assert t["progress"]["elapsed_seconds"] >= 90


def test_tags_lifecycle(client):
    header = {"Idempotency-Key": "tagged"}
    opts = {"tags": ["  片单 A ", "片单 A", "fav"]}
    src = upload(client, opts, headers=header).json()
    assert src["tags"] == ["片单 A", "fav"] and "tags" not in src["request"]
    link = url + "/" + src["id"]
    assert wait(client, src)["tags"] == src["tags"]
    assert (
        client.put(link + "/tags", json={"tags": ["片单 A", "NEW"]}).status_code == 200
    )
    assert (
        client.put(
            link + "/tags", json={"tags": [], "expected_tags": src["tags"]}
        ).status_code
        == 409
    )
    assert upload(client, opts, headers=header).json()["tags"] == ["片单 A", "NEW"]
    assert upload(client, {"tags": ["other"]}, headers=header).status_code == 409
    inherited = client.post(link + "/translate").json()
    assert inherited["tags"] == ["片单 A", "NEW"]
    assert client.post(link + "/translate", json={"tags": []}).json()["tags"] == []
    assert client.post(link + "/translate", json={"tags": ["solo"]}).json()["tags"] == [
        "solo"
    ]
    assert translate_file(client, options={"tags": ["solo"]}).json()["tags"] == ["solo"]
    assert client.get(API + "/tags").json()["untagged"] == 1
    assert (
        client.get(
            url, params={"tag": "片单 A", "task_type": "translate", "search": "new"}
        ).json()["total"]
        == 1
    )
    assert client.get(url, params={"tag": "片单"}).json()["total"] == 0
    assert client.get(url, params={"tag": ""}).json()["total"] == 1
    assert client.put(link + "/tags", json={"tags": []}).status_code == 200
    assert client.get(link).json()["tags"] == []
    assert client.delete(link).status_code == 200
    assert (
        client.get(url, params={"tag": "NEW"}).json()["items"][0]["id"]
        == inherited["id"]
    )
    assert client.put(link + "/tags", json={"tags": []}).status_code == 404


def test_live_tag_edit(client):
    t = submit(client, {"client_id": "scenes"})
    wait(client, t, ["running"])
    link = url + "/" + t["id"]
    assert client.put(link + "/tags", json={"tags": ["保留"]}).status_code == 200
    assert wait(client, t)["tags"] == ["保留"]
    assert client.get(API + "/tags").json() == {
        "untagged": 0,
        "items": [{"name": "保留", "count": 1}],
    }
    assert client.delete(link).status_code == 200
    assert client.get(API + "/tags").json()["items"] == []


def test_tag_validation(client):
    t = submit(client)
    path = url + "/" + t["id"] + "/tags"
    for tags in (
        "a",
        None,
        [3],
        ["   "],
        ["a,b"],
        ["a，b"],
        ["x" * 65],
        ["a\nb"],
        [str(i) for i in range(33)],
    ):
        assert client.put(path, json={"tags": tags}).status_code == 422
        assert upload(client, {"tags": tags}).status_code == 422


def test_legacy_tags_and_api_key(client):
    t = wait(client, submit(client))
    link = url + "/" + t["id"]
    db = client.app.state.runtime.db
    with db.db.begin() as c:
        c.exec_driver_sql(
            "UPDATE tasks SET body=json_remove(body,'$.tags') WHERE id=?", (t["id"],)
        )
    assert client.get(link).json()["tags"] == []
    assert client.get(url + "?tag=").json()["items"][0]["tags"] == []
    assert client.get(API + "/tags").json() == {"untagged": 1, "items": []}
    client.post(auth + "enable", json={"password": "admin-password"})
    token = client.post(auth + "reveal").json()["api_key"]
    client.post(auth + "logout")
    assert client.get(API + "/tags").status_code == 401
    assert client.put(link + "/tags", json={"tags": []}).status_code == 401
    headers = {"Authorization": "Bearer " + token}
    assert (
        client.put(link + "/tags", json={"tags": ["API"]}, headers=headers).status_code
        == 200
    )
    assert client.get(API + "/tags", headers=headers).json()["items"] == [
        {"name": "API", "count": 1}
    ]


def test_retry_retains_updated_tags(client):
    t = wait(client, translate_file(client, options={"tags": ["original"]}).json())
    link = url + "/" + t["id"]
    assert t["status"] == "failed"
    assert client.put(link + "/tags", json={"tags": ["updated"]}).status_code == 200
    assert client.post(link + "/retry").json()["tags"] == ["updated"]
    assert wait(client, t)["tags"] == ["updated"]


def test_eta_pace_changes_smoothly():
    from backend.eta import Pace

    pace = Pace()
    assert pace.remaining(4, 4, 100) is None
    for done in range(10, 61, 10):
        assert pace.remaining(done, done, 100) == 100 - done
    assert pace.remaining(75, 60, 100) is None
    assert 30 < pace.remaining(100, 70, 100) < 120
    assert pace.remaining(150, 100, 100) is None


def test_eta_combined_and_missing_history():
    from copy import deepcopy

    from backend.eta import forecast

    t = dict(
        effective=dict(media_seconds=100, model="small"),
        request=dict(translation=dict(model="demo", target="french")),
        progress=dict(
            transcription=dict(peak_parallel=2, total_seconds=80),
            translation=dict(total_lines=20),
        ),
    )
    spans = dict(starting=5, transcribing=40, validating=1, translating=8, finalizing=2)
    other = deepcopy(t)
    other["progress"]["transcription"]["peak_parallel"] = 1
    history = [(other, dict(spans, transcribing=90)), (t, spans)]
    plan = forecast(t, history, False, 2, 1)
    assert plan.total() == 56
    assert plan.total(10) == 21
    assert plan.cleanup() == 11
    assert forecast(t, history, True, 1, 1).total() == 10
    assert forecast(t, [], False, 2, 1).total(10) is None
    old = deepcopy(t)
    del old["effective"]["media_seconds"]
    plan = forecast(t, [(old, spans)], False, 2, 1)
    assert plan.total() is None
    assert plan.scenes(40) == 26
    assert plan.total(10) == 16
    old["request"]["translation"]["model"] = "different"
    assert forecast(t, [(old, spans)], False, 2, 1).total(10) is None
    old["effective"]["model"] = "different"
    assert forecast(t, [(old, spans)], False, 2, 1).scenes(40) is None


def test_eta_expiry_and_status():
    from datetime import datetime, timedelta, timezone

    from backend.progress import predict, snapshot

    t = dict(status="running", progress=dict(elapsed_seconds=0))
    predict(t, 20)
    p = t["progress"]
    end = p["estimated_completion_at"]
    assert datetime.fromisoformat(end).tzinfo == timezone.utc
    t["started_at"] = (datetime.now(timezone.utc) - timedelta(seconds=8)).isoformat()
    snapshot(t)
    assert 11 <= p["task_eta_seconds"] <= 12
    assert end == p["estimated_completion_at"]
    t["started_at"] = (datetime.now(timezone.utc) - timedelta(seconds=40)).isoformat()
    snapshot(t)
    assert p["task_eta_seconds"] is p["estimated_completion_at"] is None
    predict(t, 10**15)
    assert p["task_eta_seconds"] is None
    for status in ("queued", "canceling", "failed", "succeeded"):
        t["status"] = "running"
        predict(t, 60)
        t["status"] = status
        snapshot(t)
        assert p["task_eta_seconds"] is p["estimated_completion_at"] is None


def test_eta_history_and_api(client):
    first = wait(client, submit(client))
    assert first["effective"]["media_seconds"] == 2
    assert first["progress"]["transcription"]["subtitle_lines"] == 2
    assert first["progress"]["transcription"]["peak_parallel"] == 1
    db = client.app.state.runtime.db
    # Give a synthetic two-second clip a 30-second processing history.
    with db.db.begin() as c:
        c.exec_driver_sql(
            """UPDATE task_events SET body=json_set(body,'$.at', '2026-01-01T00:00:' ||
            CASE WHEN json_extract(body,'$.stage') IN ('completed','validating') THEN '30' ELSE '00' END || '+00:00')
            WHERE task=?""",
            (first["id"],),
        )
    second = submit(client, dict(client_id="slow"))
    current = wait(client, second, ["running"])
    for result in (current, client.get(url).json()["items"][0]):
        p = result["progress"]
        assert 25 <= p["task_eta_seconds"] <= 30
        assert p["estimated_completion_at"]
        assert p["eta_seconds"] is None
    client.post(url + "/" + second["id"] + "/cancel")
    assert wait(client, second)["progress"]["task_eta_seconds"] is None
    client.delete(url + "/" + first["id"])
    assert not list(db.performance_history())


def test_modes_and_disk(client):
    def mode(value):
        assert client.post(API + "/admin/scheduler", json={"mode": value}).is_success

    mode("paused")
    task = submit(client)
    time.sleep(0.35)
    assert client.get(url + "/" + task["id"]).json()["status"] == "queued"
    mode("maintenance")
    assert upload(client, {}).status_code == 503
    assert wait(client, task)["status"] == "succeeded"
    assert client.get(API + "/admin/storage").json()["usage"]["uploads"] > 0
    mode("normal")
    client.app.state.runtime.cfg.storage.min_free_mb = 10**10
    assert upload(client, {}).status_code == 507
    assert client.get(API + "/status").json()["disk"]["blocked"]


def test_recovery_limit(env):
    c, e = env
    c.execution.recovery_attempts = 1
    rt = Runtime(c, e)
    rt.set_mode("pause_translation")
    q = Submit()
    t = rt.db.create("a", q, e.prepare(q), "demo.wav", None, None)
    rt.upload(t).parent.mkdir(parents=True)
    rt.upload(t).write_bytes(wav())
    for n in (1, 2):
        rt.db.set(t, "running", "transcribing")
        rt.db.close()
        rt = Runtime(c, e)
        rt.recover()
        assert rt.mode == "pause_translation"
        t = rt.db.get("a")
        assert t["status"] == ("queued" if n == 1 else "failed")
        assert t["attempt"] == 2
    rt.db.close()


def test_queue_and_reuse(client):
    rt = client.app.state.runtime
    rt.set_mode("paused")
    a = submit(client, {"client_id": "clip", "tags": ["x"]})
    b = submit(client, {"client_id": "clipB"})
    route = url + "/" + b["id"] + "/queue"
    for action in ("front", "pause", "resume", "back", "priority"):
        assert (
            client.patch(route, json={"action": action, "priority": 7}).status_code
            == 200
        )
        items = rt.db.pending()
        if action == "front":
            assert items[0]["id"] == b["id"]
        elif action == "back":
            assert items[-1]["id"] == b["id"]
    assert items[0]["priority"] == 7
    assert client.get(url, params={"client_id": "clip"}).json()["total"] == 1
    rt.set_mode("normal")
    assert wait(client, b)["status"] == "succeeded"
    assert client.patch(route, json={"action": "pause"}).status_code == 409
    assert wait(client, a)["status"] == "succeeded"
    link = url + "/" + a["id"]
    clone = client.post(
        link + "/resubmit", json={"priority": 3, "output": {"format": "both"}}
    )
    assert clone.status_code == 202, clone.text
    assert clone.json()["source_task_id"] == a["id"]
    assert clone.json()["tags"] == ["x"]
    assert client.delete(link).is_success
    assert len(wait(client, clone.json())["artifacts"]) == 2


def test_webhook_delivery(client):
    import hmac
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    log = []

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = self.rfile.read(int(self.headers["Content-Length"]))
            log.append((self.headers, payload))
            self.send_response(503 if len(log) == 1 else 204)
            self.end_headers()

    server = HTTPServer(("127.0.0.1", 0), Receiver)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        endpoint = API + "/admin/webhooks"
        config = dict(
            name="demo",
            url=f"http://127.0.0.1:{server.server_port}/hook",
            secret="test-webhook-only",
            enabled=True,
            events=["task.started", "task.succeeded"],
        )
        assert upload(client, {"webhooks": ["demo"]}).status_code == 422
        result = client.put(endpoint, json=config)
        assert result.is_success and config["secret"] not in result.text
        assert wait(client, submit(client))["status"] == "succeeded"
        assert not client.get(endpoint).json()["records"]
        task = wait(
            client,
            submit(
                client, {"webhooks": ["demo"], "client_id": "demo", "tags": ["标签"]}
            ),
        )
        assert task["status"] == "succeeded"
        for _ in range(100):
            rec = client.get(endpoint).json()["records"]
            if len(rec) == 2 and all(r["tries"] for r in rec):
                break
            time.sleep(0.05)
        assert len(log) == 2
        assert rec[1]["result"] == "503" and rec[1]["next_try"]
        with client.app.state.runtime.db.db.begin() as c:
            c.exec_driver_sql("UPDATE deliveries SET due=0 WHERE due IS NOT NULL")
        for _ in range(100):
            if len(log) == 3:
                break
            time.sleep(0.05)
        assert log[2][1] == log[0][1]
        headers, body = log[1]
        sig = hmac.digest(
            config["secret"].encode(),
            headers["X-Webhook-Timestamp"].encode() + b"." + body,
            "sha256",
        ).hex()
        assert headers["X-Webhook-Signature"] == "sha256=" + sig
        data = json.loads(body)
        assert headers["X-Webhook-ID"] == data["event_id"]
        records = client.app.state.runtime.db.rows(
            "SELECT body FROM event_log WHERE task=? ORDER BY seq", (task["id"])
        )
        events = [json.loads(row[0]) for row in records]
        assert events[0]["event"] == "task.created"
        assert events[-1] == data
        assert all(e["event"] != "task.progress" for e in events)
        assert client.delete(url + "/" + task["id"]).is_success
        deleted = client.app.state.runtime.db.rows(
            "SELECT body FROM event_log WHERE task=?", task["id"]
        )
        assert (
            len(deleted) == 1 and json.loads(deleted[0][0])["event"] == "task.deleted"
        )
        assert "demo" not in deleted[0][0] and "标签" not in deleted[0][0]
        assert data["event"] == "task.succeeded" and data["tags"] == ["标签"]
        assert data["artifacts"] and "request" not in data and "input_name" not in data
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_webhook_no_redirect_on_edit(client):
    endpoint = API + "/admin/webhooks"
    config = dict(
        name="local",
        url="http://127.0.0.1:1/hook",
        secret="test-webhook-only",
        automatic=True,
        enabled=True,
        events=["task.succeeded"],
    )
    assert client.put(endpoint, json=config).is_success
    rt = client.app.state.runtime
    rt.set_mode("paused")
    task = submit(client)
    config["url"] = "http://127.0.0.1:1/other"
    assert client.put(endpoint, json=config).is_success
    rt.set_mode("normal")
    wait(client, task)
    assert not client.get(endpoint).json()["records"]


def test_history_statistics(client):
    from backend.metrics import busy_time

    assert busy_time([(10, 30), (0, 20), (1, 5), (50, 60)]) == 40
    endpoint = API + "/statistics"
    empty = client.get(endpoint).json()
    assert empty["failure_rate"] is None and empty["throughput"] is None
    wait(client, submit(client))
    wait(client, submit(client, {"client_id": "fail"}))
    d = client.get(endpoint, params={"days": 1, "offset": 480}).json()
    assert d["counts"] == {"succeeded": 1, "failed": 1}
    assert d["media_seconds"] == 2 and d["failure_rate"] == 0.5
    assert d["groups"][0]["count"] == 1
    assert d["groups"][0]["parallel"] == 1
    assert d["rtf"] > 0 and d["mean_wait_seconds"] >= 0
    assert "input_name" not in str(d)
    assert client.get(endpoint, params={"days": -1}).status_code == 422


def test_calibration_threshold_and_cap():
    from backend.eta import forecast

    t = {
        "progress": {
            "transcription": {
                "peak_parallel": 2,
                "timing_sample": {"at": 10, "end": 30, "raw": 10},
            }
        },
        "effective": {"model": "small"},
    }
    history = [(t, {"transcribing": 30})]
    assert forecast(t, history * 2, False, 2, 1).correction == 1
    assert forecast(t, history * 3, False, 1, 1).correction == 1
    assert forecast(t, history * 3, False, 2, 1).correction == 1.25
    t["progress"]["transcription"]["timing_sample"]["raw"] = 40
    assert forecast(t, history * 3, False, 2, 1).correction == 0.75


def test_statistics_exclude_wait_between_phases():
    from backend.metrics import summarize

    class History:
        def history_rows(self, since):
            p = dict(
                transcription=dict(
                    timing_sample=dict(at=10, end=20, estimate=8, task_estimate=16)
                ),
                translation=dict(total_lines=20),
            )
            t = dict(
                status="succeeded",
                progress=p,
                effective=dict(
                    media_seconds=60,
                    pipeline="balanced",
                    model="test",
                    device="cpu",
                    threads=4,
                ),
                request=dict(translation=dict(provider="demo")),
            )
            events = [
                (0, "running", "transcribing"),
                (20, "queued", "waiting_translation"),
                (40, "running", "translating"),
                (50, "succeeded", "completed"),
            ]
            yield (
                json.dumps(t),
                json.dumps(
                    [
                        (f"1970-01-01T00:00:{s:02}+00:00", status, stage)
                        for s, status, stage in events
                    ]
                ),
            )

    result = summarize(History(), 0, 0)
    assert result["eta_errors"]["task"]["mean_absolute_seconds"] == 4
    assert result["eta_errors"]["transcription"]["mean_absolute_seconds"] == 2
    assert result["mean_wait_seconds"] == 20
    assert result["lines_per_minute"] == 120
    assert result["throughput"] == 3


def test_legacy_measurement(env):
    import asyncio

    c, engine = env
    rt = Runtime(c, engine)
    try:
        q = Submit()
        task = rt.db.create("old", q, engine.prepare(q), "file.wav", None, None)
        rt.upload(task).parent.mkdir(parents=True)
        rt.upload(task).write_bytes(wav())
        rt.db.set(task, "running", "transcribing")
        rt.db.set(task, "succeeded", "completed")
        asyncio.run(rt.measure_legacy())
        current = rt.db.get("old")
        assert current["effective"].pop("media_seconds") == 2
        assert current == task
    finally:
        rt.db.close()


def test_linux_readers(tmp_path):
    from backend.sampling import PAGE, TICKS, counters, processes, rates

    root = tmp_path
    (root / "cpu.max").write_text("50000 100000")
    (root / "cpu.stat").write_text("usage_usec 1500000")
    (root / "memory.current").write_text("12345")
    (root / "memory.max").write_text("max")
    (root / "io.stat").write_text("8:0 rbytes=128 wbytes=32\n8:1 rbytes=256 wbytes=96")
    point = rates(dict(cpu=500000, read=128, write=0), counters(root), 2)
    assert point == dict(
        cpu_limit=0.5,
        cpu_cores=0.5,
        read_bps=128,
        write_bps=64,
        memory_bytes=12345,
        memory_limit=None,
    )
    assert rates({}, counters(root), 1)["cpu_cores"] is None
    for pid, session in [(7, 7), (8, 7), (9, 9)]:
        path = root / str(pid)
        path.mkdir()
        cols = ["0"] * 22
        cols[0] = "R"
        cols[3] = str(session)
        cols[11] = str(TICKS)
        cols[12] = str(TICKS)
        cols[19] = "343"
        cols[21] = "10"
        (path / "stat").write_text(f"{pid} (test ) child) " + " ".join(cols))
        (path / "io").write_text("read_bytes: 14\nwrite_bytes: 12")
    group = processes([7], root)[7]
    assert len(group) == 2 and group["8", "343"] == (2, 10 * PAGE, 14, 12)


def test_monitor_storage_and_retention(env):
    from backend.monitor import Worker

    c, engine = env
    rt = Runtime(c, engine)
    try:
        q = Submit()
        t = rt.db.create(
            "measured",
            q,
            engine.prepare(q) | {"media_seconds": 20},
            "audio.wav",
            None,
            None,
        )
        rt.db.set(t, "running", "transcribing")
        monitor = rt.monitor
        w = Worker(t)
        w.last = 0
        w.measure(
            2, {1: (2, 100, 4, 8), 2: (1, 200, 10, 20)}, "transcribing", monitor.records
        )
        w.measure(4, {1: (5, 200, 12, 32)}, "postprocessing", monitor.records)
        now = 1800000000
        monitor.pending = [
            dict(at=now + i, cpu_cores=i, memory_bytes=i * 1024) for i in [1, 3]
        ]
        monitor.save(now + 4)
        rt.db.set(t, "succeeded", "completed")
        info = monitor.details(t["id"])[0]
        assert info["total"]["avg_cpu"] == 1.5
        assert info["total"]["avg_rss"] == 250 and info["total"]["peak_rss"] == 300
        assert info["total"]["read_bytes"] == 22
        assert info["stages"][1]["write_bytes"] == 24
        from backend.metrics import summarize

        row = summarize(rt.db, 0, 480)["groups"][0]["resources"]
        assert row["cpu_seconds"] == 6 and row["cpu_per_media_hour"] == 0.3
        monitor.records.clear()
        assert monitor.details(t["id"])[0]["total"] == info["total"]
        minute = json.loads(
            rt.db.rows("SELECT body FROM resource_series WHERE resolution=60")[0][0]
        )
        assert minute["cpu_cores"] == 2 and minute["peak_cpu_cores"] == 3
        monitor.save(now + 90000)
        assert rt.db.rows("select resolution from resource_series") == [(60,)]
        monitor.save(now + 31 * 86400)
        assert not rt.db.rows("select * from resource_series")
        rt.db.delete(t["id"])
        assert not monitor.details(t["id"])
    finally:
        rt.db.close()


def test_live_monitor(client):
    task = submit(client, dict(client_id="slow"))
    wait(client, task, ["running"])
    link = url + "/" + task["id"]
    for _ in range(50):
        resources = client.get(link).json()["resources"]
        if resources:
            break
        time.sleep(0.1)
    assert resources and resources[0]["total"]["peak_rss"] > 0
    assert client.get(API + "/status").json()["resources"]["at"] > 0
    assert client.get(API + "/resources").json()["points"]
    assert client.get(API + "/resources?minutes=1440").json()["resolution"] == 60
    assert client.get(API + "/resources?minutes=0").status_code == 422
    client.post(link + "/cancel")
    assert wait(client, task)["resources"]


def test_optional_nvidia_metrics(monkeypatch):
    from backend.sampling import gpu

    monkeypatch.setattr(
        subprocess,
        "check_output",
        lambda *args, **kwargs: "20, 200, 1024\n40, 300, 2048\n",
    )
    assert gpu(None) == {}
    assert gpu("mock") == dict(
        gpu_percent=30, vram_bytes=500 * 1024**2, vram_limit=3072 * 1024**2
    )
    monkeypatch.setattr(
        subprocess, "check_output", lambda *args, **kwargs: "N/A, 200, 512\n"
    )
    assert gpu("mock") == {}


@pytest.fixture
def live_api(env):
    import socket
    import threading

    import httpx
    import uvicorn

    from backend.stream import Server

    cfg, engine = env
    app = create_app(cfg, engine)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    address = "http://127.0.0.1:" + str(sock.getsockname()[1])
    server = Server(
        uvicorn.Config(app, log_level="warning", timeout_graceful_shutdown=4)
    )
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [sock]}, daemon=True
    )
    thread.start()
    try:
        for _ in range(200):
            if server.started:
                break
            time.sleep(0.02)
        assert server.started
        with httpx.Client(base_url=address, timeout=5, trust_env=False) as h:
            yield h, server, thread
    finally:
        server.should_exit = True
        thread.join(7)
        assert not thread.is_alive()


stream_path = API + "/events"


def frames(response):
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["x-accel-buffering"] == "no"
    fields = {}
    for line in response.iter_lines():
        if not line:
            if fields:
                data = json.loads(fields["data"])
                assert data["event"] == fields["event"]
                yield fields.get("id"), data
                fields = {}
        elif not line.startswith(":"):
            k, v = line.split(": ", 1)
            fields[k] = v


def test_sse_replay_and_live(live_api):
    h, server, thread = live_api
    assert h.get(stream_path + "?event=bad").status_code == 422
    assert h.get(stream_path, headers={"Last-Event-ID": "x"}).status_code == 422
    assert h.post(API + "/admin/scheduler", json={"mode": "paused"}).is_success
    path = stream_path + "?client_id=one&tag=x&task_type=transcribe"
    with h.stream("GET", path) as response:
        source = frames(response)
        assert next(source)[0] == "0"
        submit(h, {"client_id": "two", "tags": ["x"]})
        task = submit(h, {"client_id": "one", "tags": ["x"]})
        cursor, created = next(source)
        assert created["task_id"] == task["id"] and created["event"] == "task.created"
        assert "file.wav" not in str(created)
    link = url + "/" + task["id"]
    for action in ["pause", "resume"]:
        assert h.patch(link + "/queue", json={"action": action}).is_success
    assert h.put(link + "/tags", json={"tags": []}).is_success
    with h.stream(
        "GET",
        path + "&after=0&event=task.updated&event=task.resumed",
        headers={"Last-Event-ID": cursor},
    ) as response:
        source = frames(response)
        assert next(source)[1]["event"] == "task.resumed"
        assert next(source)[1]["previous_tags"] == ["x"]
        high, ready = next(source)
        assert ready["event"] == "stream.ready"
    assert h.post(link + "/cancel").is_success
    assert h.delete(link).is_success
    for cursor, reason in [(high, "history_unavailable"), ("99999", "invalid_cursor")]:
        with h.stream("GET", stream_path + "?after=" + cursor) as response:
            source = frames(response)
            assert next(source)[1]["reason"] == reason
            assert next(source)[1]["event"] == "stream.ready"
    with h.stream("GET", stream_path + "?event=task.created") as response:
        source = frames(response)
        next(source)
        server.should_exit = True
        thread.join(2)
        assert not thread.is_alive()
        assert list(source) == []


def test_sse_access(live_api):
    h, server, _ = live_api
    settings_url = API + "/admin/settings"
    settings = h.get(settings_url).json()
    settings["execution"]["sse_max_connections"] = 1
    assert h.put(settings_url, json=settings).is_success
    pw = {"password": "admin-password"}
    with h.stream("GET", stream_path + "?event=task.created") as response:
        source = frames(response)
        next(source)
        with h.stream("GET", stream_path) as extra:
            assert extra.status_code == 429
        assert h.post(auth + "enable", json=pw).is_success
        assert list(source) == []
    token = h.post(auth + "reveal").json()["api_key"]
    with h.stream(
        "GET",
        stream_path + "?event=task.created",
        headers={"Authorization": "Bearer " + token},
    ) as response:
        source = frames(response)
        next(source)
        assert h.post(auth + "rotate", json=pw).is_success
        assert list(source) == []
    with h.stream("GET", stream_path + "?event=task.created") as response:
        source = frames(response)
        next(source)
        h.post(auth + "logout")
        assert list(source) == []
    assert h.get(stream_path + "?api_key=invalid").status_code == 401
    h.post(auth + "login", json=pw)
    settings = h.get(settings_url).json()
    settings["execution"]["sse_enabled"] = False
    assert h.put(settings_url, json=settings).is_success
    assert h.get(stream_path).status_code == 503
    assert not server.config.app.state.hub.clients


def test_sse_backpressure():
    from backend.stream import Listener

    client = Listener({"task.progress", "task.created"}, {}, None)
    for i in range(300):
        client.offer(None, dict(event="task.progress", task_id="x"), {}, i)
    assert list(client.pending.values()) == [299]
    for i in range(129):
        client.offer(i, dict(event="task.created", task_id="x"), {}, i)
    assert client.closed and not client.pending
    assert client.replay(None, 0, 1001) == ([], "replay_limit")


def test_sse_fanout(live_api):
    from contextlib import ExitStack

    h, server, _ = live_api
    with ExitStack() as stack:
        streams = []
        for _ in range(100):
            source = frames(
                stack.enter_context(
                    h.stream("GET", stream_path + "?event=task.created")
                )
            )
            assert next(source)[1]["event"] == "stream.ready"
            streams.append(source)
        # Use a separate connection pool beyond httpx's default 100 sockets.
        import httpx

        with httpx.Client(base_url=h.base_url, trust_env=False) as writer:
            with writer.stream("GET", stream_path) as excess:
                assert excess.status_code == 429
            task = submit(writer)
            copies = [next(source) for source in streams]
            assert copies[0][1]["task_id"] == task["id"]
            assert all(copy == copies[0] for copy in copies)
            assert wait(writer, task)["status"] == "succeeded"
    for _ in range(100):
        if not server.config.app.state.hub.clients:
            break
        time.sleep(0.02)
    assert not server.config.app.state.hub.clients


def test_sse_progress_and_recovery(live_api):
    h, _, _ = live_api
    with h.stream(
        "GET",
        stream_path + "?client_id=scenes&event=task.progress&event=task.succeeded",
    ) as response:
        source = frames(response)
        cursor, ready = next(source)
        assert ready["event"] == "stream.ready"
        task = submit(h, dict(client_id="scenes"))
        seq, progress = next(source)
        assert seq is None and progress["event"] == "task.progress"
        assert progress["progress"]["percent"] == 50
        assert progress["task_id"] == task["id"]
        final, complete = next(source)
        assert complete["event"] == "task.succeeded"
    with h.stream(
        "GET", stream_path + "?task_id=" + task["id"] + "&after=" + cursor
    ) as response:
        source = frames(response)
        records = []
        for seq, data in source:
            if data["event"] == "stream.ready":
                assert seq == final
                break
            records.append((seq, data))
        assert records[-1] == (final, complete)
        assert all(item["event"] != "task.progress" for _, item in records)
        assert [int(i) for i, _ in records] == list(range(1, int(final) + 1))


@pytest.fixture
def builtin(client, monkeypatch):
    rt = client.app.state.runtime
    monkeypatch.setattr(rt.engine.local, "status", lambda k: "ready")

    async def ensure(*args):
        pass

    async def generate(text):
        return "你好。"

    monkeypatch.setattr(rt.local, "ensure", ensure)
    monkeypatch.setattr(rt.local, "generate", generate)
    form = client.get(admin).json()
    tr = form["translation"]
    tr["default_provider"] = "offline"
    tr["providers"]["offline"] = dict(
        type="llama_cpp",
        enabled=True,
        models=["quality", "speed"],
        max_retries=1,
        local=dict(threads=1, cpu_asr_limit=1),
    )
    assert client.put(admin, json=form).status_code == 200
    rt.engine.modules.discard("PySubtrans")
    return rt


def test_builtin_contract(client, builtin):
    rt = builtin
    for opts in [
        {"tone": "standard"},
        {"target": "english"},
        {"model": "random"},
        {"names": "A"},
        {"temperature": 0},
    ]:
        assert translate_file(client, options={"translation": opts}).status_code == 422
    assert translate_file(client, options={"language": "english"}).status_code == 422
    assert client.post(
        API + "/admin/translation/test", json={"provider": "offline"}
    ).is_success
    t = wait(client, submit(client, {"translation": {"enabled": True}}))
    assert (
        t["status"] == "succeeded"
        and t["effective"]["local_translation"]["profile"] == "quality"
    )
    v = client.post(
        url + "/" + t["id"] + "/translate", json={"translation": {"model": "speed"}}
    )
    assert v.status_code == 202, v.text
    tr = wait(client, v.json())
    assert (
        tr["status"] == "succeeded"
        and tr["effective"]["local_translation"]["profile"] == "speed"
    )
    form = client.get(admin).json()
    p = form["translation"]["providers"]["offline"]
    for k, v in [("api_key", "bad"), ("rate_limit", 1), ("models", ["quality", "bad"])]:
        old = p.get(k)
        p[k] = v
        assert client.put(admin, json=form).status_code == 422
        p[k] = old
    rt.engine.local.status = lambda k: "missing"
    assert translate_file(client, options={}).status_code == 422
    assert "offline" not in client.get(API + "/capabilities").json()["providers"]


def test_builtin_checkpoint(client, builtin):
    rt = builtin
    called = []

    async def generate(text):
        called.append(text)
        return "你好" if text == "One" else "-->"

    rt.local.generate = generate
    t = wait(client, translate_file(client, options={}).json())
    assert t["error"] == "translation_incomplete" and t["artifacts"][0]["partial"]
    assert called == ["One", "Two", "Two"]
    journal = rt.folder(t) / "local-translation" / "results.jsonl"
    with journal.open("ab") as f:
        f.write(b'["broken')

    async def retry(text):
        assert text == "Two"
        return "再见"

    rt.local.generate = retry
    rt.cfg.translation.providers["offline"].default_model = "speed"
    t = wait(client, client.post(url + "/" + t["id"] + "/retry").json())
    assert (
        t["status"] == "succeeded"
        and t["progress"]["translation"]["restored_lines"] == 1
    )
    assert t["effective"]["local_translation"]["profile"] == "quality"
    assert not journal.exists()


def test_builtin_queue(client, builtin):
    import asyncio

    rt = builtin
    rt.limits["translation"] = 2

    async def hang(text):
        await asyncio.sleep(30)

    rt.local.generate = hang
    tasks = [translate_file(client, options={}).json() for i in range(3)]
    wait(client, tasks[0], ("running",))
    wait(client, tasks[1], ("running",))
    assert (
        client.post(
            API + "/admin/translation/test", json={"provider": "offline"}
        ).status_code
        == 409
    )
    assert client.get(url + "/" + tasks[2]["id"]).json()["status"] == "queued"
    rt.cfg.translation.providers["offline"].models = ["speed"]
    client.post(url + "/" + tasks[0]["id"] + "/cancel")
    assert wait(client, tasks[0])["status"] == "canceled"
    assert wait(client, tasks[2])["error"] == "translation_config_changed"
    assert client.get(url + "/" + tasks[1]["id"]).json()["status"] == "running"
    client.post(url + "/" + tasks[1]["id"] + "/cancel")
    wait(client, tasks[1], ("canceled",))
    assert not (rt.folder(tasks[0]) / "local-translation").exists()


def test_builtin_cpu_budget(client, builtin):
    import asyncio

    rt = builtin
    rt.mode = "paused"
    rt.limits.update(cpu=3, translation=2)

    async def hold(*args):
        await asyncio.sleep(30)

    rt.local.generate = hold
    rt.recognize = hold
    asrs = [submit(client) for _ in range(3)]
    local = translate_file(client, options={}).json()
    rt.mode = "normal"
    wait(client, local, ("running",))
    assert sum(slot == "cpu" for _, slot, _ in rt.active.values()) == 1
    client.post(url + "/" + local["id"] + "/cancel")
    wait(client, asrs[-1], ("running",))
    assert sum(slot == "cpu" for _, slot, _ in rt.active.values()) == 3
    for t in asrs:
        client.post(url + "/" + t["id"] + "/cancel")


def test_builtin_expired_checkpoint(client, builtin):
    rt = builtin

    async def generate(text):
        return "译文" if text == "One" else ""

    rt.local.generate = generate
    t = wait(client, translate_file(client, options={}).json())
    assert t["status"] == "failed"
    directory = rt.folder(t) / "local-translation"
    assert directory.is_dir()
    rt.cfg.retention.failed_temp_hours = 0
    rt.sweep()
    assert not directory.exists()

    async def valid(text):
        return "译文"

    rt.local.generate = valid
    t = wait(client, client.post(url + "/" + t["id"] + "/retry").json())
    assert t["status"] == "succeeded"
    assert t["progress"]["translation"]["restored_lines"] == 0
    assert "local_fresh_start" in t["warnings"]


def test_local_timeout_settings(client):
    form = client.get(admin).json()
    x = form["execution"]
    assert x["translation_timeout_seconds"] == 14400
    assert x["local_translation_stall_seconds"] == 300
    x["local_translation_stall_seconds"] = 0
    assert client.put(admin, json=form).status_code == 422
    del x["local_translation_stall_seconds"]
    x["translation_timeout_seconds"] = 3600
    result = client.put(admin, json=form).json()["execution"]
    assert result["translation_timeout_seconds"] == 3600
    assert result["local_translation_stall_seconds"] == 300


def test_local_progress_resets_stall_timer(client, builtin):
    import asyncio

    builtin.cfg.execution.local_translation_stall_seconds = 1

    async def steady(text):
        await asyncio.sleep(0.60)
        return "・有进展ー"

    builtin.local.generate = steady
    t = wait(client, translate_file(client, options={}).json())
    assert t["status"] == "succeeded"
    assert t["progress"]["translation"]["kana_lines"] == 0
    assert not t["warnings"]


def test_local_stall_across_retries_and_resume(client, builtin):
    import asyncio

    rt = builtin
    rt.cfg.execution.local_translation_stall_seconds = 1

    async def stuck(text):
        if text == "One":
            return "第一句"
        await asyncio.sleep(0.65)
        raise ValueError("bad output")

    rt.local.generate = stuck
    t = wait(client, translate_file(client, options={}).json())
    assert t["error"] == "local_translation_stalled" and t["artifacts"][0]["partial"]
    part = t["progress"]["translation"]
    assert (
        part["failed_line"] == 2
        and part["completed_lines"] == 1
        and part["retries"] == 1
    )

    async def valid(text):
        assert text == "Two"
        return "第二句"

    rt.local.generate = valid
    t = wait(client, client.post(url + "/" + t["id"] + "/retry").json())
    assert (
        t["status"] == "succeeded"
        and t["progress"]["translation"]["restored_lines"] == 1
    )


def test_local_total_timeout_still_applies(client, builtin):
    import asyncio

    builtin.cfg.execution.translation_timeout_seconds = 1

    async def slow(text):
        await asyncio.sleep(3)
        return "稍等"

    builtin.local.generate = slow
    t = wait(client, translate_file(client, options={}).json())
    assert t["error"] == "timeout"


def test_local_stall_includes_model_loading(client, builtin):
    import asyncio

    async def loading(*args):
        await asyncio.sleep(3)

    builtin.cfg.execution.local_translation_stall_seconds = 1
    builtin.local.ensure = loading
    t = wait(client, translate_file(client, options={}).json())
    assert t["error"] == "local_translation_stalled"
    assert not t["artifacts"]
    assert t["progress"]["translation"]["failed_line"] == 1


def test_local_model_switch_respects_queue_order(client, builtin):
    import asyncio

    rt = builtin
    rt.mode = "paused"
    rt.limits["translation"] = 2

    async def hang(text):
        await asyncio.sleep(30)

    rt.local.generate = hang
    first, other, last = [
        translate_file(client, options={"translation": {"model": m}}).json()
        for m in ["quality", "speed", "quality"]
    ]
    rt.mode = "normal"
    for task, blocked in [(first, [other, last]), (other, [last]), (last, [])]:
        wait(client, task, ("running",))
        for q in blocked:
            assert client.get(url + "/" + q["id"]).json()["status"] == "queued"
        client.post(url + "/" + task["id"] + "/cancel")
        wait(client, task, ("canceled",))


def test_local_resize_waits_for_running_jobs(client, builtin):
    import asyncio

    rt = builtin
    rt.limits["translation"] = 1

    async def hang(text):
        await asyncio.sleep(30)

    rt.local.generate = hang
    first = translate_file(client, options={}).json()
    wait(client, first, ("running",))
    rt.limits["translation"] = 2
    next_jobs = [translate_file(client, options={}).json() for _ in range(2)]
    time.sleep(0.35)
    assert len(rt.active) == 1
    client.post(url + "/" + first["id"] + "/cancel")
    for t in next_jobs:
        wait(client, t, ("running",))
    assert rt.local.slots == 2
    for t in next_jobs:
        client.post(url + "/" + t["id"] + "/cancel")


def test_shared_translation_process_is_counted_once():
    from types import SimpleNamespace

    from backend.monitor import Monitor

    m = Monitor(None, SimpleNamespace())
    a, b = [dict(id=i, attempt=1, stage="translating") for i in ("one", "two")]
    m.attach(123, a)
    m.share(123, b)
    w = m.workers[123]
    w.last = 0
    w.measure(2, {1: (6, 200, 40, 8)}, "translating", m.records)
    assert [row["cpu_seconds"] for row in m.records.values()] == [3, 3]
    assert sum(row["peak_rss"] for row in m.records.values()) == 200
    m.detach(123, a)
    w.measure(4, {1: (10, 200, 60, 16)}, "translating", m.records)
    assert sum(row["cpu_seconds"] for row in m.records.values()) == 10
    assert sum(row["read_bytes"] for row in m.records.values()) == 60
    m.detach(123, b)
    assert not m.workers
