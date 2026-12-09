"""drop memory entries: the story ledger comes from the event log

Revision ID: 0015
Revises: 0014
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = '0015'
down_revision = '0014'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 记事条目不再单独存：故事账本从事件日志推出来（旧裁定里的记事条目也在事件里）
    op.execute("DROP INDEX IF EXISTS ix_memory_entry_game_id")
    op.execute("DROP TABLE IF EXISTS memory_entry")


def downgrade() -> None:
    op.create_table('memory_entry',
    sa.Column('id', sa.INTEGER(), nullable=False),
    sa.Column('game_id', sa.VARCHAR(), nullable=False),
    sa.Column('round_no', sa.INTEGER(), nullable=False),
    sa.Column('entities', sa.TEXT(), nullable=False),
    sa.Column('features', sa.TEXT(), nullable=False),
    sa.Column('text', sa.TEXT(), nullable=False),
    sa.Column('source_seq', sa.INTEGER(), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('memory_entry', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_memory_entry_game_id'), ['game_id'], unique=False)

