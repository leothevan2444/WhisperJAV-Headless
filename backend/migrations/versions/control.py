from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade():
    op.execute("CREATE TABLE controls (name TEXT PRIMARY KEY, value TEXT NOT NULL)")
