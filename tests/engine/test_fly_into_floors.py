"""规则包开了 fly_into_floors：会飞的角色贴着楼外、在那一层的高度直接进出楼的任意一层，不用先落地再走进去。

小地图：tower 占 0..20 × 0..20、高 30；楼层按每层 3 米。"""

from __future__ import annotations

import pytest

from smartkeeper.contracts import Point
from tests.engine.harness import Table, setup_table
from tests.engine.test_flight import place, plan, route
from tests.engine.test_timeline import give_flight
from tests.fixtures import load_pack


def flyer(ceiling: float, allowed: bool) -> tuple[Table, str, str]:
    pack = load_pack("single").model_copy(update={"fly_into_floors": allowed})
    t = setup_table("single", 2, pack=pack)
    p0 = t.players[0]
    ent = t.entities(p0)[0]
    give_flight(t, ent, ceiling)
    return t, p0, ent


def test_fly_straight_into_a_floor() -> None:
    """从空中（西边 18 米高）飞进 tower 的 7 楼（18 米）：一路不落地，最后贴着墙外 18 米高水平走进去。"""
    t, p0, ent = flyer(100, allowed=True)
    place(t, ent, -20, 10, 18)
    to = Point(x=10, y=10, z=18)
    pts = route(t, p0, ent, to)
    last = pts[-2]  # 进楼前的最后一个拐点（route 含起点和终点）：楼外，18 米高
    assert last.z == pytest.approx(18)
    assert not (0 <= last.x <= 20 and 0 <= last.y <= 20)
    assert all(p.z > 0 for p in pts[1:])
    # 不落地、不上楼：比先落地、走进去再上楼快
    item = plan(t, ent, to, inside="bldg_tower")
    t2, _q, ent2 = flyer(100, allowed=False)
    place(t2, ent2, -20, 10, 18)
    assert item.move_seconds < plan(t2, ent2, to, inside="bldg_tower").move_seconds


def test_fly_straight_out_of_a_floor() -> None:
    """在 tower 的 7 楼飞到空中：水平走到楼外 18 米高处直接起飞，不先下到地面。"""
    t, p0, ent = flyer(100, allowed=True)
    place(t, ent, 2, 10, 18, inside="bldg_tower")
    pts = route(t, p0, ent, Point(x=-40, y=10, z=10))
    out = pts[1]  # 起点之后的第一个拐点：楼外同一高度
    assert out.z == pytest.approx(18)
    assert not (0 <= out.x <= 20 and 0 <= out.y <= 20)
    assert min(p.z for p in pts) > 0


def test_without_the_rule_you_go_through_the_ground() -> None:
    t, p0, ent = flyer(100, allowed=False)
    place(t, ent, 2, 10, 18, inside="bldg_tower")
    pts = route(t, p0, ent, Point(x=-40, y=10, z=10))
    assert pts[1].z == pytest.approx(0)  # 先下到地面


def test_a_floor_above_the_ceiling_still_uses_the_ground() -> None:
    """上限 10 米，人在 18 米那层：飞不到那么高，照旧下楼从地面出去。"""
    t, p0, ent = flyer(10, allowed=True)
    place(t, ent, 2, 10, 18, inside="bldg_tower")
    pts = route(t, p0, ent, Point(x=-40, y=10, z=10))
    assert pts[1].z == pytest.approx(0)  # 先下到地面
