"""Add project opt-in for running scenarios in scheduled checks.

Revision ID: 20261219_0040
Revises: 20261218_0039
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261219_0040"
down_revision: str | Sequence[str] | None = "20261218_0039"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 정기 검사 때 시나리오도 함께 돌릴지. 기본은 꺼짐 — 켜지 않은 프로젝트의 정기 검사는
    # 지금처럼 가용성과 Lighthouse만 잰다
    # (docs/decisions/0006-scenarios-in-scheduled-checks.md).
    op.add_column(
        "projects",
        sa.Column(
            "scheduled_scenarios_enabled",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("projects", "scheduled_scenarios_enabled")
