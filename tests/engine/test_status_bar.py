"""状态栏：游戏页上自己角色名下面一直显示的几项（规则包里标了 status 的字段和推导值）。"""

from __future__ import annotations

from smartkeeper.contracts import RulePack
from tests.engine.harness import setup_table
from tests.fixtures import load_pack


def flagged(pack: RulePack, names: set[str]) -> RulePack:
    """把这些字段、推导值标上 status（notes 另外标上，它是隐藏的，不该出现）。"""
    tpl = pack.templates[0]
    fields = tuple(
        f.model_copy(update={"status": f.name in names or f.name == "notes"}) for f in tpl.fields
    )
    derived = tuple(d.model_copy(update={"status": d.name in names}) for d in tpl.derived)
    tpl = tpl.model_copy(update={"fields": fields, "derived": derived})
    return pack.model_copy(update={"templates": (tpl, *pack.templates[1:])})


def status(pack: RulePack | None = None) -> list[tuple[str, object, float | None]]:
    t = setup_table("single", 1, pack=pack)
    me = t.engine.scene(t.game_id, t.players[0]).entities[0]
    return [(s.name, s.value, s.max) for s in me.status]


def test_without_flags_bounded_runtime_values_are_shown_with_their_max() -> None:
    [(name, value, top)] = status()
    assert name == "hp" and top is not None and value == top


def test_flagged_fields_and_derived_values_in_template_order() -> None:
    pack = flagged(load_pack("single"), {"per", "can_fly", "move_speed"})
    got = status(pack)
    # can_fly 是“否”：不显示；hp 没标：标了别的就不再默认显示；notes 是隐藏的
    assert [n for n, _, _ in got] == ["per", "move_speed"]
    assert all(top is None for _, _, top in got)
