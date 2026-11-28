"""飞行路线（小地图：tower 占 0..20 × 0..20、高 30；Low House 占 40..60 × 0..20、高 10；Main Street 是 y = -10 的路）。

原地升空到巡航高度、平飞、原地降落；巡航高度默认是能直线越过沿途楼房的最低高度（最高的楼 + 10 米），不超过上限，
越不过去就在上限高度沿街道绕；高度上限是相对地面的绝对高度；在楼里先走出楼外；走不通的路线拒绝。"""

from __future__ import annotations

import pytest

from smartkeeper.contracts import ActionItem, Intent, Location, PatchOp, Point, ValidationFailed
from tests.engine.harness import Table, setup_table
from tests.engine.test_timeline import give_flight


def place(t: Table, ent: str, x: float, y: float, z: float = 0, inside: str | None = None) -> None:
    t.engine.admin_patch(
        t.game_id,
        [
            PatchOp(op="replace", path=f"/entities/{ent}/pos", value={"x": x, "y": y, "z": z}),
            PatchOp(op="replace", path=f"/entities/{ent}/inside", value=inside),
        ],
    )


def plan(
    t: Table, ent: str, to: Point, altitude: float | None = None, inside: str | None = None
) -> ActionItem:
    item = ActionItem(
        actor=ent, verb="go", destination=Location(pos=to, inside=inside), altitude=altitude
    )
    return t.engine.plan_intent(t.game_id, Intent(items=(item,))).items[0]


def route(t: Table, p: str, ent: str, to: Point, altitude: float | None = None) -> list[Point]:
    pts, _, _ = t.engine.preview_route(t.game_id, p, ent, Location(pos=to), [], altitude)
    return pts


def flyer(ceiling: float) -> tuple[Table, str, str]:
    t = setup_table("single", 2)
    p0 = t.players[0]
    ent = t.entities(p0)[0]
    give_flight(t, ent, ceiling)
    return t, p0, ent


def test_cruise_clears_the_tallest_building_on_the_way() -> None:
    """越过 30 米的 tower 落到两栋楼之间：巡航高度 40 米。升 40、平飞 55、降 40，共 135 米，2 米/秒是 68 秒。"""
    t, p0, ent = flyer(100)
    place(t, ent, -20, 10)
    pts = route(t, p0, ent, Point(x=35, y=10, z=0))
    assert max(p.z for p in pts) == pytest.approx(40)
    assert plan(t, ent, Point(x=35, y=10, z=0)).move_seconds == 68


def test_a_low_ceiling_goes_around_along_the_street() -> None:
    """上限 20 米越不过 tower：在 20 米高沿 Main Street 绕过去，一路不超过 20 米。"""
    t, p0, ent = flyer(20)
    place(t, ent, -20, 10)
    pts = route(t, p0, ent, Point(x=35, y=10, z=0))
    assert max(p.z for p in pts) == pytest.approx(20)
    assert any(abs(p.y + 10) < 1e-6 for p in pts)  # 经过路上
    assert (
        plan(t, ent, Point(x=35, y=10, z=0)).move_seconds == 68
    )  # 20 + 20 + 55 + 20 + 20 = 135 米


def test_a_chosen_altitude_above_the_ceiling_is_refused() -> None:
    t, _p0, ent = flyer(60)
    place(t, ent, -20, 10)
    with pytest.raises(ValidationFailed) as err:
        plan(t, ent, Point(x=35, y=10, z=0), altitude=80)
    assert err.value.code == "move.fly_above_ceiling"
    assert plan(t, ent, Point(x=35, y=10, z=0), altitude=50).move_seconds == 78  # 50 + 55 + 50


def test_the_ceiling_is_absolute_a_high_roof_is_not_a_launch_pad() -> None:
    """E 级（30 米）站在比上限还高的地方不能起飞；站在 tower 楼顶（30 米）、上限 20 米：拒绝。"""
    t, _p0, ent = flyer(20)
    place(t, ent, 10, 10, 30, inside="bldg_tower")
    with pytest.raises(ValidationFailed) as err:
        plan(t, ent, Point(x=-40, y=10, z=0))
    assert err.value.code == "move.fly_start_too_high"


def test_inside_a_building_walk_out_first_then_take_off() -> None:
    """在 tower 里（地面层）：先走到楼外，再升空；升空那一段在楼外，不穿屋顶。"""
    t, p0, ent = flyer(100)
    place(t, ent, 10, 10, 0, inside="bldg_tower")
    pts = route(t, p0, ent, Point(x=-40, y=10, z=0))
    first_up = next(i for i, p in enumerate(pts) if p.z > 0)
    out = pts[first_up - 1]
    assert not (0 <= out.x <= 20 and 0 <= out.y <= 20)  # 起飞点在楼外
    assert pts[first_up].x == pytest.approx(out.x) and pts[first_up].y == pytest.approx(out.y)


def test_walking_and_flying_parts_keep_their_own_speed() -> None:
    """走出楼的那一段按移动速度，飞的那一段按飞行速度（这里飞行速度是两倍）：拐点的时刻按各自的速度算。"""
    t, _p0, ent = flyer(100)
    t.engine.admin_patch(
        t.game_id,
        [
            PatchOp(
                op="add",
                path=f"/entities/{ent}/sheet/statuses",
                value=[{"tag": "fast", "modifier": {"target": "fly_multiplier", "formula": "2"}}],
            )
        ],
    )
    place(t, ent, 2, 10, 0, inside="bldg_tower")
    item = plan(t, ent, Point(x=-40, y=10, z=0))
    # 走出去：从 (2, 10) 到西墙外 1.5 米，3.5 米 / 2 米每秒；然后升 10、平飞 38.5、降 10，58.5 米 / 4 米每秒
    walk, fly = 3.5 / 2, (10 + 38.5 + 10) / 4
    assert item.move_seconds == pytest.approx(walk + fly, abs=1)
