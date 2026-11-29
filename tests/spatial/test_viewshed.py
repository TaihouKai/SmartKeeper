"""视野（视觉看得到的空间，按高度切成一层层）：和两点之间看不看得见（line_of_sight）是同一套规则。

手写小地图：tower 占 0..20 × 0..20、高 30；Low House 占 40..60 × 0..20、高 10；
Skybridge 占 80..90 × 0..20、架在 20..40 米高。"""

from __future__ import annotations

import math
import random

from shapely import prepare
from shapely.geometry import Point as P2
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from smartkeeper.contracts import Point, ViewSlab
from smartkeeper.spatial import ShapelySpatial
from smartkeeper.spatial import geometry as G
from tests.fixtures.maps import small_map

S = ShapelySpatial()
M = small_map()


def shape(slab: ViewSlab) -> BaseGeometry:
    g = unary_union([Polygon(poly[0], list(poly[1:])) for poly in slab.polygons])
    prepare(g)
    return g


def layer(slabs: tuple[ViewSlab, ...], h: float) -> tuple[ViewSlab, BaseGeometry]:
    sl = next(x for x in slabs if x.base <= h < x.top)
    return sl, shape(sl)


def seen(slabs: tuple[ViewSlab, ...], x: float, y: float, h: float) -> bool:
    return layer(slabs, h)[1].covers(P2(x, y))


def test_the_ground_behind_a_building_is_hidden_but_its_roof_level_and_above_is_seen_from_afar() -> (
    None
):
    """站在地面上：tower（30 米）后面的地面看不到；同样的位置往上，高过视线的部分看得到。"""
    o = Point(x=-20, y=10, z=0)
    slabs = S.viewshed(M, [], o, None, 150)
    assert seen(slabs, -20, 60, 1)  # 空地
    assert not seen(slabs, 30, 10, 1)  # tower 后面的地面
    assert not seen(slabs, 10, 10, 1)  # tower 里面
    assert seen(slabs, 35, 10, 95)  # tower 正后方的高处：视线从楼顶上面越过去
    assert all(sl.top <= 150 + 1e-6 for sl in slabs)  # 不超出球


def test_from_high_up_low_buildings_hide_only_a_short_shadow() -> None:
    """站在 40 米高处（例如飞在空中）：Low House（10 米）后面只挡一小段；架空的 Skybridge 底下看得到。"""
    o = Point(x=50, y=-40, z=40)
    slabs = S.viewshed(M, [], o, None, 200)
    assert seen(slabs, 50, 60, 1)  # Low House 后面远一点：看得到
    assert not seen(slabs, 50, 22, 1)  # 紧贴着 Low House 的背面：被挡
    assert seen(slabs, 85, -5, 1)  # 天桥前面


def test_inside_a_building_only_that_floor_of_that_building_is_seen() -> None:
    o = Point(x=10, y=10, z=0)
    slabs = S.viewshed(M, [], o, "bldg_tower", 150)
    assert len(slabs) == 1 and slabs[0].base == 0 and slabs[0].top == 3
    g = shape(slabs[0])
    assert g.covers(P2(2, 2)) and g.covers(P2(18, 18)) and not g.covers(P2(-5, 10))


def test_a_closed_channel_sees_nothing() -> None:
    assert S.viewshed(M, [], Point(x=0, y=-50, z=0), None, 0) == ()


def test_matches_point_to_point_sight_at_every_height() -> None:
    """随机撒点（各层中间的高度）：离这一层边界超过 1.5 米的点，在视野里 <=> line_of_sight 看得到它。"""
    rng = random.Random(7)
    for o in (Point(x=-20, y=10, z=0), Point(x=30, y=-30, z=25), Point(x=100, y=-20, z=60)):
        radius = 160.0
        slabs = S.viewshed(M, [], o, None, radius)
        checked = 0
        for sl in slabs:
            if sl.top > 80:
                continue  # 楼都在 40 米以下，高处很快就全看得到；查低处几层就够
            g = shape(sl)
            edge = g.boundary
            prepare(edge)
            h = (sl.base + sl.top) / 2
            reach = math.sqrt(radius * radius - (h - o.z) ** 2)
            for _ in range(500):
                x, y = rng.uniform(-100, 200), rng.uniform(-100, 200)
                if math.hypot(x - o.x, y - o.y) > reach - 2 or edge.distance(P2(x, y)) < 1.5:
                    continue
                t = Point(x=x, y=y, z=h)
                visible = S.building_at(M, [], t) is None and S.line_of_sight(M, [], o, t).visible
                assert g.covers(P2(x, y)) == visible, (o, h, x, y)
                checked += 1
        assert checked > 800


