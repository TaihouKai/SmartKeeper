"""在空中失去飞行：下了坐骑、从车上跳下、飞机被击落、坐骑没了，都开始坠落；玩家写应对；
KP 必须在下一次裁定里处理（落到正下方，或者被接住）。"""

from __future__ import annotations

from typing import Any, cast

import pytest

from smartkeeper.contracts import (
    ActionItem,
    Intent,
    Location,
    PatchOp,
    Point,
    ValidationFailed,
    VehicleDef,
)
from tests.engine.harness import Table, setup_table
from tests.engine.test_timeline import publish, wait
from tests.engine.test_vehicles import ents, mount_up, place, with_vehicles

HELI = VehicleDef(
    kind="heli", label="Heli", speed="100", fly_altitude="300", fly_speed="3000", seats="2"
)


def falling(t: Table) -> dict[str, Any]:
    return cast(dict[str, Any], t.engine.world_state(t.game_id).get("falling") or {})


def problems(t: Table, only: list[str] | None = None, **extra: object) -> list[str]:
    with pytest.raises(ValidationFailed) as err:
        t.engine.apply_adjudication(t.game_id, t.simple_adjudication(only=only, **extra))
    return [p.code for p in err.value.problems]


def fly_up_together(t: Table) -> tuple[str, str, str]:
    """骑着坐骑的领队带上同伴，一起飞到 40 米高。"""
    e, g, pid = t.engine, t.game_id, t.players[0]
    leader, comp = t.entities(pid)[:2]
    place(t, leader, -60, -40)
    place(t, comp, -61, -40)
    mount_up(t, leader)
    e.board(g, pid, leader, comp)
    up = Location(pos=Point(x=-60, y=-40, z=40))
    e.declare_action(
        pid, "up", Intent(items=(ActionItem(actor=leader, verb="fly", destination=up),))
    )
    e.close_round(g)
    publish(t, [pid])
    assert ents(t)[comp]["pos"]["z"] == pytest.approx(40)
    return pid, leader, comp


def test_jumping_off_mid_air_starts_a_fall_the_kp_must_resolve() -> None:
    t = setup_table("multi", 1, pack=with_vehicles("multi"))
    e, g = t.engine, t.game_id
    pid, leader, comp = fly_up_together(t)
    assert falling(t) == {}
    e.alight(g, pid, comp)
    assert set(falling(t)) == {comp} and falling(t)[comp]["height"] == 40
    view = next(x for x in e.scene(g, pid).entities if x.name == ents(t)[comp]["sheet"]["name"])
    assert view.falling is not None and view.falling.height == 40
    # 坠落的人不能自己去哪；能写应对
    with pytest.raises(ValidationFailed) as err:
        dest = Location(pos=Point(x=-60, y=0, z=0))
        e.declare_action(
            pid, "run", Intent(items=(ActionItem(actor=comp, verb="go", destination=dest),))
        )
    assert any(p.code == "space.falling" for p in err.value.problems)
    e.respond_fall(g, pid, comp, "  grab the reins  ")
    assert falling(t)[comp]["response"] == "grab the reins"
    wait(t, pid, 10)
    e.close_round(g)
    # 没处理不行；KP 写 landings 就落到正下方的地面
    assert "adj.fall_unresolved" in problems(t)
    publish(t, [pid], landings=[comp])
    landed = ents(t)[comp]
    assert landed["pos"]["z"] == 0 and landed["inside"] is None
    assert falling(t) == {}
    assert ents(t)[leader]["pos"]["z"] == pytest.approx(40)  # 驾驶者还在天上


def test_the_driver_catches_a_falling_companion() -> None:
    t = setup_table("multi", 1, pack=with_vehicles("multi"))
    e, g = t.engine, t.game_id
    pid, leader, comp = fly_up_together(t)
    e.alight(g, pid, comp)
    e.board(g, pid, leader, comp)  # 接住：重新带上坐骑
    assert falling(t) == {}


def test_losing_the_mount_drops_driver_and_passenger() -> None:
    t = setup_table("multi", 1, pack=with_vehicles("multi"))
    e, g = t.engine, t.game_id
    pid, leader, comp = fly_up_together(t)
    wait(t, pid, 10)
    e.close_round(g)
    off = [{"op": "replace", "path": f"/entities/{leader}/sheet/fields/riding", "value": False}]
    publish(t, [pid], state_patch=off)
    assert set(falling(t)) == {leader, comp}
    assert not e.world_state(g).get("rides")
    wait(t, pid, 10)
    e.close_round(g)
    publish(t, [pid], landings=[leader, comp])
    assert falling(t) == {}


def test_a_shot_down_helicopter_drops_everyone_aboard() -> None:
    pack = with_vehicles("single")
    pack = pack.model_copy(update={"vehicles": (*pack.vehicles, HELI)})
    t = setup_table("single", 2, pack=pack)
    e, g = t.engine, t.game_id
    p0, p1 = t.players
    a, b = t.entities(p0)[0], t.entities(p1)[0]
    place(t, a, -60, -40)
    place(t, b, 190, 190)  # 离得远，看不到
    heli = {"kind": "heli", "label": "chopper", "owner": p0, "pos": {"x": -60, "y": -40, "z": 0}}
    e.admin_patch(g, [PatchOp(op="add", path="/vehicles", value={"h1": heli})])
    e.drive(g, p0, a, "h1")
    up = Location(pos=Point(x=-60, y=-40, z=100))
    e.declare_action(p0, "up", Intent(items=(ActionItem(actor=a, verb="fly", destination=up),)))
    wait(t, p1, 600)
    e.close_round(g)
    publish(t, [p0])
    assert ents(t)[a]["pos"]["z"] == pytest.approx(100)
    wait(t, p0, 10)
    e.close_round(g)
    assert "adj.bad_wreck" in problems(t, only=[p0], wrecks=[{"vehicle": "h1", "reason": ""}])
    publish(t, [p0], wrecks=[{"vehicle": "h1", "reason": "shot down"}])
    assert "h1" not in cast(dict[str, Any], e.world_state(g)["vehicles"])
    assert set(falling(t)) == {a}
