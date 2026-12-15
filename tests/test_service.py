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
    c.translation.enabled = True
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
    assert [a["partial"] for a in t["artifacts"]] == [False, False, True, True]
    assert client.post(url + "/" + t["id"] + "/retry").status_code == 202
    t = wait(client, t)
    assert t["status"] == "succeeded" and t["attempt"] == 2
    assert [a["attempt"] for a in t["artifacts"]] == [1, 1, 2, 2]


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
        tr.update(default_provider="cloud", default_model="second", tone="contextual")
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
    assert [a["name"] for a in t["artifacts"]] == ["translation.srt", "translation.vtt"]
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
