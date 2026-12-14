from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade():
    op.execute("""CREATE TABLE access_settings(
        id INTEGER PRIMARY KEY CHECK(id=1),
        salt BLOB NOT NULL, password_hash BLOB NOT NULL,
        key_nonce BLOB NOT NULL)""")
