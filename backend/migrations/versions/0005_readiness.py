"""Allow the runtime health check to read Alembic's revision."""

from alembic import op

revision = "0005"
down_revision = "0004"


def upgrade():
    op.execute("GRANT SELECT ON alembic_version TO kilo_runtime")


def downgrade():
    op.execute("REVOKE SELECT ON alembic_version FROM kilo_runtime")
