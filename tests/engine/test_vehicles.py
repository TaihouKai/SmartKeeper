"""交通工具：自带坐骑带上自己的角色、一起飞；乘客不能自己走；下了坐骑乘客下来；
自己的车只有主人看得见，坐进驾驶座就按车的速度走，停车；盟友上车要他同意。"""

from __future__ import annotations

from typing import Any, cast

import pytest

from smartkeeper.contracts import (
    ActionItem,
    FieldDef,
    IllegalState,
    Intent,
    Location,
    PatchOp,
    Point,
    RulePack,
    ValidationFailed,
    VehicleDef,
)
from tests.engine.harness import Table, setup_table
from tests.engine.test_alliance import ally
from tests.engine.test_timeline import publish, wait
from tests.fixtures import load_pack

CAR = VehicleDef(kind="car", label="Car", speed="1000", seats="1")
MOUNT = VehicleDef(
    kind="mount",
    label="Mount",
    speed="move_speed * 2",
    fly_altitude="50",
    seats="1",
    intrinsic="riding",
)


def with_vehicles(name: str) -> RulePack:
    """规则包加上汽车和自带坐骑（骑着 riding 就在开），每个模板加一个“骑着”的字段。"""
    pack = load_pack(name)
    riding = FieldDef(name="riding", kind="boolean", cls="runtime", initial="0")
    templates = tuple(t.model_copy(update={"fields": (*t.fields, riding)}) for t in pack.templates)
    return pack.model_copy(update={"templates": templates, "vehicles": (CAR, MOUNT)})


def place(t: Table, eid: str, x: float, y: float) -> None:
    t.engine.admin_patch(
        t.game_id,
        [
            PatchOp(op="replace", path=f"/entities/{eid}/pos", value={"x": x, "y": y, "z": 0}),
            PatchOp(op="replace", path=f"/entities/{eid}/inside", value=None),
        ],
    )


def ents(t: Table) -> dict[str, Any]:
    return cast(dict[str, Any], t.engine.world_state(t.game_id)["entities"])


def ref(t: Table, pid: str, eid: str) -> str:
    who = t.engine.names(t.game_id, pid).now(eid)
    assert who is not None
    return who.ref


def mount_up(t: Table, eid: str) -> None:
    t.engine.admin_patch(
        t.game_id, [PatchOp(op="replace", path=f"/entities/{eid}/sheet/fields/riding", value=True)]
    )


def test_a_mount_carries_your_other_character_and_they_fly_together() -> None:
    t = setup_table("multi", 1, pack=with_vehicles("multi"))
    e, g, pid = t.engine, t.game_id, t.players[0]
    leader, comp = t.entities(pid)[:2]
    place(t, leader, -60, -40)
    place(t, comp, -61, -40)
    mount_up(t, leader)
    me = next(x for x in e.scene(g, pid).entities if x.ref == ref(t, pid, leader))
    assert me.vehicle is not None and me.vehicle.kind == "mount" and me.vehicle.seats == 1
    assert ref(t, pid, comp) in me.boardable
    assert me.fly_ceiling == 50  # 坐骑的飞行高度
    e.board(g, pid, leader, comp)
    assert ents(t)[comp]["pos"] == ents(t)[leader]["pos"]
    # 去空中某处要多久：乘客按驾驶者算（跟着他飞）
    times = e.travel_times(g, pid, Point(x=-60, y=60, z=20))
    assert times[comp] == times[leader] and times[leader][1] is True
    # 坐满了：再带人不行；乘客自己不能另外去哪
    with pytest.raises(ValidationFailed) as err:
        e.declare_action(
            pid,
            "comp walks",
            Intent(
                items=(
                    ActionItem(
                        actor=comp, verb="go", destination=Location(pos=Point(x=-60, y=60, z=0))
                    ),
                )
            ),
        )
    assert any(p.code == "space.riding" for p in err.value.problems)
    up = Location(pos=Point(x=-60, y=60, z=40))
    e.declare_action(
        pid, "fly up north", Intent(items=(ActionItem(actor=leader, verb="fly", destination=up),))
    )
    e.close_round(g)
    publish(t, [pid])
    assert ents(t)[leader]["pos"]["z"] == pytest.approx(40)
    assert ents(t)[comp]["pos"] == ents(t)[leader]["pos"]  # 乘客跟着到了空中
    # 在空中停不了车
    with pytest.raises(IllegalState):
        e.park(g, pid, leader)


def test_getting_off_the_mount_drops_the_passengers_where_they_are() -> None:
    t = setup_table("multi", 1, pack=with_vehicles("multi"))
    e, g, pid = t.engine, t.game_id, t.players[0]
    leader, comp = t.entities(pid)[:2]
    place(t, leader, -60, -40)
    place(t, comp, -61, -40)
    mount_up(t, leader)
    e.board(g, pid, leader, comp)
    e.admin_patch(
        g, [PatchOp(op="replace", path=f"/entities/{leader}/sheet/fields/riding", value=False)]
    )
    wait(t, pid, 10)
    e.close_round(g)
    publish(t, [pid])
    assert not e.world_state(g).get("rides")
    assert e.scene(g, pid).entities[0].vehicle is None


def test_your_own_car_is_seen_only_by_you_and_drives_at_its_speed() -> None:
    t = setup_table("single", 2, pack=with_vehicles("single"))
    e, g = t.engine, t.game_id
    p0, p1 = t.players
    a, b = t.entities(p0)[0], t.entities(p1)[0]
    place(t, a, -60, -40)
    place(t, b, -58, -40)
    car = {"kind": "car", "label": "red car", "owner": p0, "pos": {"x": -55, "y": -40, "z": 0}}
    e.admin_patch(g, [PatchOp(op="add", path="/vehicles", value={"c1": car})])
    mine = e.scene(g, p0)
    assert [v.label for v in mine.vehicles] == ["red car"]
    assert mine.entities[0].drivable == ("c1",)
    assert e.scene(g, p1).vehicles == ()  # 别人看不见
    walk = e.travel_times(g, p0, Point(x=-60, y=150, z=0))[a][0]
    e.drive(g, p0, a, "c1")
    assert ents(t)[a]["pos"]["x"] == -55
    drive = e.travel_times(g, p0, Point(x=-60, y=150, z=0))[a][0]
    assert drive is not None and walk is not None and drive < walk  # 按车的速度
    view = e.scene(g, p0).entities[0].vehicle
    assert view is not None and view.id == "c1" and view.label == "red car"
    e.park(g, p0, a)
    assert e.world_state(g)["vehicles"]["c1"]["driver"] is None  # type: ignore[index]


def test_an_ally_gets_on_only_after_agreeing() -> None:
    t = setup_table("single", 2, pack=with_vehicles("single"))
    e, g = t.engine, t.game_id
    p0, p1 = t.players
    a, b = t.entities(p0)[0], t.entities(p1)[0]
    place(t, a, -60, -40)
    place(t, b, -58, -40)
    mount_up(t, a)
    e.refresh_handles(g)
    with pytest.raises(Exception) as err:  # 还不是盟友
        e.board(g, p0, a, b)
    assert getattr(err.value, "code", "") == "ride.not_ally"
    ally(t, p0, p1, b)
    e.board(g, p0, a, b)
    assert e.world_state(g)["ride_offers"] == {b: a}
    offer = next(x for x in e.scene(g, p1).entities)
    assert offer.ride_offer == ref(t, p1, a)
    e.answer_ride(g, p1, b, True)
    assert e.world_state(g)["rides"] == {b: a}
    assert ents(t)[b]["pos"] == ents(t)[a]["pos"]
