import fcntl
import json
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, event

from .events import identity, record, transitions
from .progress import initial, snapshot
from .schema import require
from .webhooks import subscriptions

FINAL = {"failed", "succeeded", "canceled"}


def now():
    return datetime.now(timezone.utc).isoformat()


def dump(x):
    return json.dumps(x, ensure_ascii=False)


class Store:
    def __init__(self, root):
        self.tag_revision = 0
        self.publish = None
        root.mkdir(parents=True, exist_ok=True)
        self.lock = (root / "scheduler.lock").open("a")
        fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.db = create_engine("sqlite:///" + str(root / "headless.db"))

        @event.listens_for(self.db, "connect")
        def setup(conn, _):
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=5000")

        cfg = Config()
        cfg.set_main_option(
            "script_location", str(Path(__file__).parent / "migrations")
        )
        with self.db.begin() as c:
            cfg.attributes["connection"] = c
            command.upgrade(cfg, "head")

    @contextmanager
    def transaction(self):
        pending = []
        with self.db.begin() as c:
            yield c, pending
        if self.publish:
            for seq, data, fields in pending:
                self.publish(seq, data, fields)

    def close(self):
        self.db.dispose()
        self.lock.close()

    def rows(self, sql, *params):
        with self.db.connect() as c:
            return c.exec_driver_sql(sql, params).fetchall()

    def get(self, id):
        rows = self.rows("SELECT body FROM tasks WHERE id=?", id)
        require(rows, "任务不存在", 404)
        return self.task(rows[0][0])

    @staticmethod
    def task(body):
        task = json.loads(body)
        task.setdefault("tags", [])
        return task

    def tag_counts(self):
        rows = self.rows("""SELECT j.value,COUNT(*) FROM tasks t
            LEFT JOIN json_each(t.body,'$.tags') j ON true
            GROUP BY j.value ORDER BY j.value COLLATE NOCASE,j.value""")
        return dict(
            untagged=sum(n for name, n in rows if name is None),
            items=[dict(name=name, count=n) for name, n in rows if name is not None],
        )

    def edit_tags(self, id, body):
        with self.transaction() as (c, pending):
            row = c.exec_driver_sql("SELECT body FROM tasks WHERE id=?", (id,)).first()
            require(row, "任务不存在", 404)
            t = self.task(row[0])
            require(
                body.expected_tags is None or body.expected_tags == t["tags"],
                "标签已被其他客户端修改，请重新打开编辑窗口",
                409,
            )
            self.tag_revision += 1
            record(
                c,
                pending,
                t | {"tags": body.tags},
                "task.updated",
                previous_tags=t["tags"],
            )
            t["tags"] = body.tags
            c.exec_driver_sql("UPDATE tasks SET body=? WHERE id=?", (dump(t), id))
        return t

    def adjust(self, id, change):
        t = self.get(id)
        require(t["status"] == "queued", "只能调整等待中的任务", 409)
        action = change.action
        if action in ("pause", "resume"):
            t["held"] = action == "pause"
        else:
            t.pop("front", None)
            if action == "priority":
                require(change.priority is not None, "需要指定优先级")
                t["priority"] = change.priority
            elif action == "front":
                t.update(priority=100, front=-time.time_ns())
            else:
                t.update(priority=-100, queued_at=now())
        with self.transaction() as (c, pending):
            result = c.exec_driver_sql(
                "UPDATE tasks SET priority=?, queued_at=?,body=? WHERE id=? AND status='queued'",
                (t["priority"], t["queued_at"], dump(t), id),
            )
            require(result.rowcount, "任务已开始", 409)
            record(
                c,
                pending,
                t,
                {"pause": "task.paused", "resume": "task.resumed"}.get(
                    action, "task.updated"
                ),
                priority=t["priority"],
                held=t.get("held", False),
            )
        return t

    def related(self, id, table):
        return [
            json.loads(r[0])
            for r in self.rows(
                f"SELECT body FROM task_{table} WHERE task=? ORDER BY seq", id
            )
        ]

    def history_rows(self, since=None, recent=False):
        condition = (
            "status='succeeded' ORDER BY ended_at DESC LIMIT 64"
            if recent
            else "ended_at IS NOT NULL AND (? IS NULL OR ended_at>=?)"
        )
        body = (
            "t.body"
            if recent
            else """json_set(t.body,'$.usage',(
            SELECT json_group_array(json_object('phase',phase,'data',json(body)))
            FROM resource_usage WHERE task=t.id AND attempt=json_extract(t.body,'$.attempt')
        ))"""
        )
        return self.rows(
            f"""
            SELECT {body}, (
                SELECT json_group_array(json_array(json_extract(body,'$.at'),
                    json_extract(body,'$.status'), json_extract(body,'$.stage')))
                FROM (SELECT body FROM task_events WHERE task=t.id
                      AND attempt=json_extract(t.body,'$.attempt') ORDER BY seq)
            )
            FROM (SELECT id,body FROM tasks WHERE {condition}) t
        """,
            *(() if recent else (since, since)),
        )

    def performance_history(self):
        for body, events in self.history_rows(recent=True):
            points = json.loads(events)
            durations = {}
            for (start, status, stage), (end, _, _) in zip(points, points[1:]):
                if status == "running":
                    delta = (
                        datetime.fromisoformat(end) - datetime.fromisoformat(start)
                    ).total_seconds()
                    durations[stage] = durations.get(stage, 0) + max(0, delta)
            t = json.loads(body)
            if "elapsed_seconds" in t["progress"]:
                yield t, durations

    def pending(self):
        return [
            json.loads(r[0])
            for r in self.rows(
                "SELECT body FROM tasks WHERE status NOT IN ('succeeded','failed','canceled') ORDER BY priority DESC,coalesce(json_extract(body,'$.front'),0),queued_at,seq"
            )
        ]

    def counts(self):
        return dict(self.rows("SELECT status,count(*) FROM tasks GROUP BY status"))

    def by_type(self):
        return dict(
            self.rows(
                "SELECT json_extract(body,'$.task_type'),count(*) FROM tasks GROUP BY 1"
            )
        )

    def waiting(self):
        return dict(
            self.rows("""SELECT CASE WHEN json_extract(body,'$.stage')='waiting_translation'
            THEN 'translation' ELSE json_extract(body,'$.effective.device') END,count(*)
            FROM tasks WHERE status='queued' GROUP BY 1""")
        )

    def tasks(
        self,
        status,
        limit,
        offset,
        search,
        sort,
        descending,
        task_type,
        tag=None,
        task_id=None,
        client_id=None,
    ):
        columns = {
            "created_at": "seq",
            "task_type": "json_extract(body,'$.task_type')",
            "priority": "priority",
            "status": "status",
            "name": "json_extract(body,'$.input_name') COLLATE NOCASE",
            "pipeline": "json_extract(body,'$.effective.pipeline')",
            "model": "coalesce(json_extract(body,'$.effective.model'),json_extract(body,'$.request.translation.model'))",
            "device": "json_extract(body,'$.effective.device')",
            "language": "json_extract(body,'$.effective.language')",
            "stage": "json_extract(body,'$.stage')",
        }
        require(sort in columns, "排序列无效")
        where = " WHERE (? IS NULL OR status=?)"
        args = [status, status]
        if task_id is not None:
            where += " AND id=?"
            args.append(task_id)
        if client_id is not None:
            where += " AND json_extract(body,'$.request.client_id')=?"
            args.append(client_id)
        if task_type:
            where += " AND json_extract(body,'$.task_type')=?"
            args.append(task_type)
        if tag is not None:
            if tag:
                where += " AND EXISTS (SELECT 1 FROM json_each(tasks.body,'$.tags') j WHERE j.value=?)"
                args.append(tag)
            else:
                where += " AND COALESCE(json_array_length(body,'$.tags'),0)=0"
        if term := search.strip():
            where += """ AND (instr(lower(json_extract(body,'$.input_name')),lower(?))
                OR instr(lower(id),lower(?))
                OR instr(lower(json_extract(body,'$.request.client_id')),lower(?))
                OR EXISTS (SELECT 1 FROM json_each(tasks.body,'$.tags') j WHERE instr(lower(j.value),lower(?))))"""
            args.extend([term] * 4)
        order = columns[sort] + (" DESC" if descending else " ASC")
        total = self.rows("SELECT count(*) FROM tasks" + where, *args)[0][0]
        rows = self.rows(
            "SELECT body FROM tasks"
            + where
            + f" ORDER BY {order},seq DESC LIMIT ? OFFSET ?",
            *args,
            limit,
            offset,
        )
        return total, [self.task(r[0]) for r in rows]

    def existing(self, key, digest):
        if not key:
            return None
        rows = self.rows("SELECT digest,task FROM idempotency_keys WHERE key=?", key)
        if rows:
            require(digest == rows[0][0], "幂等键已用于其他请求", 409)
            return self.get(rows[0][1])

    def create(
        self,
        id,
        q,
        e,
        input_name,
        key,
        digest,
        *,
        task_type="transcribe",
        source_task_id=None,
    ):
        ts = now()
        t = dict(
            id=id,
            task_type=task_type,
            source_task_id=source_task_id,
            created_at=ts,
            queued_at=ts,
            priority=q.priority,
            request=q.model_dump(exclude={"tags"}),
            tags=q.tags,
            effective=e,
            input_name=input_name,
            attempt=1,
            artifacts=[],
            warnings=[],
        )
        with self.transaction() as (c, pending):
            c.exec_driver_sql(
                "INSERT INTO tasks(id,status,priority,created_at,queued_at,body) VALUES(?,?,?,?,?,?)",
                (id, "queued", q.priority, ts, ts, "{}"),
            )
            if key:
                c.exec_driver_sql(
                    "INSERT INTO idempotency_keys VALUES(?,?,?)", (key, digest, id)
                )
            self.tag_revision += 1
            t["subscriptions"] = subscriptions(c, q.webhooks)
            self.write(
                c,
                pending,
                t,
                "queued",
                "waiting_translation" if task_type == "translate" else "queued",
            )
        return t

    def write(self, c, pending, t, status, stage, **kw):
        ts = now()
        previous = t.get("status")
        if (
            previous == "running"
            and t["stage"] in ("transcribing", "translating")
            and stage != t["stage"]
        ):
            key = "translation" if t["stage"] == "translating" else "transcription"
            sample = t["progress"].get(key, {}).get("timing_sample")
            if sample:
                sample.setdefault("end", datetime.fromisoformat(ts).timestamp())
        first = status == "running" and not t["started_at"]
        if status != "queued":
            t.pop("front", None)
            t.pop("held", None)
        if status == "queued" and t.get("status") != "running":
            t.update(
                error=None,
                started_at=None,
                ended_at=None,
                exit_code=None,
                progress=initial(t, stage),
            )
        if status in FINAL:
            t["ended_at"] = ts
        elif status == "queued":
            t["queued_at"] = ts
        if status == "running" and not t["started_at"]:
            t["started_at"] = ts
        if status == "running" and "elapsed_seconds" not in t["progress"]:
            t["progress"] = initial(t, t["stage"])
        p = t["progress"]
        if stage != t.get("stage") or status != "running":
            p["eta_seconds"] = None
        p["percent"] = 100 if status == "succeeded" else None
        if stage in ("transcribing", "translating") and status == "running":
            p["percent"] = p.get(
                "translation" if stage == "translating" else "transcription", {}
            ).get("percent")
        old_stage = t.get("stage")
        t.update(kw, status=status, stage=stage)
        snapshot(t)
        for name in transitions(t, previous, old_stage, first):
            record(c, pending, t, name)
        c.exec_driver_sql(
            "UPDATE tasks SET status=?,queued_at=?,ended_at=?,body=? WHERE id=?",
            (status, t["queued_at"], t["ended_at"], dump(t), t["id"]),
        )
        params = (t["id"], t["attempt"])
        attempt = {
            k: t.get(k)
            for k in (
                "attempt",
                "started_at",
                "ended_at",
                "status",
                "stage",
                "error",
                "exit_code",
                "warnings",
                "effective",
            )
        }
        c.exec_driver_sql(
            "INSERT INTO task_attempts(task,attempt,body) VALUES (?,?,?) ON CONFLICT(task,attempt) DO UPDATE SET body=excluded.body",
            (*params, dump(attempt)),
        )
        c.exec_driver_sql(
            "INSERT INTO task_events(task,attempt,body) VALUES(?,?,?)",
            (
                *params,
                dump(
                    dict(
                        at=ts,
                        attempt=t["attempt"],
                        status=status,
                        stage=stage,
                        error=t.get("error"),
                        progress=t["progress"],
                    )
                ),
            ),
        )
        c.exec_driver_sql("DELETE FROM task_artifacts WHERE task=?", (t["id"],))
        for a in t["artifacts"]:
            c.exec_driver_sql(
                "INSERT INTO task_artifacts(task,attempt,body) VALUES(?,?,?)",
                (t["id"], a["attempt"], dump(a)),
            )

    def set(self, t, status, stage, **kw):
        with self.transaction() as (c, pending):
            self.write(c, pending, t, status, stage, **kw)

    def save_progress(self, t):
        # Keep frequent samples out of event history and artifact rewrites.
        p = t["progress"]
        p["percent"] = p[
            "translation" if t["stage"] == "translating" else "transcription"
        ]["percent"]
        with self.db.begin() as c:
            saved = c.exec_driver_sql(
                "UPDATE tasks SET body=? WHERE id=? AND status='running'",
                (dump(snapshot(t)), t["id"]),
            )

        if saved.rowcount and self.publish:
            fields = identity(t)
            self.publish(
                None,
                dict(
                    event="task.progress",
                    **fields,
                    progress=json.loads(dump(t["progress"])),
                ),
                fields,
            )

    def claim(self, t, status, stage):
        with self.transaction() as (c, pending):
            got = c.exec_driver_sql(
                "UPDATE tasks SET status=? WHERE id=? AND status=? AND body=?",
                (status, t["id"], t["status"], dump(t)),
            ).rowcount
            if got:
                self.write(c, pending, t, status, stage)
            return bool(got)

    def delete(self, id):
        self.tag_revision += 1
        with self.transaction() as (c, pending):
            row = c.exec_driver_sql("SELECT body FROM tasks WHERE id=?", (id,)).first()
            if row:
                record(c, pending, self.task(row[0]), "task.deleted")
                c.exec_driver_sql("DELETE FROM tasks WHERE id=?", (id,))
