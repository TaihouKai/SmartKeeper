"""飞行路线：直线、从旁边绕、从上面翻，取短的；上限挡住翻越时只能绕。"""

from __future__ import annotations

import pytest

from smartkeeper.contracts import MapData, MapFeature, MapOrigin, Point
from smartkeeper.spatial import ShapelySpatial
from tests.fixtures.maps import small_map, square

S = ShapelySpatial()


def wall_map() -> MapData:
    """一堵又长又矮的墙：x 0..10、y -100..100、高 10。"""
    return MapData(
        id="wall",
        name="Wall",
        origin=MapOrigin(lon=139.7, lat=35.66),
        bounds=(-200.0, -200.0, 200.0, 200.0),
        features=(
            MapFeature(
                id="b_wall",
                kind="building",
                name="Wall",
                polygon=square(0, -100, 10, 100),
                height=10,
            ),
        ),
    )


def full(a: Point, b: Point, mid: list[Point] | None) -> list[Point]:
    assert mid is not None
    return [a, *mid, b]


def test_clear_line_is_straight() -> None:
    a, b = Point(x=-50, y=-50, z=5), Point(x=-50, y=50, z=60)
    assert S.flight_path(small_map(), [], a, b, 100) == []


def test_a_long_low_wall_is_flown_over() -> None:
    """绕过去要多飞 200 米，翻过去只高出楼顶 2 米：翻。一路不撞楼。"""
    m = wall_map()
    a, b = Point(x=-20, y=0, z=5), Point(x=30, y=0, z=5)
    pts = full(a, b, S.flight_path(m, [], a, b, 100))
    assert max(p.z for p in pts) == pytest.approx(12)
    assert all(abs(p.y) < 1e-6 for p in pts)
    assert S.flight_blockers(m, [], pts) == []


def test_a_low_ceiling_forces_going_around() -> None:
    """上限 8 米翻不过 10 米的墙：从墙的一头绕过去，高度一直是 5 米。"""
    m = wall_map()
    a, b = Point(x=-20, y=0, z=5), Point(x=30, y=0, z=5)
    pts = full(a, b, S.flight_path(m, [], a, b, 8))
    assert all(p.z == pytest.approx(5) for p in pts)
    assert max(abs(p.y) for p in pts) == pytest.approx(101.5)
    assert S.flight_blockers(m, [], pts) == []


def test_heights_change_evenly_along_a_detour() -> None:
    """绕 tower 时从 10 米升到 20 米：高度沿路线的长度均匀变化，不撞楼。"""
    m = small_map()
    a, b = Point(x=-20, y=10, z=10), Point(x=30, y=10, z=20)
    pts = full(a, b, S.flight_path(m, [], a, b, 25))
    zs = [p.z for p in pts]
    assert zs == sorted(zs) and zs[0] == 10 and zs[-1] == 20
    assert S.flight_blockers(m, [], pts) == []


def test_landing_on_a_roof() -> None:
    """从地面附近飞上 tower 的楼顶：翻上去，最后落在楼顶上，不撞楼。"""
    m = small_map()
    a, b = Point(x=-20, y=10, z=1), Point(x=10, y=10, z=30)
    pts = full(a, b, S.flight_path(m, [], a, b, 100))
    assert pts[-1] == b
    assert S.flight_blockers(m, [], pts) == []


def test_no_way_through() -> None:
    """上限 8 米、墙两头也被围死（地图里再加两堵横墙连成 U 形，把终点围住）：飞不过去。"""
    base = wall_map()
    m = base.model_copy(
        update={
            "features": (
                *base.features,
                MapFeature(
                    id="b_n", kind="building", name="N", polygon=square(0, 100, 60, 110), height=10
                ),
                MapFeature(
                    id="b_s",
                    kind="building",
                    name="S",
                    polygon=square(0, -110, 60, -100),
                    height=10,
                ),
                MapFeature(
                    id="b_e",
                    kind="building",
                    name="E",
                    polygon=square(50, -100, 60, 100),
                    height=10,
                ),
            )
        }
    )
    a, b = Point(x=-20, y=0, z=5), Point(x=30, y=0, z=5)
    assert S.flight_path(m, [], a, b, 8) is None


def test_starting_right_next_to_a_wall() -> None:
    """起点离 tower 的墙只有 0.2 米（比离墙的余量还近）：照样绕得出去，不撞楼。"""
    m = small_map()
    a, b = Point(x=-0.2, y=10, z=15), Point(x=30, y=10, z=15)
    pts = full(a, b, S.flight_path(m, [], a, b, 25))
    assert S.flight_blockers(m, [], pts) == []
