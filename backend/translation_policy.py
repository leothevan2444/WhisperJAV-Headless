"""Provider policy inside one short-lived translation worker."""

import fcntl
import os
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch


def pace(path: Path, rpm: int):
    # Serialize starts only. Closing the file releases the lock even after cancellation.
    with path.open("a+") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        file.seek(0)
        previous = file.read()
        if previous:
            delay = float(previous) + 60 / rpm - time.time()
            if delay > 0:
                time.sleep(min(delay, 60 / rpm))
        file.truncate(0)
        file.write(str(time.time()))
        file.flush()


def batch_counter(token, total):
    completed = set()

    def report(sender, batch, **kwargs):
        # Repeated attempts for the same source lines replace the previous result.
        ids = {line.number for line in batch.originals}
        completed.difference_update(ids)
        completed.update(
            line.number
            for line in batch.translated
            if line.number in ids and (line.text or "").strip()
        )
        print(f"\n{token} {len(completed)}/{total}", flush=True)

    return report


@contextmanager
def provider_policy(params):
    import httpx
    from PySubtrans.Providers.Clients.CustomClient import CustomClient
    from PySubtrans.SubtitleTranslator import SubtitleTranslator
    from PySubtrans.TranslationClient import TranslationClient
    from whisperjav.translate import providers

    translate = SubtitleTranslator.TranslateSubtitles
    token = os.environ.pop("HEADLESS_PROGRESS_TOKEN", None)

    def track(client, subtitles):
        if not token or not subtitles:
            return translate(client, subtitles)
        report = batch_counter(token, subtitles.linecount)
        with client.events.batch_translated.connected_to(report, client):
            return translate(client, subtitles)

    retries = params.pop("max_retries")
    rpm = params.pop("rate_limit")
    path = Path(params.pop("rate_file"))
    send = httpx.HTTPTransport.handle_request

    # CustomClient builds a fixed body and drops top_p even when explicitly set.
    build = CustomClient._generate_request_body

    def sampling(client, request, temperature):
        body = build(client, request, temperature)
        if params.get("top_p") is not None:
            body["top_p"] = params["top_p"]
        return body

    def limited(transport, request):
        if rpm and request.method == "POST":
            pace(path, rpm)
        return send(transport, request)

    # translate_with_config does not forward the CLI's retry option. Scope
    # these hooks to this single-job process, including SDK transport retries.
    with (
        patch.object(
            providers, "missing_model_line_once", lambda *args, **kwargs: None
        ),
        patch.object(SubtitleTranslator, "TranslateSubtitles", track),
        patch.object(CustomClient, "_generate_request_body", sampling),
        patch.object(TranslationClient, "max_retries", property(lambda self: retries)),
        patch.object(httpx.HTTPTransport, "handle_request", limited),
    ):
        yield
