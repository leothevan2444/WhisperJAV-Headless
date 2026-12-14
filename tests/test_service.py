import io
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
    root = tmp_path / "input"
    root.mkdir()
    s.allowed_input_roots = [root]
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
    (root / "file.wav").write_bytes(wav())
    c.translation.enabled = True
    c.translation.providers["demo"] = Provider(
        type="custom",
        models=["A"],
        endpoint="http://localhost:9999",
        key_env="PROVIDER_SECRET",
        enabled=True,
    )
    return c, Fake(c), dict(input=dict(type="path", path=str(root / "file.wav")))


url = API + "/tasks"


@pytest.fixture
def client(env):
    c, e, q = env
    with TestClient(create_app(c, e)) as h:
        yield h


def wait(h, t, states=("succeeded", "failed", "canceled")):
    for _ in range(150):
        d = h.get(url + "/" + t["id"]).json()
        if d["status"] in states:
            return d
        time.sleep(0.05)
    raise AssertionError(d)


def submit(h, q):
    r = h.post(url, json=q)
    assert r.status_code == 202, r.text
    return r.json()


def test_path(client, env):
    c, e, q = env
    t = wait(client, submit(client, q))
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
    assert Path(q["input"]["path"]).read_bytes() == wav()


def test_validation(client, env):
    c, e, q = env
    root = c.storage.allowed_input_roots[0]
    (root / "link.wav").symlink_to(root / "file.wav")
    for file in [
        "/etc/passwd.wav",
        str(root / "link.wav"),
        str(root / "../file.wav"),
        "foo.wav",
    ]:
        assert (
            client.post(url, json=dict(input=dict(type="path", path=file))).status_code
            == 422
        )
    for opts in [
        dict(device="cuda"),
        dict(model="/foo"),
        dict(speech_segmenter="none"),
        dict(vad_threshold=2),
        dict(hf_temperature=0.5),
        dict(output_dir="x"),
    ]:
        assert client.post(url, json=dict(q, engine=opts)).status_code == 422
    assert (
        client.post(
            url, json=dict(q, translation={"enabled": True, "provider": "unknown"})
        ).status_code
        == 422
    )
    assert client.get(url).status_code == 200
    assert "hidden" not in client.get(API + "/settings").text
    spec = client.get("/openapi.json").json()
    post = spec["paths"][url]["post"]
    assert "/docs/tasks" in post["description"]
    assert "Idempotency-Key" in client.get("/docs/tasks").text
    for example in post["requestBody"]["content"]["application/json"][
        "examples"
    ].values():
        Submit.model_validate(example["value"])
    assert client.get("/readyz").status_code == 200
    assert client.post(url, files={"file": ("bad.wav", b"evil")}).status_code == 422
    assert (
        client.post(url, files={"file": ("bad.wav", bytes(1100000))}).status_code == 413
    )


def test_upload(client, env):
    kw = dict(files={"file": ("file.wav", wav())}, headers={"Idempotency-Key": "one"})
    t = client.post(url, **kw).json()
    assert client.post(url, **kw).json()["id"] == t["id"]
    assert client.post(url, json=env[2], headers=kw["headers"]).status_code == 409
    assert wait(client, t)["status"] == "succeeded"
    assert len(list((env[0].storage.data_dir / "uploads").iterdir())) == 1


def test_cancel(client, env):
    q = env[2]
    a = submit(client, dict(q, client_id="slow"))
    wait(client, a, ["running"])
    b = submit(client, q)
    assert client.get(url + "/" + b["id"]).json()["status"] == "queued"
    for t in [b, a]:
        assert client.post(url + "/" + t["id"] + "/cancel").status_code == 200
        assert wait(client, t)["status"] == "canceled"


def test_translation(client, env):
    q = dict(
        env[2],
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
def test_engine_outcomes(client, env, name, state):
    t = wait(client, submit(client, dict(env[2], client_id=name)))
    assert t["status"] == state
    if name == "empty":
        assert not t["artifacts"]
    if state == "succeeded":
        assert name in t["warnings"]


def test_recovery(env):
    c, e, q = env
    db = Store(c.storage.data_dir / "database")
    for i in range(3):
        req = Submit(**q, priority=i)
        t = db.create(str(i), req, e.prepare(req), dict(name="x"), None, "")
    db.set(t, "running", "transcribing")
    db.close()
    rt = Runtime(c, e)
    rt.recover()
    assert rt.db.get("2")["error"] == "service_interrupted"
    assert [t["id"] for t in rt.db.pending()] == ["1", "0"]
    rt.db.close()


def test_commands(env):
    c, e, q = env
    for m in MODES:
        req = Submit(**q, engine={"pipeline": m})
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
    c, e, q = env
    rt = client.app.state.runtime
    rt.limits["cpu"] = 2
    a, b = [submit(client, dict(q, client_id="slow")) for _ in range(2)]
    for t in [a, b]:
        wait(client, t, ["running"])
    assert client.get(API + "/status").json()["active"]["cpu"] == 2
    pending = submit(client, q)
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
    assert Path(q["input"]["path"]).is_file()


def test_config_and_timeout(client, env):
    c, e, q = env
    c.execution.task_timeout_seconds = 1
    t = wait(client, submit(client, dict(q, client_id="slow")))
    assert t["error"] == "timeout"
    assert client.post(url + "/" + t["id"] + "/cancel").status_code == 409
    assert (
        client.post(
            url,
            json={
                **q,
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
        client.post(
            url,
            json={
                **q,
                "engine": {
                    "scene_detection_method": "auditok",
                    "scene_clustering_threshold": 0.4,
                },
            },
        ).status_code
        == 422
    )
    assert (
        client.post(
            url,
            json={
                **q,
                "translation": {"enabled": True, "provider": "demo", "model": "denied"},
            },
        ).status_code
        == 422
    )


def test_access_flow(env):
    cfg, engine, _ = env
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
        assert c.post(auth + "reveal", headers=bearer(new)).status_code == 401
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


def test_search_and_sort(client, env):
    for priority in [2, 7, 3]:
        assert (
            client.post(
                url, json=dict(env[2], client_id=f"job_{priority}", priority=priority)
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
