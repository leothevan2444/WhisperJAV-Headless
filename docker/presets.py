"""Extract offline provider defaults from the pinned WhisperJAV checkout."""

import ast
import json
import re
import runpy
import sys
from pathlib import Path

root = Path(sys.argv[1]) / "whisperjav"
providers = runpy.run_path(str(root / "translate/providers.py"))
gui = (root / "webview_gui/assets/app.js").read_text()
section = gui.split("providerModels: {", 1)[1].split("},", 1)[0]
choices = {
    key: ast.literal_eval(values)
    for key, values in re.findall(r"(\w+):\s*(\[[^\]]*\])", section)
}
catalog = {}
for name, config in providers["PROVIDER_CONFIGS"].items():
    model = config["model"]
    url, headers = providers["models_list_request"](name, "{key}") or (None, {})
    headers.pop("User-Agent", None)
    catalog[name] = {
        "label": providers["PROVIDER_NAMES"][name],
        "default_model": model or None,
        "models": list(
            dict.fromkeys(([model] if model else []) + choices.get(name, []))
        ),
        "endpoint": config["server_address"] if name == "ollama" else None,
        "url": url,
        "headers": headers,
    }
print(
    json.dumps(
        {"providers": catalog, "exclude": providers["_NOT_CHAT"]},
        ensure_ascii=False,
        indent=2,
    )
)
