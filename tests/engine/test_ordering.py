"""不同角色之间的先后：“我先传话，她听完再出手”。后做的那一步先在原地等，等前一步做完再开始。"""

from __future__ import annotations

from typing import cast

import pytest

from smartkeeper.contracts import (
    ActionItem,
    FieldDef,
    GroupDef,
    Intent,
    JsonValue,
    PatchOp,
    ValidationFailed,
)
from smartkeeper.engine.timeline import schedule
from tests.engine.harness import setup_table
from tests.engine.test_timeline import magic_pack


def item(actor: str, act: int, after: tuple[int, ...] = ()) -> ActionItem:
    return ActionItem(actor=actor, verb="x", act_seconds=act, after=after)


def test_schedule_waits_for_another_characters_step() -> None:
    # 0：同伴出手（0 秒），要等 1：主角传话（5 秒）做完
    items = [item("ally", 0, (1,)), item("hero", 5)]
    order, waits = schedule(items, [0, 1], [0, 0], {0: 0, 1: 5})
    assert order == [1, 0] and waits == {1: 0, 0: 5}
    # 同一个角色后面的步骤跟着顺延
    items = [item("ally", 0, (2,)), item("ally", 3), item("hero", 5)]
    order, waits = schedule(items, [0, 1, 2], [0, 0, 0], {0: 0, 1: 3, 2: 5})
    assert order == [2, 0, 1] and waits == {2: 0, 0: 5, 1: 0}


def test_schedule_ignores_self_out_of_range_and_cycles() -> None:
    items = [item("a", 2, (0, 9)), item("b", 3, (0,))]
    _, waits = schedule(items, [0, 1], [0, 0], {0: 2, 1: 3})
    assert waits == {0: 0, 1: 2}
    # 互相等：先写的那条算，绕成圈的那条丢掉
    items = [item("a", 2, (1,)), item("b", 3, (0,))]
    order, waits = schedule(items, [0, 1], [0, 0], {0: 2, 1: 3})
    assert order == [1, 0] and waits == {1: 0, 0: 3}


def test_the_round_lasts_until_the_waiting_step_is_done() -> None:
    t = setup_table("multi", 1)
    e, g = t.engine, t.game_id
    leader, comp = t.entities(t.players[0])[:2]
    now = int(cast(int, e.world_state(g)["game_seconds"]))
    intent = Intent(items=(item(comp, 0, (1,)), item(leader, 5)))
    e.declare_action(t.players[0], "I tell them, then they strike.", intent)
    e.close_round(g)
    acts = e.activities(g)
    assert acts[comp].steps[0].wait == 5 and acts[comp].end == now + 5
    assert acts[leader].end == now + 5
    # 本轮到出手那一刻才结束（以前出手是 0 秒，本轮当场就结束，传话还没说完）
    assert e.round(g).ended_second == now + 5


def test_bad_order_is_rejected() -> None:
    t = setup_table("multi", 1)
    leader, comp = t.entities(t.players[0])[:2]
    with pytest.raises(ValidationFailed) as err:
        t.engine.declare_action(
            t.players[0], "bad", Intent(items=(item(leader, 1, (5,)), item(comp, 1)))
        )
    assert err.value.code == "action.bad_order"


def test_appearing_and_striking_in_the_same_round_can_still_be_dodged() -> None:
    """先关掉隐身再出手：出手那一刻已经现身，对方看得见，照常能应对（不算偷袭）。"""
    pack = magic_pack()
    tpl = pack.templates[0]
    gear = GroupDef(name="gear", fields=(FieldDef(name="level", kind="number"),), uses=True)
    pack = pack.model_copy(
        update={
            "templates": (
                tpl.model_copy(update={"groups": (*tpl.groups, gear)}),
                *pack.templates[1:],
            )
        }
    )
    t = setup_table("single", 2, pack=pack)
    e, g = t.engine, t.game_id
    a, b = (t.entities(p)[0] for p in t.players)
    cloak = {
        "name": "veil",
        "config": 'target = "self"',
        "toggle": True,
        "default_on": True,
        "bonus": "self.invisible = 1",
    }
    e.admin_patch(
        g,
        [
            PatchOp(op="replace", path=f"/entities/{a}/pos", value={"x": -80, "y": -40, "z": 0}),
            PatchOp(op="replace", path=f"/entities/{b}/pos", value={"x": -70, "y": -40, "z": 0}),
            PatchOp(
                op="add",
                path=f"/entities/{a}/sheet/groups/gear",
                value=cast(JsonValue, [{"name": "cloak", "fields": {"level": 1}, "uses": [cloak]}]),
            ),
        ],
    )
    e.refresh_handles(g)
    space = e._space(g)  # pyright: ignore[reportPrivateUsage]
    assert a not in space.perceived_by(b)  # 隐身着，b 看不见 a
    t.declare_all()
    e.close_round(g)
    e.begin_plan(g)
    # 不先现身：偷袭，b 应对不了
    sneak = e.use_entry(g, a, "bolt", b, {}, "sneak")
    assert sneak.payload["unseen"] is True
    e.begin_plan(g)
    e.use_entry(g, a, "cloak/veil", None, {}, "appear")
    strike = e.use_entry(g, a, "bolt", b, {}, "strike")
    assert strike.payload["unseen"] is False
