"""Run inside one test container per (parallelism, threads) pair."""

import json
import os
import subprocess
import sys
import time
import urllib.request as u
from datetime import datetime
from pathlib import Path

import yaml

n, threads = map(int, sys.argv[1:])
c = yaml.safe_load(Path(os.environ["HEADLESS_CONFIG"]).read_text())
c["execution"].update(max_cpu_tasks=n, cpu_threads_per_task=threads)
os.environ["HEADLESS_CONFIG"] = "/tmp/capacity.yaml"
Path("/tmp/capacity.yaml").write_text(yaml.safe_dump(c))


def api(path, body=None):
    r = u.Request(
        "http://127.0.0.1:8080/api/v1/" + path,
        body,
        headers={
            "Content-Type": "application/json",
            **(
                {"Authorization": "Bearer " + key}
                if (key := os.getenv("HEADLESS_API_KEY"))
                else {}
            ),
        },
    )
    with u.urlopen(r) as res:
        return json.load(res)


p = subprocess.Popen([sys.executable, "-m", "backend.main"])
try:
    for i in range(100):
        try:
            api("status")
            break
        except OSError:
            time.sleep(1)
    start = time.monotonic()
    ids = [
        api("tasks", b'{"input":{"type":"path","path":"/media/ref.mp4"}}')["id"]
        for i in range(n)
    ]
    peak = 0
    busy = 0
    for i in range(1200):
        busy = max(busy, api("status")["active"].get("cpu", 0))
        peak = max(peak, int(Path("/sys/fs/cgroup/memory.current").read_text()))
        tasks = api("tasks")["items"]
        if all(t["status"] in ("failed", "succeeded") for t in tasks):
            break
        time.sleep(0.5)
    wall = time.monotonic() - start

    def elapsed(a, b):
        return (datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds()

    for id in ids:
        events = api(f"tasks/{id}/events")
        print(
            "events",
            [(v["stage"], round(elapsed(events[0]["at"], v["at"]), 2)) for v in events],
        )
    print(
        "result",
        n,
        threads,
        busy,
        round(wall, 2),
        round(peak / 2**30, 2),
        [(t["status"], t["error"]) for t in tasks],
        flush=True,
    )
    assert all(t["status"] == "succeeded" for t in tasks)
finally:
    p.terminate()
    p.wait()
