"""飞上天：原地升空停在空中、降落到正下方的地面或楼顶；不会飞的、太高的、落在楼体里的都不行。"""

from __future__ import annotations

from typing import Any, cast

import pytest
from pydantic import JsonValue

from smartkeeper.contracts import (
    ActionItem,
    ComposedAction,
    Intent,
    Location,
    PatchOp,
    Point,
    ValidationFailed,
)
from tests.engine.harness import setup_table
from tests.engine.test_timeline import give_flight, publish


def hover(actor: str, x: float, y: float, z: float) -> Intent:
    return Intent(
        items=(
            ActionItem(actor=actor, verb="rise", destination=Location(pos=Point(x=x, y=y, z=z))),
        )
    )


def place(t, eid: str, x: float, y: float, z: float = 0.0) -> None:  # type: ignore[no-untyped-def]
    t.engine.admin_patch(
        t.game_id,
        [
            PatchOp(op="replace", path=f"/entities/{eid}/pos", value={"x": x, "y": y, "z": z}),
            PatchOp(op="replace", path=f"/entities/{eid}/inside", value=None),
        ],
    )


def test_a_flyer_rises_in_place_and_stays_in_the_air() -> None:
    t = setup_table("single", 1)
    e, g = t.engine, t.game_id
    pid = t.players[0]
    me = t.entities(pid)[0]
    place(t, me, -60, -40)
    give_flight(t, me, 120)
    e.declare_action(pid, "rise", hover(me, -60, -40, 80))
    e.close_round(g)
    publish(t, [pid])
    body = e.world_state(g)["entities"][me]  # type: ignore[index]
    assert body["pos"]["z"] == pytest.approx(80) and body["inside"] is None  # type: ignore[index]
    assert e.scene(g, pid).entities[0].fly_ceiling == 120


def test_staying_in_the_air_needs_flight_within_the_ceiling_and_outside_buildings() -> None:
    t = setup_table("single", 1)
    e, pid = t.engine, t.players[0]
    me = t.entities(pid)[0]
    place(t, me, -60, -40)

    def code(intent: Intent) -> set[str]:
        with pytest.raises(ValidationFailed) as err:
            e.declare_action(pid, "x", intent)
        return {p.code for p in err.value.problems} | {err.value.code}

    assert "space.needs_flight" in code(hover(me, -60, -40, 30))
    give_flight(t, me, 40)
    assert "space.above_ceiling" in code(hover(me, -60, -40, 60))
    # tower 占 0..20 × 0..20、高 30：10 米高处在楼里面
    assert "space.air_in_building" in code(hover(me, 10, 10, 10))
    # 楼顶上方的空中可以
    e.declare_action(pid, "x", hover(me, 10, 10, 35))


def test_moving_together_into_the_air_needs_everyone_to_fly() -> None:
    t = setup_table("multi", 1)
    e, g, pid = t.engine, t.game_id, t.players[0]
    leader, comp = t.entities(pid)[:2]
    place(t, leader, -60, -40)
    place(t, comp, -61, -40)
    ents = cast(dict[str, Any], e.world_state(g)["entities"])
    tpl = next(tp for tp in t.pack.templates if tp.name == ents[leader]["template"])
    group = tpl.groups[0].name
    wings: dict[str, JsonValue] = {
        "name": "wings",
        "fields": {"rank": 1},
        "config": 'target = "self"\nenable_fly = True\nfly_altitude = 100',
    }
    have = cast(list[JsonValue], ents[leader]["sheet"]["groups"].get(group, []))
    e.admin_patch(
        g,
        [PatchOp(op="add", path=f"/entities/{leader}/sheet/groups/{group}", value=[*have, wings])],
    )
    assert e.fly_ceiling(g, leader) == 100
    up = Location(pos=Point(x=-60, y=-40, z=50))
    with pytest.raises(ValidationFailed) as err:
        e.compose_intent(g, pid, [ComposedAction(actor=leader, destination=up, companions=(comp,))])
    assert any(p.code == "space.needs_flight" for p in err.value.problems)


def test_landing_finds_the_roof_or_the_ground_below() -> None:
    t = setup_table("single", 1)
    e, g = t.engine, t.game_id
    roof = e.ground_below(g, 10, 10)
    assert roof.inside == "bldg_tower" and roof.pos.z == 30
    street = e.ground_below(g, -60, -40)
    assert street.inside is None and street.pos.z == 0
    # 楼被毁掉一截：落在剩下的高度
    e.admin_patch(
        g,
        [
            PatchOp(
                op="add",
                path="/map_changes/-",
                value={"feature": "bldg_tower", "status": "destroyed", "above_z": 12},
            )
        ],
    )
    assert e.ground_below(g, 10, 10).pos.z == 12
