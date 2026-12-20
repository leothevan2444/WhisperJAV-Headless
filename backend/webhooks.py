"""Transactional event outbox and one independent HTTP delivery worker."""

import asyncio
import hmac
import http.client
import json
import logging
import time
import uuid
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request
from pydantic import Field, HttpUrl, SecretStr

from .auth import require_admin
from .schema import Strict, require

EVENTS = (
    "task.started",
    "transcription.completed",
    "translation.completed",
    "task.succeeded",
    "task.failed",
    "task.canceled",
)
router = APIRouter(
    prefix="/api/v1/admin/webhooks",
    dependencies=[Depends(require_admin)],
    tags=["Webhook"],
)


class Hook(Strict):
    name: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,48}$")
    url: HttpUrl
    enabled: bool = False
    automatic: bool = False
    secret: SecretStr | None = None
    events: list[str] = Field(min_length=1, max_length=len(EVENTS))


def targets(db):
    return [
        dict(name=n, automatic=bool(auto))
        for n, auto in db.rows(
            "SELECT name,automatic FROM hooks WHERE enabled=1 ORDER BY name"
        )
    ]


@router.get("")
async def configuration(request: Request):
    db = request.app.state.runtime.db
    hooks = [
        dict(
            name=name,
            url=url,
            enabled=bool(enabled),
            automatic=bool(auto),
            events=json.loads(events),
        )
        for name, url, enabled, auto, events in db.rows(
            "SELECT name,url,enabled,automatic,events FROM hooks ORDER BY name"
        )
    ]
    records = [
        dict(
            id=i,
            task_id=t,
            name=n,
            event=e,
            created=at,
            tries=count,
            result=result,
            next_try=due,
        )
        for i, t, n, e, at, count, result, due in db.rows(
            "SELECT id,task,name,event,created,tries,result,due FROM deliveries ORDER BY rowid DESC LIMIT 100"
        )
    ]
    return dict(hooks=hooks, events=EVENTS, records=records)


@router.put("")
async def save(request: Request, body: Hook):
    db = request.app.state.runtime.db
    u = body.url
    require(
        not (u.username or u.password or u.query or u.fragment),
        "地址不能包含凭据、查询参数或片段",
    )
    require(set(body.events) <= set(EVENTS), "未知事件")
    with db.db.begin() as c:
        before = c.exec_driver_sql(
            "SELECT version,url,secret,enabled FROM hooks WHERE name=?", (body.name,)
        ).first()
        same = before and before[1] == str(u)
        secret = (
            body.secret.get_secret_value()
            if body.secret
            else (before[2] if same else "")
        )
        require(
            16 <= len(secret.strip()) <= 512,
            "请设置 16 至 512 个字符的签名密钥，修改地址时须重新提供",
        )
        version = before[0] if same and before[3] == body.enabled else uuid.uuid4().hex
        c.exec_driver_sql(
            "INSERT OR REPLACE INTO hooks VALUES (?,?,?,?,?,?,?)",
            (
                body.name,
                version,
                str(u),
                secret,
                body.enabled,
                body.automatic,
                json.dumps(body.events),
            ),
        )
        c.exec_driver_sql(
            "UPDATE deliveries SET due=NULL,result='disabled' WHERE name=? AND version<>? AND due IS NOT NULL",
            (body.name, version),
        )
    request.app.state.runtime.hooks_revision += 1
    return await configuration(request)


@router.delete("/{name}")
async def remove(name: str, request: Request):
    with request.app.state.runtime.db.db.begin() as c:
        c.exec_driver_sql("DELETE FROM hooks WHERE name=?", (name,))
        c.exec_driver_sql(
            "UPDATE deliveries SET due=NULL,result='disabled' WHERE name=? AND due IS NOT NULL",
            (name,),
        )
    request.app.state.runtime.hooks_revision += 1
    return await configuration(request)


def subscriptions(c, names):
    rows = c.exec_driver_sql(
        "SELECT name,version,automatic FROM hooks WHERE enabled=1"
    ).fetchall()
    selected = {n: v for n, v, auto in rows if (auto if names is None else n in names)}
    require(names is None or set(selected) == set(names), "Webhook 不存在或未启用")
    return selected


def enqueue(c, t, previous, first):
    if not t.get("subscriptions"):
        return
    events = []
    if first:
        events.append("task.started")
    if previous == "running" and t["stage"] == "waiting_translation":
        events.append("transcription.completed")
    status = t["status"]
    if status in ("succeeded", "failed", "canceled") and previous != status:
        if status == "succeeded":
            events.append(
                "translation.completed"
                if "translation" in t["progress"]
                else "transcription.completed"
            )
        events.append("task." + status)
    if not events:
        return
    for name, version, allowed in c.exec_driver_sql(
        "SELECT name,version,events FROM hooks WHERE enabled=1"
    ):
        if t["subscriptions"].get(name) != version:
            continue
        for event in events:
            if event not in json.loads(allowed):
                continue
            uid = uuid.uuid4().hex
            now = time.time()
            payload = dict(
                event_id=uid,
                event=event,
                task_id=t["id"],
                attempt=t["attempt"],
                status=status,
                stage=t["stage"],
                task_type=t["task_type"],
                client_id=t["request"].get("client_id"),
                tags=t["tags"],
                error=t.get("error"),
                artifacts=t["artifacts"],
            )
            c.exec_driver_sql(
                "INSERT INTO deliveries(id,task,name,version,event,payload,created,due) VALUES(?,?,?,?,?,?,?,?)",
                (
                    uid,
                    t["id"],
                    name,
                    version,
                    event,
                    json.dumps(payload, ensure_ascii=False),
                    now,
                    now,
                ),
            )


def send(url, secret, payload, uid):
    u = urlsplit(url)
    cls = (
        http.client.HTTPSConnection
        if u.scheme == "https"
        else http.client.HTTPConnection
    )
    conn = cls(u.hostname, u.port, timeout=10)
    body = payload.encode()
    ts = str(int(time.time()))
    sig = hmac.digest(secret.encode(), ts.encode() + b"." + body, "sha256").hex()
    try:
        conn.request(
            "POST",
            u.path or "/",
            body,
            headers={
                "Content-Type": "application/json",
                "X-Webhook-ID": uid,
                "X-Webhook-Timestamp": ts,
                "X-Webhook-Signature": "sha256=" + sig,
            },
        )
        return conn.getresponse().status
    finally:
        conn.close()


async def deliver(db):
    rows = db.rows(
        """SELECT d.id,d.payload,d.tries,h.url,h.secret FROM deliveries d
        JOIN hooks h ON d.name=h.name AND d.version=h.version AND h.enabled=1
        WHERE d.due<=? ORDER BY d.due,d.rowid LIMIT 1""",
        time.time(),
    )
    if not rows:
        return False
    uid, payload, tries, url, secret = rows[0]
    try:
        code = await asyncio.to_thread(send, url, secret, payload, uid)
    except (OSError, ValueError, http.client.HTTPException):
        code = 0
    delays = (10, 60, 300, 1800)
    due = (
        None
        if 200 <= code < 300 or tries >= len(delays)
        else time.time() + delays[tries]
    )
    with db.db.begin() as c:
        c.exec_driver_sql(
            "UPDATE deliveries SET tries=tries+1,result=?,due=? WHERE id=? AND due IS NOT NULL",
            (str(code) if code else "network_error", due, uid),
        )
    return True


async def loop(db):
    while True:
        try:
            if await deliver(db):
                continue
        except Exception:
            logging.exception("Webhook delivery failed")
        await asyncio.sleep(1)
