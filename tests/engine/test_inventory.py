"""物品栏：物品只能通过玩家自己本轮的行动得到；找到的交通工具停在原地、只有他看得见；
少了东西要写原因；KP 不能用 state_patch 改玩家的物品栏，也不能往别人包里塞。"""

from __future__ import annotations

from typing import Any, cast

import pytest

from smartkeeper.contracts import (
    ActionItem,
    Adjudication,
    Intent,
    PatchOp,
    RulePack,
    ValidationFailed,
    VehicleDef,
)
from tests.engine.harness import Table, setup_table
from tests.fixtures import load_pack

CAR = VehicleDef(kind="car", label="Car", speed="1000", seats="3")


def pack() -> RulePack:
    return load_pack("single").model_copy(update={"vehicles": (CAR,)})


def act(t: Table, pid: str, text: str, seconds: int = 60) -> None:
    """玩家声明一条行动。"""
    ent = t.entities(pid)[0]
    item = ActionItem(actor=ent, verb="search", detail=text, act_seconds=seconds)
    t.engine.declare_action(pid, text, Intent(items=(item,)))


def step(t: Table, pid: str) -> str:
    """收集结束后，这个玩家那条行动的条目 id。"""
    return t.engine.activities(t.game_id)[t.entities(pid)[0]].steps[0].item


def finish(t: Table, adj: Adjudication) -> None:
    t.engine.apply_adjudication(t.game_id, adj)
    for o in adj.outcomes:
        t.engine.set_feedback_draft(t.game_id, o.player_id, "fb")
    t.engine.publish_round(t.game_id)


def bag(t: Table, eid: str) -> list[dict[str, Any]]:
    sheet = cast(dict[str, Any], t.engine.world_state(t.game_id)["entities"])[eid]["sheet"]
    return cast(list[dict[str, Any]], sheet.get("items", []))


def problems(t: Table, only: list[str] | None = None, **extra: object) -> list[str]:
    with pytest.raises(ValidationFailed) as err:
        t.engine.apply_adjudication(t.game_id, t.simple_adjudication(only=only, **extra))
    return [p.code for p in err.value.problems]


def test_an_item_comes_only_from_the_players_own_action() -> None:
    t = setup_table("single", 2, pack=pack())
    p0, p1 = t.players
    a, b = t.entities(p0)[0], t.entities(p1)[0]
    act(t, p0, "pick up the bottle cap")
    act(t, p1, "look around")
    t.engine.close_round(t.game_id)
    mine, theirs = step(t, p0), step(t, p1)
    cap = {"player": p0, "entity": a, "name": "bottle cap", "description": "rusty", "item": mine}
    # 挂到别人的行动上、挂到不存在的行动上、给别人的角色：都不行
    assert "adj.item_without_action" in problems(t, items=[{**cap, "item": theirs}])
    assert "adj.item_without_action" in problems(t, items=[{**cap, "item": "nope"}])
    assert "adj.item_not_yours" in problems(t, items=[{**cap, "entity": b}])
    # 直接改物品栏也不行
    patch = [{"op": "add", "path": f"/entities/{a}/sheet/items", "value": [{"name": "gold"}]}]
    assert "adj.patch_items" in problems(t, state_patch=patch)
    # 对上了自己这条行动的才收下；同名的叠数量
    finish(t, t.simple_adjudication(items=[cap, {**cap, "qty": 2}]))
    assert bag(t, a) == [{"name": "bottle cap", "description": "rusty", "qty": 3}]


def test_losing_an_item_needs_a_reason_and_the_item() -> None:
    t = setup_table("single", 1, pack=pack())
    pid = t.players[0]
    a = t.entities(pid)[0]
    t.engine.admin_patch(
        t.game_id,
        [PatchOp(op="add", path=f"/entities/{a}/sheet/items", value=[{"name": "apple", "qty": 2}])],
    )
    act(t, pid, "eat an apple")
    t.engine.close_round(t.game_id)
    assert "adj.item_loss_reason" in problems(
        t, items_lost=[{"entity": a, "name": "apple", "reason": " "}]
    )
    assert "adj.item_missing" in problems(
        t, items_lost=[{"entity": a, "name": "pear", "reason": "eaten"}]
    )
    finish(t, t.simple_adjudication(items_lost=[{"entity": a, "name": "apple", "reason": "eaten"}]))
    assert bag(t, a) == [{"name": "apple", "description": "", "qty": 1}]


def test_a_gift_moves_from_the_giver() -> None:
    t = setup_table("single", 2, pack=pack())
    p0, p1 = t.players
    a, b = t.entities(p0)[0], t.entities(p1)[0]
    t.engine.admin_patch(
        t.game_id,
        [PatchOp(op="add", path=f"/entities/{b}/sheet/items", value=[{"name": "key", "qty": 1}])],
    )
    act(t, p1, "hand my key to them")
    act(t, p0, "wait", 600)
    t.engine.close_round(t.game_id)
    give = step(t, p1)
    gift = {"player": p0, "entity": a, "name": "key", "item": give, "from_entity": b}
    # 收的人必须收到结果
    assert "adj.item_needs_outcome" in problems(t, only=[p1], items=[gift])
    finish(t, t.simple_adjudication(items=[gift]))
    assert bag(t, a) == [{"name": "key", "description": "", "qty": 1}]
    assert bag(t, b) == []


def test_a_found_car_is_parked_where_you_are_and_only_you_see_it() -> None:
    t = setup_table("single", 2, pack=pack())
    p0, p1 = t.players
    a = t.entities(p0)[0]
    act(t, p0, "find a car nearby")
    act(t, p1, "wait")
    t.engine.close_round(t.game_id)
    look = step(t, p0)
    car = {"player": p0, "entity": a, "name": "old silver sedan", "item": look}
    assert "adj.vehicle_kind" in problems(t, items=[{**car, "vehicle": {"kind": "dragon"}}])
    finish(t, t.simple_adjudication(items=[{**car, "vehicle": {"kind": "car"}}]))
    state = t.engine.world_state(t.game_id)
    (vid, v), *_ = cast(dict[str, Any], state["vehicles"]).items()
    where = cast(dict[str, Any], state["entities"])[a]["pos"]
    assert v["owner"] == p0 and v["kind"] == "car" and v["driver"] is None
    assert (v["pos"]["x"], v["pos"]["y"]) == (where["x"], where["y"])
    assert bag(t, a) == []  # 车不进物品栏
    assert [x.id for x in t.engine.scene(t.game_id, p0).vehicles] == [vid]
    assert t.engine.scene(t.game_id, p1).vehicles == ()
    assert t.engine.scene(t.game_id, p0).entities[0].drivable == (vid,)


def test_a_found_car_can_be_driven_off_at_once() -> None:
    t = setup_table("single", 1, pack=pack())
    pid = t.players[0]
    a = t.entities(pid)[0]
    act(t, pid, "find a car and drive off")
    t.engine.close_round(t.game_id)
    look = step(t, pid)
    car = {
        "player": pid,
        "entity": a,
        "name": "van",
        "item": look,
        "vehicle": {"kind": "car", "drive": True},
    }
    finish(t, t.simple_adjudication(items=[car]))
    view = t.engine.scene(t.game_id, pid).entities[0].vehicle
    assert view is not None and view.label == "van" and view.seats == 3
