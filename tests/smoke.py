import subprocess
import sys
import time

from media_client import api, upload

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
        "output": {"format": "both"},
    }
    if len(sys.argv) > 1:
        opts["engine"] = {"model": sys.argv[1]}
    t = upload(opts)
    for _ in range(600):
        data = api("tasks/" + t["id"])
        if data["status"] in ("failed", "succeeded", "canceled"):
            break
        time.sleep(1)
    print(data["status"], data["error"], data["warnings"], data["stage"], flush=True)
    assert data["status"] == "succeeded" and len(data["artifacts"]) == 2
    print(data["progress"], flush=True)
    assert data["progress"]["transcription"]["percent"] == 100
    for a in data["artifacts"]:
        assert len(api("tasks/" + t["id"] + "/artifacts/" + a["id"])) == a["size"]
        assert a["name"] == "original.ja." + a["format"]
        print(a["name"], a["size"])
finally:
    p.terminate()
    p.wait()
