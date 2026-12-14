import json
import os
import subprocess
import sys
import time
import urllib.request as u


def api(path, data=None):
    r = u.Request(
        "http://127.0.0.1:8080/api/v1/" + path,
        json.dumps(data).encode() if data else None,
        headers={
            "Content-Type": "application/json",
            **(
                {"Authorization": "Bearer " + key}
                if (key := os.getenv("HEADLESS_API_KEY"))
                else {}
            ),
        },
    )
    try:
        r = u.urlopen(r)
    except u.HTTPError as e:
        print(e.read()[:400], flush=True)
        raise
    with r as res:
        return (
            json.load(res)
            if "application/json" in res.headers["Content-Type"]
            else res.read()
        )


p = subprocess.Popen([sys.executable, "-m", "backend.main"])
try:
    for _ in range(100):
        try:
            c = api("capabilities")
            break
        except OSError:
            time.sleep(1)
    print(
        c["devices"], [(k, v["missing"]) for k, v in c["pipelines"].items()], flush=True
    )
    opts = {
        "input": {"type": "path", "path": "/media/ref.mp4"},
        "output": {"format": "both"},
    }
    if len(sys.argv) > 1:
        opts["engine"] = {"model": sys.argv[1]}
    t = api("tasks", opts)
    for _ in range(600):
        data = api("tasks/" + t["id"])
        if data["status"] in ("failed", "succeeded", "canceled"):
            break
        time.sleep(1)
    print(data["status"], data["error"], data["warnings"], data["stage"], flush=True)
    assert data["status"] == "succeeded" and len(data["artifacts"]) == 2
    for a in data["artifacts"]:
        assert len(api("tasks/" + t["id"] + "/artifacts/" + a["id"])) == a["size"]
        print(a["format"], a["size"])
finally:
    p.terminate()
    p.wait()
