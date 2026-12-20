from alembic import op

revision = "0006"
down_revision = "0005"


def upgrade():
    op.execute("""CREATE TABLE event_log (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, task TEXT NOT NULL,
        created REAL NOT NULL, body TEXT NOT NULL)""")
    op.execute("CREATE INDEX event_task ON event_log(task)")
    op.execute("CREATE INDEX event_created ON event_log(created)")
