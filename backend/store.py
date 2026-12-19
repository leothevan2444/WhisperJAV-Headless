import fcntl
import json
from datetime import datetime, timezone
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, event

from .progress import elapsed, initial
from .schema import require

FINAL = {"failed", "succeeded", "canceled"}


def now():
    return datetime.now(timezone.utc).isoformat()


def dump(x):
    return json.dumps(x, ensure_ascii=False)


class Store:
    def __init__(self, root):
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

    def close(self):
        self.db.dispose()
        self.lock.close()

    def rows(self, sql, *params):
        with self.db.connect() as c:
            return c.exec_driver_sql(sql, params).fetchall()

    def get(self, id):
        rows = self.rows("SELECT body FROM tasks WHERE id=?", id)
        require(rows, "任务不存在", 404)
        return json.loads(rows[0][0])

    def related(self, id, table):
        return [
            json.loads(r[0])
            for r in self.rows(
                f"SELECT body FROM task_{table} WHERE task=? ORDER BY seq", id
            )
        ]

    def pending(self):
        return [
            json.loads(r[0])
            for r in self.rows(
                "SELECT body FROM tasks WHERE status NOT IN ('succeeded','failed','canceled') ORDER BY priority DESC,queued_at,seq"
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

    def tasks(self, status, limit, offset, search, sort, descending, task_type):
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
        if task_type:
            where += " AND json_extract(body,'$.task_type')=?"
            args.append(task_type)
        if term := search.strip():
            where += """ AND (instr(lower(json_extract(body,'$.input_name')),lower(?))
                OR instr(lower(id),lower(?))
                OR instr(lower(json_extract(body,'$.request.client_id')),lower(?)))"""
            args.extend([term] * 3)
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
        return total, [json.loads(r[0]) for r in rows]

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
            request=q.model_dump(),
            effective=e,
            input_name=input_name,
            attempt=1,
            artifacts=[],
            warnings=[],
        )
        with self.db.begin() as c:
            c.exec_driver_sql(
                "INSERT INTO tasks(id,status,priority,created_at,queued_at,body) VALUES(?,?,?,?,?,?)",
                (id, "queued", q.priority, ts, ts, "{}"),
            )
            if key:
                c.exec_driver_sql(
                    "INSERT INTO idempotency_keys VALUES(?,?,?)", (key, digest, id)
                )
            self.write(
                c,
                t,
                "queued",
                "waiting_translation" if task_type == "translate" else "queued",
            )
        return t

    def write(self, c, t, status, stage, **kw):
        ts = now()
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
        t.update(kw, status=status, stage=stage)
        elapsed(t)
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
        with self.db.begin() as c:
            self.write(c, t, status, stage, **kw)

    def save_progress(self, t):
        # Keep frequent samples out of event history and artifact rewrites.
        p = t["progress"]
        p["percent"] = p[
            "translation" if t["stage"] == "translating" else "transcription"
        ]["percent"]
        with self.db.begin() as c:
            c.exec_driver_sql(
                "UPDATE tasks SET body=? WHERE id=? AND status='running'",
                (dump(elapsed(t)), t["id"]),
            )

    def claim(self, t, status, stage):
        with self.db.begin() as c:
            got = c.exec_driver_sql(
                "UPDATE tasks SET status=? WHERE id=? AND status=? AND body=?",
                (status, t["id"], t["status"], dump(t)),
            ).rowcount
            if got:
                self.write(c, t, status, stage)
            return bool(got)

    def delete(self, id):
        with self.db.begin() as c:
            c.exec_driver_sql("DELETE FROM tasks WHERE id=?", (id,))
