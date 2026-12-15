"""Simulate engine and worker protocols using synthetic subtitles."""

import json
import sys
import time
from pathlib import Path

if sys.argv[1] == "translate":
    src, out = map(Path, sys.argv[2:])
    p = json.load(sys.stdin)
    assert p["api_key"] == "hidden"
    s = src.read_text()
    if "attempts/1/" in str(out) and p["model"] != "sample":
        s = s.split("\n\n")[0]
        print("TRANSLATION INCOMPLETE")
    out.write_text(s)
elif sys.argv[1] == "vtt":
    Path(sys.argv[3]).write_text("WEBVTT\n\n" + Path(sys.argv[2]).read_text())
else:
    out = Path(sys.argv[1])
    name = sys.argv[2]
    if name == "slow":
        time.sleep(10)
    if name == "fail":
        sys.exit(1)
    if name == "missing":
        sys.exit(0)
    p = out / "test.srt"
    p.write_text(
        "1\n00:00:00,000 --> 00:00:01,000\nhello\n\n2\n00:00:01,000 --> 00:00:02,000\nworld\n"
    )
    (out / "whisperjav_run.json").write_text(
        json.dumps(
            dict(
                exit_status=0,
                files=[
                    dict(
                        state=name if name in ("empty", "suspect") else "done",
                        output=str(p),
                    )
                ],
            )
        )
    )
