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


class Stub(BaseHTTPRequestHandler):
    def do_POST(self):
        assert self.path == "/v1/chat/completions"
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert body["model"] == "synthetic"
        answer = "#1\nOriginal>\nこんにちは\nTranslation>\n你好\n\n#2\nOriginal>\nありがとう\nTranslation>\n谢谢\n\n<summary>问候</summary>\n<scene>问候</scene>"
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
    form["translation"] = dict(
        enabled=True,
        default_provider="stub",
        providers={
            "stub": dict(
                type="custom",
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
    task = json.loads(
        subprocess.check_output(
            ["curl", "-fsS", "-F", f"file=@{src}", BASE + "translate"]
        )
    )
    path = "tasks/" + task["id"]
    for _ in range(100):
        t = api(path)
        if t["status"] in ("failed", "succeeded", "canceled"):
            break
        time.sleep(1)
    assert t["status"] == "succeeded", t["error"]
    (a,) = t["artifacts"]
    assert a["role"] == "translation" and not a["partial"]
    text = api(path + "/artifacts/" + a["id"]).decode("utf-8-sig")
    assert "你好" in text and "谢谢" in text
    print("Translation OK")
finally:
    p.terminate()
    p.wait()
    server.shutdown()
