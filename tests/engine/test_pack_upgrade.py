"""规则书改了版（加减了字段）之后开局：审核通过时存下的老卡按新版整理，不会卡在状态校验上。"""

from __future__ import annotations

from smartkeeper.contracts import FieldDef, PatchOp
from tests.engine.harness import open_game, setup_table
from tests.fixtures import load_pack


def test_opening_upgrades_sheets_approved_under_an_older_rulebook() -> None:
    base = load_pack("single")
    tpl = base.templates[0]
    legacy = FieldDef(name="legacy", kind="number", required=False)
    fresh = FieldDef(name="fresh", kind="number", cls="runtime", initial="3")
    old = base.model_copy(
        update={
            "templates": (
                tpl.model_copy(update={"fields": (*tpl.fields, legacy)}),
                *base.templates[1:],
            )
        }
    )
    t = setup_table("single", 2, pack=old, start=False)
    ent = t.entities(t.players[0])[0]
    # 审核通过时卡上有 legacy；新版去掉 legacy、加了运行值 fresh
    st = t.engine.world_state(t.game_id)
    assert st["entities"][ent]["template"] == tpl.name  # type: ignore[index]
    t.engine.admin_patch(
        t.game_id,
        [PatchOp(op="add", path=f"/entities/{ent}/sheet/fields/legacy", value=7)],
    )
    new = base.model_copy(
        update={
            "templates": (
                tpl.model_copy(update={"fields": (*tpl.fields, fresh)}),
                *base.templates[1:],
            )
        }
    )
    v = t.packs.save_version(t.pack_id, new)
    t.engine._repo.update_game(t.game_id, rulepack_version=v.version)  # pyright: ignore[reportPrivateUsage]
    open_game(t)
    fields = t.engine.world_state(t.game_id)["entities"][ent]["sheet"]["fields"]  # type: ignore[index]
    assert "legacy" not in fields  # type: ignore[operator]
    assert fields["fresh"] == 3  # type: ignore[index]


def test_a_sheet_saved_under_an_older_rulebook_can_still_be_submitted() -> None:
    """角色库里、导出的文件里的旧卡还带着规则书删掉的字段：提交时直接丢掉，存下来的是新版。"""
    from tests.engine.harness import sheets_for

    t = setup_table("single", 1, start=False)
    pid = t.players[0]
    old = sheets_for(t.pack, 0)
    stale = [
        x.model_copy(
            update={
                "sheet": x.sheet.model_copy(update={"fields": {**x.sheet.fields, "can_fly": False}})
            }
        )
        for x in old
    ]
    t.engine.submit_character(pid, stale)
    sub = [e for e in t.engine.view_for(t.game_id, pid) if e.type == "character_submitted"][-1]
    assert "retired_field" not in str(sub.payload)


def test_an_opening_that_leaves_a_player_character_without_a_position_is_refused() -> None:
    """KP 的开场没给位置（例如输出坏了、positions 丢了）：拒绝，不能开出一局地图上没有人的游戏。"""
    import pytest

    from smartkeeper.contracts import Opening, ValidationFailed

    t = setup_table("single", 1, start=False)
    opening = Opening(broadcast="b", messages={t.players[0]: "m"})
    with pytest.raises(ValidationFailed) as err:
        t.engine.start_game(t.game_id, opening)
    assert err.value.code == "opening.missing_position"
    assert t.engine.game(t.game_id).status == "characters"
