"""drop the lore: the rulepack's setting graph is the only background setting

Revision ID: 0016
Revises: 0015
"""

from __future__ import annotations

import json

import sqlalchemy as sa
from alembic import op


revision = '0016'
down_revision = '0015'
branch_labels = None
depends_on = None

TABLES = ('rule_pack_version', 'rule_pack_draft')


def upgrade() -> None:
    # 资料库删了（设定图谱代替）：已存的规则包版本和草稿里的资料库条目去掉，否则读不出来
    conn = op.get_bind()
    for table in TABLES:
        t = sa.table(table, sa.column('pack_id', sa.String), sa.column('body', sa.Text))
        has_version = table == 'rule_pack_version'
        cols = [t.c.pack_id, t.c.body]
        if has_version:
            t.append_column(sa.column('version', sa.Integer))
            cols.append(t.c.version)
        for row in conn.execute(sa.select(*cols)).fetchall():
            body = json.loads(row.body)
            if not isinstance(body, dict) or 'lore' not in body:
                continue
            body.pop('lore')
            where = t.c.pack_id == row.pack_id
            if has_version:
                where = sa.and_(where, t.c.version == row.version)
            conn.execute(t.update().where(where).values(body=json.dumps(body, ensure_ascii=False)))


def downgrade() -> None:
    # 资料库的内容去掉了就回不来；旧代码读没有 lore 的规则包照样能读（默认空）
    pass
