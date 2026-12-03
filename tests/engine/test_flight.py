"""移动的一段（小地图：tower 占 0..20 × 0..20、高 30；Low House 占 40..60 × 0..20、高 10；Main Street 是 y = -10 的路）。

有一头在空中、而且会飞：直线飞，撞到楼就（近似）最短地绕开或翻过去；两头都踩在实处就走路（会飞的也一样）。
飞行高度上限是相对地面的绝对高度；在楼里先走出楼外再飞。移动和飞行速度都是 2 米/秒。"""

from __future__ import annotations

import math

import pytest

from smartkeeper.contracts import ActionItem, Intent, Location, PatchOp, Point, ValidationFailed
from smartkeeper.spatial import ShapelySpatial
from tests.engine.harness import Table, setup_table
from tests.engine.test_timeline import give_flight
from tests.fixtures.maps import small_map


def place(t: Table, ent: str, x: float, y: float, z: float = 0, inside: str | None = None) -> None:
    t.engine.admin_patch(
        t.game_id,
        [
            PatchOp(op="replace", path=f"/entities/{ent}/pos", value={"x": x, "y": y, "z": z}),
            PatchOp(op="replace", path=f"/entities/{ent}/inside", value=inside),
        ],
    )


def plan(t: Table, ent: str, to: Point, inside: str | None = None) -> ActionItem:
    item = ActionItem(actor=ent, verb="go", destination=Location(pos=to, inside=inside))
    return t.engine.plan_intent(t.game_id, Intent(items=(item,))).items[0]


def route(t: Table, p: str, ent: str, to: Point, inside: str | None = None) -> list[Point]:
    pts, _, _ = t.engine.preview_route(t.game_id, p, ent, Location(pos=to, inside=inside))
    return pts


def flyer(ceiling: float) -> tuple[Table, str, str]:
    t = setup_table("single", 2)
    p0 = t.players[0]
    ent = t.entities(p0)[0]
    give_flight(t, ent, ceiling)
    return t, p0, ent


def test_a_clear_line_is_flown_straight() -> None:
    """空中到空中，中间没有楼：一条直线，不先升空再降落。"""
    t, p0, ent = flyer(100)
    place(t, ent, -20, 10, 10)
    to = Point(x=-20, y=60, z=40)
    assert route(t, p0, ent, to) == [Point(x=-20, y=10, z=10), to]
    assert plan(t, ent, to).move_seconds == math.ceil(math.hypot(50, 30) / 2)


def test_a_flyer_walks_between_two_grounded_points() -> None:
    """两头都在地面上：会飞的也走路（沿 Main Street 绕过 tower），一路贴着地面。"""
    t, p0, ent = flyer(100)
    place(t, ent, -20, 10)
    pts, _, fly = t.engine.preview_route(t.game_id, p0, ent, Location(pos=Point(x=30, y=10, z=0)))
    assert not fly
    assert all(p.z == 0 for p in pts)
    assert any(abs(p.y + 10) < 1e-6 for p in pts)  # 经过路上


def test_off_road_walking_takes_the_short_way_round() -> None:
    """不沿路走：贴着 tower 绕过去（不下到 Main Street），比沿路走快；计划里的移动按条目的 roads 算。"""
    t, p0, ent = flyer(0)
    place(t, ent, -20, 10)
    to = Location(pos=Point(x=30, y=10, z=0))
    by_road, road_secs, _ = t.engine.preview_route(t.game_id, p0, ent, to)
    free, free_secs, _ = t.engine.preview_route(t.game_id, p0, ent, to, roads=False)
    assert any(abs(p.y + 10) < 1e-6 for p in by_road)
    assert all(-5 < p.y < 25 for p in free) and len(free) > 2  # 贴着楼角绕，不去路上
    assert free_secs < road_secs
    item = ActionItem(actor=ent, verb="go", destination=to, roads=False)
    planned = t.engine.plan_intent(t.game_id, Intent(items=(item,))).items[0]
    assert planned.move_seconds == free_secs


def test_a_building_in_the_way_is_flown_around_by_the_shorter_side() -> None:
    """15 米高从 tower 西边飞到它东边：绕过 tower 的北边（离墙 1.5 米）比翻过 30 米的楼顶近，一路保持 15 米。"""
    t, p0, ent = flyer(100)
    place(t, ent, -20, 10, 15)
    pts = route(t, p0, ent, Point(x=30, y=10, z=15))
    assert all(p.z == pytest.approx(15) for p in pts)
    assert max(p.y for p in pts) == pytest.approx(21.5)
    assert ShapelySpatial().flight_blockers(small_map(), [], pts) == []


def test_the_ceiling_is_absolute_a_high_roof_is_not_a_launch_pad() -> None:
    """站在 tower 楼顶（30 米）、上限 20 米，要飞到空中：起飞的地方就高过上限，拒绝。"""
    t, _p0, ent = flyer(20)
    place(t, ent, 10, 10, 30, inside="bldg_tower")
    with pytest.raises(ValidationFailed) as err:
        plan(t, ent, Point(x=-40, y=10, z=10))
    assert err.value.code == "move.fly_start_too_high"


def test_inside_a_building_walk_out_first_then_take_off() -> None:
    """在 tower 里（地面层）要飞到空中：先走到楼外，再起飞；起飞点在楼外。"""
    t, p0, ent = flyer(100)
    place(t, ent, 10, 10, 0, inside="bldg_tower")
    pts = route(t, p0, ent, Point(x=-40, y=10, z=10))
    first_up = next(i for i, p in enumerate(pts) if p.z > 0)
    out = pts[first_up - 1]
    assert not (0 <= out.x <= 20 and 0 <= out.y <= 20)  # 起飞点在楼外


def test_walking_and_flying_parts_keep_their_own_speed() -> None:
    """走出楼的那一段按移动速度，飞的那一段按飞行速度（这里飞行速度是两倍）。"""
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
    item = plan(t, ent, Point(x=-40, y=10, z=10))
    # 走出去：从 (2, 10) 到西墙外 1.5 米，3.5 米 / 2 米每秒；然后从 (-1.5, 10, 0) 直线飞到 (-40, 10, 10)，4 米每秒
    walk, fly = 3.5 / 2, math.hypot(38.5, 10) / 4
    assert item.move_seconds == pytest.approx(walk + fly, abs=1)
