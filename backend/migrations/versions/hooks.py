from alembic import op

revision = "0004"
down_revision = "0003"


def upgrade():
    op.execute("""CREATE TABLE hooks(
        name TEXT PRIMARY KEY, version TEXT NOT NULL, url TEXT NOT NULL,
        secret TEXT NOT NULL, enabled INTEGER NOT NULL, automatic INTEGER NOT NULL, events TEXT NOT NULL)""")
    op.execute("""CREATE TABLE deliveries(
        id TEXT PRIMARY KEY, task TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
        name TEXT NOT NULL, version TEXT NOT NULL, event TEXT NOT NULL, payload TEXT NOT NULL,
        created REAL NOT NULL, due REAL, tries INTEGER DEFAULT 0, result TEXT DEFAULT 'pending')""")
    op.execute("CREATE INDEX deliveries_due ON deliveries(due)")
    op.execute("CREATE INDEX deliveries_task ON deliveries(task)")
