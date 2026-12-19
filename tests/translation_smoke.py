"""Exercise the upstream translator with synthetic text on loopback only."""

import json
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from media_client import BASE, api

requests = []
discovery = []


class Stub(BaseHTTPRequestHandler):
    def do_GET(self):
        discovery.append(self.path)
        data = (
            {"models": [{"name": "synthetic"}]}
            if self.path == "/api/tags"
            else {"data": [{"id": "synthetic"}]}
        )
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())

    def do_POST(self):
        assert self.path == "/v1/chat/completions"
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert body["model"] == "synthetic"
        requests.append((time.monotonic(), body))
        if len(requests) == 1:
            self.send_error(503)
            return
        answer = "#1\nOriginal>\nこんにちは\nTranslation>\n你好\n\n#2\nOriginal>\nありがとう\nTranslation>\n谢谢\n\n<summary>问候</summary>\n<scene>问候</scene>"
        if "FilmABC" not in str(body):
            answer = answer.split("#2")[0].replace("你好", "Hello")
        if "French" in str(body):
            answer = answer.replace("你好", "Bonjour").replace("谢谢", "Merci")
        data = json.dumps(
            dict(
                id="local",
                choices=[
                    dict(
                        index=0,
                        message=dict(role="assistant", content=answer),
                        finish_reason="stop",
                    )
                ],
                usage=dict(prompt_tokens=20, completion_tokens=20, total_tokens=40),
            )
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(data)


server = HTTPServer(("127.0.0.1", 0), Stub)
threading.Thread(target=server.serve_forever, daemon=True).start()
src = Path("/tmp/synthetic.srt")
src.write_text(
    "1\n00:00:01,000 --> 00:00:03,000\nこんにちは\n\n2\n00:00:03,000 --> 00:00:04,000\nありがとう\n"
)
p = subprocess.Popen([sys.executable, "-m", "backend.main"])
try:
    for _ in range(90):
        try:
            form = api("admin/settings")
            break
        except OSError:
            time.sleep(1)
    else:
        raise RuntimeError("API unavailable")
    upstream = json.loads(
        subprocess.check_output(
            [
                "/engine/bin/python",
                "-c",
                "import json,sys; sys.path.insert(0,'/upstream'); from whisperjav.translate.providers import SUPPORTED_SOURCES,SUPPORTED_TARGETS; print(json.dumps([sorted(SUPPORTED_SOURCES),sorted(SUPPORTED_TARGETS)]))",
            ]
        ).splitlines()[-1]
    )
    caps = api("capabilities")
    assert upstream == [
        sorted(caps[k]) for k in ("translation_sources", "translation_targets")
    ]
    form["execution"]["max_translation_tasks"] = 2
    form["translation"] = dict(
        providers={
            "stub": dict(
                type="custom",
                max_retries=1,
                rate_limit=60,
                enabled=True,
                models=["synthetic"],
                endpoint=f"http://127.0.0.1:{server.server_port}/v1",
            )
        },
    )
    req = urllib.request.Request(
        BASE + "admin/settings",
        data=json.dumps(form).encode(),
        method="PUT",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req) as res:
        assert res.status == 200
    for kind in ("custom", "ollama"):
        req = urllib.request.Request(
            BASE + "admin/translation/models",
            data=json.dumps(
                dict(
                    provider="stub",
                    type=kind,
                    endpoint=f"http://127.0.0.1:{server.server_port}",
                )
            ).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req) as response:
            assert json.load(response) == {"models": ["synthetic"]}
    tasks = []
    for target in ["chinese", "french"]:
        options = {
            "translation": {
                "target": target,
                "movie_title": "FilmABC",
                "names": "PersonXYZ",
                "plot": "PlotTest",
                "temperature": 0.3,
                "top_p": 0.71,
            }
        }
        task = json.loads(
            subprocess.check_output(
                [
                    "curl",
                    "-fsS",
                    "-F",
                    f"file=@{src}",
                    "--form-string",
                    "request=" + json.dumps(options),
                    BASE + "translate",
                ]
            )
        )
        tasks.append(task)
    for task, code, expected in zip(tasks, ["zh", "fr"], ["你好", "Bonjour"]):
        path = "tasks/" + task["id"]
        for _ in range(100):
            t = api(path)
            if t["status"] in ("failed", "succeeded", "canceled"):
                break
            time.sleep(1)
        print(code, t["status"], t["error"], len(requests), flush=True)
        assert t["status"] == "succeeded", t["error"]
        events = api(path + "/events")
        assert any(
            e["stage"] == "finalizing"
            and e["progress"]["translation"]["completed_lines"] == 2
            for e in events
        ), events
        assert t["progress"]["translation"]["percent"] == 100
        (a,) = t["artifacts"]
        assert a["name"] == f"translation.{code}.srt" and not a["partial"]
        text = api(path + "/artifacts/" + a["id"]).decode("utf-8-sig")
        assert expected in text
    assert len(requests) == 3
    assert all(b[0] - a[0] > 0.95 for a, b in zip(requests, requests[1:]))
    for _, body in requests:
        assert body.get("top_p") == 0.71 and body.get("temperature") == 0.3
        assert all(x in str(body) for x in ["FilmABC", "PersonXYZ", "PlotTest"]), str(
            body
        )[:450]
    req = urllib.request.Request(
        BASE + "admin/translation/test",
        data=json.dumps({"provider": "stub"}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req) as response:
        assert json.load(response)["success"]
    assert len(requests) == 4 and "FilmABC" not in str(requests[-1][1])
    assert discovery == ["/v1/models", "/api/tags"], discovery
    print("Translation, context, sampling, shared pacing, probe and retry OK")
finally:
    p.terminate()
    p.wait()
    server.shutdown()
