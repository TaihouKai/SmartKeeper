"""视野（视觉看得到的地面）：和两点之间看不看得见（visible_now）是同一套规则。

手写小地图：tower 占 0..20 × 0..20、高 30；Low House 占 40..60 × 0..20、高 10；
Skybridge 占 80..90 × 0..20、架在 20..40 米高。"""

from __future__ import annotations

import math
import random

from shapely import prepare as prep
from shapely.geometry import Point as P2
from shapely.geometry import Polygon
from shapely.ops import unary_union

from smartkeeper.contracts import Point
from smartkeeper.spatial import ShapelySpatial
from tests.fixtures.maps import small_map

S = ShapelySpatial()
M = small_map()


def shape(area: tuple[tuple[tuple[tuple[float, float], ...], ...], ...]) -> list[Polygon]:
    return [Polygon(poly[0], list(poly[1:])) for poly in area]


def covered(polys: list[Polygon], x: float, y: float) -> bool:
    return any(p.covers(P2(x, y)) for p in polys)


def test_the_ground_behind_a_building_is_hidden_and_the_rest_is_seen() -> None:
    o = Point(x=-20, y=10, z=0)
    polys = shape(S.viewshed(M, [], o, None, 150))
    assert covered(polys, -20, 60)  # 空地
    assert not covered(polys, 30, 10)  # tower 后面
    assert not covered(polys, 10, 10)  # tower 里面
    assert not covered(polys, -20, 170)  # 半径外


def test_from_high_up_low_buildings_hide_only_a_short_shadow() -> None:
    """站在 40 米高处（例如飞在空中）：Low House（10 米）后面只挡一小段；架空的 Skybridge 底下看得到。"""
    o = Point(x=50, y=-40, z=40)
    polys = shape(S.viewshed(M, [], o, None, 200))
    assert covered(polys, 50, 60)  # Low House 后面远一点（影子到 y = 40 为止）：看得到
    assert not covered(polys, 50, 22)  # 紧贴着 Low House 的背面：被挡
    assert covered(polys, 85, -5)  # 天桥前面


def test_inside_a_building_only_that_building_is_seen() -> None:
    o = Point(x=10, y=10, z=0)
    polys = shape(S.viewshed(M, [], o, "bldg_tower", 150))
    assert covered(polys, 2, 2) and covered(polys, 18, 18)
    assert not covered(polys, -5, 10)


def test_a_closed_channel_or_a_sphere_above_the_ground_sees_no_ground() -> None:
    assert S.viewshed(M, [], Point(x=0, y=-50, z=0), None, 0) == ()
    assert S.viewshed(M, [], Point(x=0, y=-50, z=300), None, 200) == ()


def test_matches_point_to_point_sight_everywhere() -> None:
    """随机撒点：离视野边界超过 1.5 米的点，在视野里 <=> visible_now 看得到它（地面上的人）。"""
    rng = random.Random(7)
    for o in (Point(x=-20, y=10, z=0), Point(x=30, y=-30, z=25), Point(x=100, y=-20, z=60)):
        radius = 160.0
        polys = shape(S.viewshed(M, [], o, None, radius))
        area = unary_union(polys)
        edge = area.boundary
        prep(area)
        prep(edge)
        reach = math.sqrt(radius * radius - o.z * o.z)
        checked = 0
        for _ in range(600):
            x, y = rng.uniform(-100, 200), rng.uniform(-100, 200)
            if math.hypot(x - o.x, y - o.y) > reach - 2 or edge.distance(P2(x, y)) < 1.5:
                continue
            t = Point(x=x, y=y, z=0)
            inside = S.building_at(M, [], t)
            seen = inside is None and S.line_of_sight(M, [], o, t).visible
            assert area.covers(P2(x, y)) == seen, (o, x, y)
            checked += 1
        assert checked > 150
