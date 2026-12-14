"""0016 迁移：已存的规则包版本和草稿里的资料库条目去掉，去掉以后读得出来。"""

import json
from pathlib import Path

import sqlalchemy as sa
from alembic import command

from smartkeeper.contracts import RulePack
from smartkeeper.web.schema import alembic_config, migrate
from tests.fixtures import load_pack


def test_stored_packs_lose_their_lore(tmp_path: Path) -> None:
    db = sa.create_engine(f"sqlite:///{tmp_path / 'm.db'}")
    command.upgrade(alembic_config(db), "0015")
    body = json.loads(load_pack("single").model_dump_json())
    old = json.dumps({**body, "lore": [{"title": "t", "keys": ["k"], "content": "c"}]})
    with db.begin() as c:
        c.exec_driver_sql("INSERT INTO rule_pack (id, name, created_at) VALUES ('p', 'p', 'x')")
        c.exec_driver_sql(
            "INSERT INTO rule_pack_version (pack_id, version, body, created_at) VALUES ('p', 1, ?, 'x')",
            (old,),
        )
        c.exec_driver_sql(
            "INSERT INTO rule_pack_draft (pack_id, body, updated_at) VALUES ('p', ?, 'x')", (old,)
        )
    migrate(db)
    with db.connect() as c:
        bodies = [r[0] for r in c.exec_driver_sql("SELECT body FROM rule_pack_version")]
        bodies += [r[0] for r in c.exec_driver_sql("SELECT body FROM rule_pack_draft")]
    assert len(bodies) == 2
    for b in bodies:
        assert "lore" not in json.loads(b)
        RulePack.model_validate_json(b)
