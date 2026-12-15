"""Loopback client for isolated image checks using the short regression clip."""

import json
import subprocess
import urllib.request

BASE = "http://127.0.0.1:8080/api/v1/"


def upload(options=None):
    cmd = ["curl", "--fail-with-body", "-sS", "-F", "file=@/fixtures/ref.mp4"]
    if options:
        cmd.extend(["--form-string", "request=" + json.dumps(options)])
    return json.loads(subprocess.check_output([*cmd, BASE + "transcribe"]))


def api(path):
    with urllib.request.urlopen(BASE + path) as res:
        return (
            json.load(res)
            if res.headers.get_content_type() == "application/json"
            else res.read()
        )
