"""Add performance remeasurements to lighthouse results.

Revision ID: 20261218_0039
Revises: 20260728_0038
Create Date: 2026-12-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261218_0039"
down_revision: str | Sequence[str] | None = "20260728_0038"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 웹 성능이 평소 범위 아래로 나온 검사를 그 자리에서 다시 잰 값들. 기존 점수 컬럼은
    # 첫 측정 그대로 두고, 재측정은 회귀로 볼지 정하는 데만 쓴다
    # (docs/decisions/0005-confirm-regression-by-remeasuring.md).
    # nullable로 둔다 — NULL은 '다시 재지 않은 검사'다(의심되지 않은 검사와 과거 검사 전부).
    op.add_column(
        "lighthouse_results",
        sa.Column("performance_remeasurements", sa.JSON(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("lighthouse_results", "performance_remeasurements")
