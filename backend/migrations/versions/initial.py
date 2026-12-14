from alembic import op

revision = "0001"
down_revision = None


def upgrade():
    op.execute("""CREATE TABLE tasks(
 seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL,
 status TEXT NOT NULL, priority INTEGER NOT NULL, queued_at TEXT NOT NULL,
 created_at TEXT NOT NULL, ended_at TEXT, body TEXT NOT NULL)""")
    op.execute("CREATE INDEX queue ON tasks(status, priority DESC,queued_at,seq)")
    for table in ("task_attempts", "task_events", "task_artifacts"):
        op.execute(f"""CREATE TABLE {table}(
   seq INTEGER PRIMARY KEY AUTOINCREMENT, task TEXT REFERENCES tasks(id) ON DELETE CASCADE,
   attempt INTEGER NOT NULL, body TEXT NOT NULL)""")
        op.execute(f"CREATE INDEX {table}_key ON {table}(task,attempt)")
    op.execute("CREATE UNIQUE INDEX attempts ON task_attempts(task,attempt)")
    op.execute("""CREATE TABLE idempotency_keys(
  key TEXT PRIMARY KEY, digest TEXT NOT NULL, task TEXT REFERENCES tasks(id) ON DELETE CASCADE)""")
