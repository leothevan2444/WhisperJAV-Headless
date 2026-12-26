"""Small fixture files only. No downloads, real weights or benchmark material."""

import asyncio
import hashlib
import json
import sys
from pathlib import Path

import pytest

from backend import local_models
from backend.local_models import LocalError, Registry
from backend.local_translation import clean, digest, resume


def test_weight_identity(tmp_path, monkeypatch):
    monkeypatch.setattr(local_models, "SERVER", Path(sys.executable))
    monkeypatch.setattr(
        local_models,
        "MODELS",
        {
            "quality": {
                "bytes": 4,
                "model_id": "sample",
                "sha256": hashlib.sha256(b"test").hexdigest(),
            }
        },
    )
    r = Registry(tmp_path)
    r.root.mkdir()
    f = r.path("quality")
    assert r.status("quality") == "missing"
    f.write_bytes(b"test")
    assert r.status("quality") == "unchecked"
    asyncio.run(r.scan())
    assert r.status("quality") == "ready"
    other = tmp_path / "replacement"
    other.write_bytes(b"fake")
    other.replace(f)
    assert r.status("quality") == "unchecked"
    asyncio.run(r.scan())
    assert r.status("quality") == "invalid"
    with pytest.raises(LocalError, match="local_model_invalid"):
        r.check("quality")
    f.rename(other)
    f.symlink_to(other)
    assert r.status("quality") == "missing"


def test_reject_journal_conflicts(tmp_path):
    rows = [("1", "stamp", "test")]
    manifest = {"model": "a"}
    path, _ = resume(tmp_path, manifest, rows)

    def row(value):
        return json.dumps([0, digest("test"), value]) + "\n"

    path.write_text(row("你好") * 2)
    assert resume(tmp_path, manifest, rows)[1] == {0: "你好"}
    with pytest.raises(LocalError, match="local_checkpoint_invalid"):
        resume(tmp_path, {"model": "b"}, rows)
    for content in [row("你好") + row("坏"), "invalid\n" + row("你好"), row("-->")]:
        path.write_text(content)
        with pytest.raises(LocalError, match="local_checkpoint_invalid"):
            resume(tmp_path, manifest, rows)


@pytest.mark.parametrize(
    "text",
    ["", None, "00:00 --> 00:01", "<translation>test", "hello\x01", "Original>test"],
)
def test_no_protocol_leak(text):
    with pytest.raises(ValueError):
        clean(text)
