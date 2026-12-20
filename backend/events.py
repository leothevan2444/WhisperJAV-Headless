"""One business event per transition, shared by the stream and Webhook outbox."""

import json
import time
import uuid
from datetime import datetime, timezone

from .webhooks import EVENTS, enqueue

TASK_EVENTS = {
    *EVENTS,
    "task.created",
    "task.stage_changed",
    "task.updated",
    "task.paused",
    "task.resumed",
    "task.retried",
    "task.deleted",
}


def transitions(t, previous, old_stage, first):
    status = t["status"]
    if previous is None:
        yield "task.created"
    elif status == "queued" and previous in ("failed", "canceled"):
        yield "task.retried"
    elif first:
        yield "task.started"
    elif status in ("succeeded", "failed", "canceled") and previous != status:
        if status == "succeeded":
            yield (
                "translation.completed"
                if "translation" in t["progress"]
                else "transcription.completed"
            )
        yield "task." + status
    elif old_stage != t["stage"]:
        if previous == "running" and t["stage"] == "waiting_translation":
            yield "transcription.completed"
        yield "task.stage_changed"
    else:
        yield "task.updated"


def identity(t):
    return dict(
        task_id=t["id"],
        task_type=t["task_type"],
        client_id=t["request"].get("client_id"),
        tags=t.get("tags", []),
        attempt=t["attempt"],
        status=t["status"],
        stage=t["stage"],
    )


def record(c, pending, t, event, **extra):
    at = time.time()
    data = dict(
        event_id=uuid.uuid4().hex,
        event=event,
        task_id=t["id"],
        occurred_at=datetime.fromtimestamp(at, timezone.utc).isoformat(),
    )
    if event == "task.deleted":
        c.exec_driver_sql("DELETE FROM event_log WHERE task=?", (t["id"],))
    else:
        data.update(
            identity(t), error=t.get("error"), artifacts=t["artifacts"], **extra
        )
    body = json.dumps(data, ensure_ascii=False)
    seq = c.exec_driver_sql(
        "INSERT INTO event_log(task,created,body) VALUES(?,?,?)", (t["id"], at, body)
    ).lastrowid
    if event in EVENTS and t.get("subscriptions"):
        enqueue(c, t, event, body, at)
    pending.append((seq, data, identity(t)))
