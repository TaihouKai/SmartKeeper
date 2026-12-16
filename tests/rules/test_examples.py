"""随项目发的示例规则包：启动时同步进数据库。"""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlalchemy as sa

from smartkeeper.rules import RulesService, SqlRulePackStore, sync_examples
from tests.fixtures import load_pack, pack_text


@pytest.fixture
def store() -> SqlRulePackStore:
    return SqlRulePackStore(sa.create_engine("sqlite://"), RulesService())


def _ship(root: Path, name: str, text: str) -> None:
    (root / name).mkdir(parents=True, exist_ok=True)
    (root / name / "pack.json").write_text(text, encoding="utf-8")


def test_an_example_is_added_once_and_marked(store: SqlRulePackStore, tmp_path: Path) -> None:
    _ship(tmp_path, "demo", pack_text("single"))
    assert sync_examples(store, tmp_path) == {"demo": 1}
    assert sync_examples(store, tmp_path) == {}
    [info] = store.list_packs()
    assert info.example and info.versions == (1,)


def test_a_changed_file_becomes_a_new_version(store: SqlRulePackStore, tmp_path: Path) -> None:
    _ship(tmp_path, "demo", pack_text("single"))
    sync_examples(store, tmp_path)
    changed = pack_text("single").replace(load_pack("single").rules_text, "changed", 1)
    _ship(tmp_path, "demo", changed)
    assert sync_examples(store, tmp_path) == {"demo": 2}
    [info] = store.list_packs()
    assert store.get_version(info.pack_id, 2).pack.rules_text == "changed"
    assert store.get_version(info.pack_id, 1).pack.rules_text != "changed"


def test_an_admins_own_version_is_left_alone_until_the_file_changes(
    store: SqlRulePackStore, tmp_path: Path
) -> None:
    _ship(tmp_path, "demo", pack_text("single"))
    sync_examples(store, tmp_path)
    [info] = store.list_packs()
    mine = load_pack("single").model_copy(update={"rules_text": "mine"})
    store.save_version(info.pack_id, mine)
    assert sync_examples(store, tmp_path) == {}
    assert store.list_packs()[0].versions == (1, 2)


def test_a_pack_imported_by_hand_is_taken_over(store: SqlRulePackStore, tmp_path: Path) -> None:
    pid = store.create_pack(load_pack("single").world.name)
    store.save_version(pid, load_pack("single"))
    _ship(tmp_path, "demo", pack_text("single"))
    assert sync_examples(store, tmp_path) == {}  # 内容一样，不多存一个版本
    [info] = store.list_packs()
    assert info.pack_id == pid and info.example


def test_a_broken_file_is_skipped(store: SqlRulePackStore, tmp_path: Path) -> None:
    _ship(tmp_path, "bad", "not json")
    _ship(tmp_path, "demo", pack_text("single"))
    assert sync_examples(store, tmp_path) == {"demo": 1}
    assert sync_examples(store, tmp_path / "missing") == {}
