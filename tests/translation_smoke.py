"""Exercise the upstream translator with synthetic text on loopback only."""

import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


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
out = Path("/tmp/zh.srt")
subprocess.run(
    ["/engine/bin/python", "/app/backend/worker.py", "translate", str(src), str(out)],
    input=json.dumps(
        dict(
            provider="custom",
            model="synthetic",
            target_lang="chinese",
            source_lang="japanese",
            endpoint=f"http://127.0.0.1:{server.server_port}/v1",
        )
    ).encode(),
    check=True,
    timeout=90,
    cwd="/tmp",
    env=dict(
        os.environ,
        PYTHONPATH="/upstream",
        USER="worker",
        HOME="/tmp",
        HF_HUB_OFFLINE="1",
    ),
)
assert "你好" in out.read_text() and "谢谢" in out.read_text()
print("Translation OK")
