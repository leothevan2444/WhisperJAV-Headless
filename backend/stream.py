"""Single event-loop fan-out. Only committed task events carry replay cursors."""

import asyncio
import json
import logging
import time
from collections import OrderedDict

import uvicorn
from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import StreamingResponse

from .events import TASK_EVENTS
from .schema import TaskType, require

router = APIRouter()
VOLATILE = {
    "task.progress",
    "service.status",
    "scheduler.changed",
    "settings.changed",
    "resources.sample",
}
LIMIT = 1000
MAX_CURSOR = 2**63 - 1


def frame(data, seq=None):
    prefix = f"id: {seq}\n" if seq is not None else ""
    return (
        prefix
        + "event: "
        + data["event"]
        + "\ndata: "
        + json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        + "\n\n"
    ).encode()


class Listener:
    def __init__(self, names, filters, tag):
        self.names = names
        self.filters = filters
        self.tag = tag
        self.pending = OrderedDict()
        self.wake = asyncio.Event()
        self.closed = False

    def matches(self, data, fields):
        if data["event"] not in self.names or any(
            fields.get(k) != v for k, v in self.filters.items()
        ):
            return False
        if self.tag is None:
            return True
        return any(
            self.tag in tags if self.tag else not tags
            for tags in (fields.get("tags"), data.get("previous_tags"))
            if tags is not None
        )

    def close(self):
        self.closed = True
        self.pending.clear()
        self.wake.set()

    def offer(self, seq, data, fields, wire):
        if self.closed or not self.matches(data, fields):
            return
        key = seq if seq is not None else (data["event"], data.get("task_id"))
        if seq is not None:
            self.pending.pop(("task.progress", data["task_id"]), None)
        if len(self.pending) >= 128 and key not in self.pending:
            if seq is not None:
                self.close()
            return
        self.pending[key] = wire
        self.wake.set()

    def replay(self, db, after, head):
        if after is None or after == head:
            return [], None
        if after > head:
            return [], "invalid_cursor"
        if head - after > LIMIT:
            return [], "replay_limit"
        rows = db.rows(
            "SELECT seq,body FROM event_log WHERE seq>? AND seq<=? ORDER BY seq",
            after,
            head,
        )
        if len(rows) != head - after:
            return [], "history_unavailable"
        result = []
        for seq, body in rows:
            data = json.loads(body)
            if data["event"] == "task.deleted" and (
                self.tag is not None or self.filters.keys() - {"task_id"}
            ):
                return [], "history_unavailable"
            if self.matches(data, data):
                result.append(frame(data, seq))
        return result, None

    async def messages(self, request, after, head):
        state = request.app.state
        rt = state.runtime

        def active():
            return (
                not self.closed
                and rt.cfg.execution.sse_enabled
                and state.access.authorized(request)
            )

        if after is not None and head != after:
            # Leave SQLite connections available for task writers during reconnect bursts.
            async with state.hub.replays:
                if not active():
                    return
                replay, reason = await asyncio.to_thread(
                    self.replay, rt.db, after, head
                )
            if reason and active():
                yield frame(
                    dict(event="stream.reset", reason=reason, cursor=str(head)), head
                )
            for wire in replay:
                if not active():
                    return
                yield wire
            del replay
        if not active():
            return
        yield b"retry: 3000\n" + frame(
            dict(event="stream.ready", cursor=str(head)), head
        )
        last = time.monotonic()
        while active():
            if self.pending:
                yield self.pending.popitem(last=False)[1]
                last = time.monotonic()
            elif time.monotonic() - last >= 15:
                yield b": ping\n\n"
                last = time.monotonic()
            else:
                self.wake.clear()
                try:
                    await asyncio.wait_for(self.wake.wait(), 1)
                except TimeoutError:
                    pass


class Hub:
    def __init__(self):
        self.clients = set()
        self.replays = asyncio.Semaphore(3)
        self.stopping = False

    def close(self):
        self.stopping = True
        for client in self.clients:
            client.close()

    def publish(self, seq, data, fields=None):
        if self.clients:
            wire = frame(data, seq)
            for client in self.clients:
                client.offer(seq, data, fields or {}, wire)

    async def monitor(self, status):
        previous = {}
        while True:
            await asyncio.sleep(3)
            if not any(
                c.matches({"event": "service.status"}, {}) for c in self.clients
            ):
                previous = {}
                continue
            try:
                snapshot = await status()
                snapshot.pop("resources", None)
                # Free space fluctuates continuously. Only publish threshold changes.
                snapshot["disk"] = dict(blocked=snapshot["disk"]["blocked"])
                if snapshot != previous:
                    self.publish(None, dict(event="service.status", status=snapshot))
                    previous = snapshot
            except Exception:
                logging.exception("Cannot sample SSE status")


class EventStream(StreamingResponse):
    media_type = "text/event-stream"

    def __init__(self, hub, client, messages):
        self.hub = hub
        self.client = client
        super().__init__(
            messages,
            headers={
                "Cache-Control": "no-store, no-transform",
                "X-Accel-Buffering": "no",
            },
        )

    async def __call__(self, scope, receive, send):
        async def bounded(message):
            async with asyncio.timeout(5):
                await send(message)

        try:
            await super().__call__(scope, receive, bounded)
        except TimeoutError:
            self.client.close()
        finally:
            self.hub.clients.discard(self.client)
            await self.body_iterator.aclose()


@router.get(
    "/api/v1/events",
    response_class=EventStream,
    status_code=200,
    summary="订阅任务事件（SSE）",
    description="使用 Last-Event-ID 或 after 续订。事件类型、重放限制和恢复流程见 [调用指南](/docs/tasks)。",
)
async def subscribe(
    request: Request,
    task_id: str | None = None,
    client_id: str | None = None,
    task_type: TaskType | None = None,
    tag: str | None = None,
    event: list[str] | None = Query(None),
    after: int | None = Query(None, ge=0, le=MAX_CURSOR),
    last_event_id: int | None = Header(None, ge=0, le=MAX_CURSOR),
):
    state = request.app.state
    cfg = state.runtime.cfg.execution
    hub = state.hub
    require(cfg.sse_enabled and not hub.stopping, "事件订阅已关闭", 503)
    require(len(hub.clients) < cfg.sse_max_connections, "事件订阅连接数已达上限", 429)
    names = set(event) if event else TASK_EVENTS | (VOLATILE - {"resources.sample"})
    require(names <= TASK_EVENTS | VOLATILE, "未知事件")
    filters = {
        k: v
        for k, v in dict(
            task_id=task_id, client_id=client_id, task_type=task_type
        ).items()
        if v is not None
    }
    client = Listener(names, filters, tag)
    # No await between watermark and registration. All writers run on the same loop.
    head = state.runtime.db.rows(
        "SELECT coalesce((SELECT seq FROM sqlite_sequence WHERE name='event_log'),0)"
    )[0][0]
    cursor = last_event_id if last_event_id is not None else after
    response = EventStream(hub, client, client.messages(request, cursor, head))
    hub.clients.add(client)
    return response


class Server(uvicorn.Server):
    async def shutdown(self, sockets=None):
        # Uvicorn waits for open responses before starting lifespan shutdown.
        self.config.app.state.hub.close()
        await super().shutdown(sockets=sockets)
