"""范围打到的楼被占去了多少（小地图：Tower 占 0..20 × 0..20、高 30）：从被打到的最低处往上那一截的体积比例。"""

from __future__ import annotations

import math

import pytest

from smartkeeper.contracts import MapChange, Point, SweepShape
from smartkeeper.spatial import ShapelySpatial
from tests.fixtures.maps import small_map

S = ShapelySpatial()


def tower(shape: SweepShape, changes: tuple[MapChange, ...] = ()) -> tuple[float, float] | None:
    hit = {d.feature: (d.share, d.z_from) for d in S.damage(small_map(), changes, shape)}
    return hit.get("bldg_tower")


def box(z: float, height: float) -> SweepShape:
    # 从西边朝东、盖住整个 Tower 的平面（x -20..40，y -10..30）
    return SweepShape(
        kind="box",
        origin=Point(x=-20, y=10, z=z),
        toward=Point(x=40, y=10, z=z),
        length=60,
        width=40,
        height=height,
    )


def test_a_box_over_the_whole_building_takes_all_of_it() -> None:
    assert tower(box(15, 40)) == (1.0, 0.0)


def test_only_the_top_is_hit_the_share_is_of_the_part_above() -> None:
    share, z = tower(box(25, 20)) or (0, 0)  # 高 15..35
    assert z == pytest.approx(15) and share == pytest.approx(1.0)


def test_a_thin_beam_through_the_middle_takes_a_small_share() -> None:
    # 半径 5 的长条沿 x 穿过 Tower 的中间（高 15）：最低 10 米起被打到，那一截 20 米高
    beam = SweepShape(
        kind="capsule", a=Point(x=-30, y=10, z=15), b=Point(x=60, y=10, z=15), radius=5
    )
    share, z = tower(beam) or (0, 0)
    assert z == pytest.approx(10, abs=0.5)
    assert share == pytest.approx(math.pi * 25 * 20 / (20 * 20 * 20), rel=0.08)


def test_a_big_sphere_takes_it_all_and_what_is_gone_does_not_count() -> None:
    ball = SweepShape(kind="sphere", center=Point(x=10, y=10, z=0), radius=100)
    assert tower(ball) == (1.0, 0.0)
    gone = (MapChange(feature="bldg_tower"),)
    assert tower(ball, gone) is None


def test_missing_the_building_is_nothing() -> None:
    ball = SweepShape(kind="sphere", center=Point(x=-60, y=-60, z=0), radius=10)
    assert tower(ball) is None


def beam(a: Point, b: Point, radius: float) -> SweepShape:
    return SweepShape(kind="capsule", a=a, b=b, radius=radius)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        (Point(x=10, y=10, z=5), Point(x=10, y=10, z=25)),  # 竖着
        (Point(x=5, y=10, z=5), Point(x=15, y=10, z=25)),  # 斜着
        (Point(x=10, y=5, z=25), Point(x=10, y=15, z=5)),  # 斜着往下
    ],
)
def test_a_beam_inside_the_building_takes_its_own_volume(a: Point, b: Point) -> None:
    # 整根光柱（两头平的圆柱）都在楼里：被占去的体积就是圆柱的体积 π r² L
    r = 2.0
    share, z = tower(beam(a, b, r)) or (0, 0)
    length = math.dist((a.x, a.y, a.z), (b.x, b.y, b.z))
    assert share * 20 * 20 * (30 - z) == pytest.approx(math.pi * r * r * length, rel=0.03)


def test_a_level_beam_through_the_middle_is_a_strip() -> None:
    # 水平的光柱从西往东穿过整栋楼：楼里那段是长 20 的圆柱
    r = 3.0
    share, z = tower(beam(Point(x=-20, y=10, z=15), Point(x=40, y=10, z=15), r)) or (0, 0)
    assert share * 20 * 20 * (30 - z) == pytest.approx(math.pi * r * r * 20, rel=0.03)