def test_an_open_view_follows_the_sphere_not_a_staircase_of_wide_cylinders() -> None:
    """四周没有楼：每层都是这一层中间高度处球的截面；越靠近球顶层越薄，最顶上一层很小。"""
    o = Point(x=-80, y=-80, z=0)
    radius = 50.0
    slabs = S.viewshed(M, [], o, None, radius)
    assert len(slabs) >= 30
    assert slabs[-1].top == radius and slabs[-1].top - slabs[-1].base < 0.02 * radius
    for sl in slabs:
        h = (sl.base + sl.top) / 2
        r = math.sqrt(radius * radius - h * h)
        area = shape(sl).area
        assert abs(area - math.pi * r * r) <= 0.01 * math.pi * radius * radius, (sl.base, sl.top)
    top_r = math.sqrt(shape(slabs[-1]).area / math.pi)
    assert top_r < 0.2 * radius


# tower 楼顶（30 米）中央
ROOF = Point(x=10, y=10, z=30)


def test_from_a_roof_anywhere_on_the_roof_counts_but_whoever_is_seen_stays_where_they_are() -> None:
    """站在楼顶中央：走到楼边就看得到楼下的人（脚下的楼不再把下面整个挡掉）；
    反过来楼下的人看楼顶中央的人，还是被楼顶挡住。"""
    street = Point(x=-30, y=10, z=0)
    assert not S.line_of_sight(M, [], ROOF, street).visible  # 从楼顶中央这一个点看不到
    assert G.visible_now(M, [], ROOF, "bldg_tower", street, None)
    assert not G.visible_now(M, [], street, None, ROOF, "bldg_tower")
    # 距离按楼顶上最近的一处算
    far = Point(x=-45, y=10, z=0)
    assert G.dist3(ROOF, far) > 56  # 从楼顶中央算超出
    assert G.sees(M, [], ROOF, "bldg_tower", far, None, 56)  # 从楼边算在范围内


def test_the_view_from_a_roof_is_the_whole_sphere_below_the_roof_too() -> None:
    slabs = S.viewshed(M, [], ROOF, "bldg_tower", 100)
    assert slabs[0].base == 0  # 一直到地面
    assert seen(slabs, -30, 10, 1)  # 楼下的街
    assert seen(slabs, 10, -40, 1)
    assert seen(slabs, 10, 10, 60)  # 头顶
    assert not seen(slabs, 10, 10, 15)  # 脚下的楼里


def test_the_view_from_a_roof_matches_point_to_point_sight() -> None:
    """楼顶：随机撒点，在视野里 <=> sees（同样按楼顶各处）。"""
    rng = random.Random(3)
    radius = 120.0
    slabs = S.viewshed(M, [], ROOF, "bldg_tower", radius)
    checked = 0
    for sl in slabs:
        if sl.top > 60:
            continue
        g = shape(sl)
        edge = g.boundary
        prepare(edge)
        h = (sl.base + sl.top) / 2
        for _ in range(300):
            x, y = rng.uniform(-100, 140), rng.uniform(-100, 140)
            if edge.distance(P2(x, y)) < 3:
                continue
            t = Point(x=x, y=y, z=h)
            inside = S.building_at(M, [], t)
            assert g.covers(P2(x, y)) == G.sees(M, [], ROOF, "bldg_tower", t, inside, radius), (
                h,
                x,
                y,
            )
            checked += 1
    assert checked > 500


def test_someone_on_a_roof_sees_a_passer_by_below() -> None:
    """持续时间的判断也按楼顶各处：楼顶上站着不动的人，看得到楼下走过的人。"""
    from smartkeeper.contracts import Track

    roof = Track(times=(0, 100), points=(ROOF, ROOF), inside=("bldg_tower",))
    walker = Track(
        times=(0, 100), points=(Point(x=-40, y=-30, z=0), Point(x=-40, y=50, z=0)), inside=(None,)
    )
    assert S.seen_spans(M, [], roof, walker, 200)
    assert not S.seen_spans(M, [], walker, roof, 200)
