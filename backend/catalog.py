"""Offline presets and explicit, administrator-initiated model discovery."""

import json
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

_data = json.loads(Path(__file__).with_name("provider_catalog.json").read_text())
CATALOG = _data["providers"]
PRESETS = {
    k: {field: v[field] for field in ("label", "models", "default_model", "endpoint")}
    for k, v in CATALOG.items()
}


PRESETS["llama_cpp"] = dict(
    label="内置本地翻译",
    models=["quality", "speed"],
    default_model="quality",
    endpoint=None,
)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def list_models(kind, endpoint, token):
    if kind in ("custom", "ollama"):
        base = endpoint.rstrip("/")
        if kind == "ollama":
            url = base.removesuffix("/v1") + "/api/tags"
        else:
            for suffix in ("/chat/completions", "/responses", "/completions"):
                base = base.removesuffix(suffix)
            if not urlsplit(base).path:
                base += "/v1"
            url = base + "/models"
        headers = {"Authorization": "Bearer " + token} if token else {}
    else:
        preset = CATALOG[kind]
        url = preset["url"]
        headers = {k: v.format(key=token) for k, v in preset["headers"].items()}
    # Do not forward credentials to redirects or inherit host proxy settings.
    opener = build_opener(ProxyHandler({}), NoRedirect())
    with opener.open(Request(url, headers=headers), timeout=10) as res:
        payload = json.loads(res.read(4 * 1024 * 1024))
    names = set()
    for row in payload.get("models" if kind in ("ollama", "gemini") else "data", []):
        name = row.get("name") if kind in ("ollama", "gemini") else row.get("id")
        if not isinstance(name, str) or not name.strip() or len(name) > 512:
            continue
        if kind == "gemini":
            if "generateContent" not in row.get(
                "supportedGenerationMethods", ["generateContent"]
            ):
                continue
            name = name.removeprefix("models/")
        if kind in ("custom", "ollama") or not any(
            word in name.lower() for word in _data["exclude"]
        ):
            names.add(name.strip())
    return sorted(names)
