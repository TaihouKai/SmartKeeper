"""连续时间的空间判断和地面路线：手写小地图（tower 占 0..20 × 0..20，高 30；Main Street 是 y = -10 的路）。"""

from __future__ import annotations

import pytest

from smartkeeper.contracts import Body, Point, Track
from smartkeeper.spatial import ShapelySpatial
from tests.fixtures.maps import small_map

S = ShapelySpatial()
M = small_map()


def still(x: float, y: float, z: float = 0, t1: float = 100) -> Track:
    p = Point(x=x, y=y, z=z)
    return Track(times=(0, t1), points=(p, p), inside=(None,))


def line(
    a: tuple[float, float, float], b: tuple[float, float, float], t0: float, t1: float
) -> Track:
    return Track(
        times=(t0, t1),
        points=(Point(x=a[0], y=a[1], z=a[2]), Point(x=b[0], y=b[1], z=b[2])),
        inside=(None,),
    )


def test_a_fast_flyby_is_caught_exactly() -> None:
    """一秒飞过 300 米、只在 0.1 秒里进过感知范围：取样会漏掉，连续求解不会，时刻是精确的。"""
    obs = still(-50, 150, t1=1)
    fly = line((-100, 140, 0), (200, 140, 0), 0, 1)
    (span,) = S.seen_spans(M, [], obs, fly, 20)
    half = (20**2 - 10**2) ** 0.5
    assert span[0] == pytest.approx((-50 - half + 100) / 300)
    assert span[1] == pytest.approx((-50 + half + 100) / 300)


def test_a_wall_hides_the_walker_between_the_exact_corner_moments() -> None:
    """站在 tower 西边的人看着另一人沿 x = 30 从南走到北：被 tower 挡住的时段正好由楼角算出来。"""
    obs = still(-20, 10, 1.5, t1=80)
    walk = line((30, -30, 1.5), (30, 50, 1.5), 0, 80)
    spans = S.seen_spans(M, [], obs, walk, 500)
    assert len(spans) == 2
    assert spans[0][0] == pytest.approx(0) and spans[0][1] == pytest.approx(15)
    assert spans[1][0] == pytest.approx(65) and spans[1][1] == pytest.approx(80)


def test_above_the_roof_nothing_blocks() -> None:
    obs = still(-20, 10, 31, t1=80)
    walk = line((30, -30, 31), (30, 50, 31), 0, 80)
    assert S.seen_spans(M, [], obs, walk, 500) == [(0, 80)]


def test_entering_a_sphere_and_a_building() -> None:
    fast = line((-100, 30, 0), (200, 30, 0), 0, 3)
    assert S.enters(M, fast, Point(x=50, y=30), 5) == pytest.approx(3 * 145 / 300)
    # 已经在范围里的不算进入；没碰到的也没有
    assert S.enters(M, fast, Point(x=-100, y=30), 5) is None
    assert S.enters(M, fast, Point(x=50, y=90), 5) is None
    through = line((-50, 10, 0), (100, 10, 0), 0, 150)
    assert S.enters(M, through, Point(x=0, y=0), 0, "bldg_tower") == pytest.approx(50)


def test_along_lists_what_the_path_passes_in_order() -> None:
    pts = [Point(x=-90, y=75), Point(x=150, y=75)]
    hit = S.along(M, pts, 5)
    assert hit.index("park_green") < hit.index("lm_clock")
    assert "bldg_tower" not in hit


def test_route_follows_the_road_around_a_building_and_goes_straight_when_clear() -> None:
    # 直线穿过 tower：走到南边的 Main Street，沿路走，再走上来
    assert S.route(M, Point(x=-20, y=10), Point(x=30, y=10)) == [(-20.0, -10.0), (30.0, -10.0)]
    # 直线不穿楼：直接走
    assert S.route(M, Point(x=-20, y=30), Point(x=30, y=30)) == []
    # 从楼里走出来不算穿楼
    assert S.route(M, Point(x=10, y=10), Point(x=-30, y=10)) == []


def test_inside_the_same_building_only_the_same_floor_sees() -> None:
    """同一栋楼里不看视线，只看是不是同一层（高差小于 3 米）：一人从 0 米爬到 12 米，0～3 米之间看得见。"""
    obs = Track(
        times=(0, 12), points=(Point(x=5, y=5, z=0), Point(x=5, y=5, z=0)), inside=("bldg_tower",)
    )
    climb = Track(
        times=(0, 12),
        points=(Point(x=15, y=15, z=0), Point(x=15, y=15, z=12)),
        inside=("bldg_tower",),
    )
    (span,) = S.seen_spans(M, [], obs, climb, 100)
    assert span[0] == pytest.approx(0) and span[1] == pytest.approx(3)


def test_presence_ignores_walls() -> None:
    """气息不看墙：隔着 tower 照样在范围里。"""
    a = still(-20, 10, 1.5, t1=10)
    b = still(40, 10, 1.5, t1=10)
    assert S.near_spans(a, b, 100) == [(0, 10)]
    assert S.near_spans(a, b, 0) == []


def test_zero_radius_or_factor_disables_sight_even_on_the_same_spot() -> None:
    """视觉半径 0、对方匿踪系数 0、对方隐形：直接看不见，哪怕两人站在同一个点上（不能因为距离 0 <= 0 算看见）。"""
    here = Point(x=-50, y=150)
    obs = Body(id="o", pos=here, sight_radius=100)
    assert S.perceivable(M, [], obs, [Body(id="x", pos=here)]) == ["x"]
    assert S.perceivable(M, [], obs, [Body(id="x", pos=here, concealment=0)]) == []
    assert S.perceivable(M, [], obs, [Body(id="x", pos=here, invisible=True)]) == []
    blind = Body(id="o", pos=here, sight_radius=0)
    assert S.perceivable(M, [], blind, [Body(id="x", pos=here)]) == []
