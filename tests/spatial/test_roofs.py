"""斜屋顶：顶面是三角面拼成的。挡视线、视野、连续时间的看见、站在屋顶上、坡度、在屋顶上走，都按真实的斜面算。

手写的一栋双坡顶的楼：平面 0..20 × 0..10，屋檐 10 米，屋脊沿 y = 5、高 RIDGE（坡度 30°）；
旁边一栋同样的楼但坡度 60°（STEEP，平面 40..60 × 0..10）。"""

from __future__ import annotations

import math
import random

import pytest
from shapely.geometry import Point as P2
from shapely.geometry import Polygon
from shapely.ops import unary_union

from smartkeeper.contracts import (
    BuildingPart,
    MapData,
    MapFeature,
    MapOrigin,
    Point,
    RoofTriangle,
    Track,
    ViewSlab,
)
from smartkeeper.spatial import ShapelySpatial
from smartkeeper.spatial import geometry as G
from tests.fixtures.maps import square

S = ShapelySpatial()
EAVE = 10.0
RIDGE = EAVE + 5 * math.tan(math.radians(30))
STEEP_RIDGE = EAVE + 5 * math.tan(math.radians(60))


def gable(x0: float, ridge: float) -> tuple[RoofTriangle, ...]:
    """平面 x0..x0+20 × 0..10 的双坡顶：屋脊沿 y = 5。"""
    x1 = x0 + 20
    s0, s1 = (x0, 0.0, EAVE), (x1, 0.0, EAVE)
    r0, r1 = (x0, 5.0, ridge), (x1, 5.0, ridge)
    n0, n1 = (x0, 10.0, EAVE), (x1, 10.0, EAVE)
    return ((s0, s1, r1), (s0, r1, r0), (r0, r1, n1), (r0, n1, n0))


def roofs() -> MapData:
    return MapData(
        id="roofs",
        name="Roofs",
        origin=MapOrigin(lon=139.7, lat=35.66),
        bounds=(-200.0, -200.0, 200.0, 200.0),
        features=(
            MapFeature(
                id="bldg_gable",
                kind="building",
                polygon=square(0, 0, 20, 10),
                parts=(BuildingPart(polygon=square(0, 0, 20, 10), roof=gable(0, RIDGE)),),
            ),
            MapFeature(
                id="bldg_steep",
                kind="building",
                polygon=square(40, 0, 60, 10),
                parts=(BuildingPart(polygon=square(40, 0, 60, 10), roof=gable(40, STEEP_RIDGE)),),
            ),
        ),
    )


M = roofs()


def roof_z(x: float, y: float, ridge: float = RIDGE) -> float:
    return ridge - (ridge - EAVE) * abs(y - 5) / 5


def test_the_building_is_as_tall_as_its_ridge() -> None:
    f = M.feature("bldg_gable")
    assert f is not None and f.height == pytest.approx(RIDGE)


def test_standing_on_the_slope_and_its_steepness() -> None:
    p = Point(x=10, y=2.5, z=roof_z(10, 2.5))
    assert S.roof_under(M, [], p) == "bldg_gable"
    foot = S.footing(M, [], p)
    assert foot is not None and foot[0] == "bldg_gable" and foot[1] == pytest.approx(30)
    steep = S.footing(M, [], Point(x=50, y=2.5, z=roof_z(50, 2.5, STEEP_RIDGE)))
    assert steep is not None and steep[1] == pytest.approx(60)
    # 屋檐高度、屋脊下面：在楼里
    assert S.building_at(M, [], Point(x=10, y=5, z=EAVE)) == "bldg_gable"
    assert S.surface_below(M, [], 10, 5) == (pytest.approx(RIDGE), "bldg_gable")


def test_sight_goes_over_the_ridge_but_not_through_it() -> None:
    a, b = Point(x=10, y=-20, z=RIDGE - 0.2), Point(x=10, y=30, z=RIDGE - 0.2)
    assert S.line_of_sight(M, [], a, b).blockers == ("bldg_gable",)
    a2, b2 = Point(x=10, y=-20, z=RIDGE + 0.2), Point(x=10, y=30, z=RIDGE + 0.2)
    assert S.line_of_sight(M, [], a2, b2).visible
    # 比屋檐高、比屋脊低，但只擦过屋檐那一角：从南边往东边斜着看，屋檐处的顶比视线低
    c, d = Point(x=-5, y=-0.5, z=EAVE + 0.5), Point(x=25, y=1.0, z=EAVE + 0.5)
    assert S.line_of_sight(M, [], c, d).visible


def seen(slabs: tuple[ViewSlab, ...], x: float, y: float, h: float) -> bool:
    sl = [s for s in slabs if s.base <= h < s.top]
    if not sl:
        return False
    g = unary_union([Polygon(p[0], list(p[1:])) for p in sl[0].polygons])
    return g.covers(P2(x, y))


def test_the_view_matches_point_to_point_sight_around_sloped_roofs() -> None:
    rng = random.Random(11)
    for o in (
        Point(x=10, y=-15, z=0),
        Point(x=10, y=2.5, z=roof_z(10, 2.5)),
        Point(x=-30, y=5, z=20),
    ):
        slabs = S.viewshed(M, [], o, None, 80)
        bad = 0
        for _ in range(300):
            x, y = rng.uniform(-60, 80), rng.uniform(-60, 70)
            h = rng.uniform(0, 30)
            if not 0 < math.dist((x, y), (o.x, o.y)) < 70 or abs(h - o.z) > 50:
                continue
            want = G.sees(M, [], o, None, Point(x=x, y=y, z=h), None, 80)
            # 层的高度取中间，切层的边上可能差一点：只比远离层边界的点
            sl = [s for s in slabs if s.base <= h < s.top]
            if sl and min(h - sl[0].base, sl[0].top - h) < 0.3:
                continue
            if S.building_at(M, [], Point(x=x, y=y, z=h)) is not None:
                continue
            bad += want != seen(slabs, x, y, (sl[0].base + sl[0].top) / 2 if sl else h)
        assert bad <= 6, bad


def test_walking_past_a_sloped_roof_is_seen_exactly_when_the_ridge_stops_hiding_him() -> None:
    """站在南边地面上看，有人从北边地面爬到高处：屋脊挡住，高过视线那一刻起看得到。和逐点判断一致。"""
    obs = Track(
        times=(0, 100), points=(Point(x=10, y=-20, z=0), Point(x=10, y=-20, z=0)), inside=(None,)
    )
    climb = Track(
        times=(0, 100), points=(Point(x=10, y=30, z=0), Point(x=10, y=30, z=40)), inside=(None,)
    )
    spans = S.seen_spans(M, [], obs, climb, 500)
    for t in [k + 0.5 for k in range(100)]:
        p = Point(x=10, y=30, z=0.4 * t)
        want = G.sees(M, [], Point(x=10, y=-20, z=0), None, p, None, 500)
        got = any(a <= t <= b for a, b in spans)
        assert want == got, t


def test_walking_over_the_ridge_follows_the_roof() -> None:
    a = Point(x=2, y=1, z=roof_z(2, 1))
    b = Point(x=18, y=9, z=roof_z(18, 9))
    path = S.roof_path(M, [], "bldg_gable", a, b, 45, 0.5)
    assert path is not None and path
    for p in path:
        assert p.z == pytest.approx(roof_z(p.x, p.y), abs=1e-6)  # 贴着屋顶
    assert any(abs(p.y - 5) < 0.2 for p in path)  # 经过屋脊
    # 能走的坡度只有 20°：走不过去
    assert S.roof_path(M, [], "bldg_gable", a, b, 20, 0.5) is None
    # 60° 的屋顶：45° 的人走不了
    s1, s2 = (
        Point(x=42, y=1, z=roof_z(42, 1, STEEP_RIDGE)),
        Point(x=58, y=9, z=roof_z(58, 9, STEEP_RIDGE)),
    )
    assert S.roof_path(M, [], "bldg_steep", s1, s2, 45, 0.5) is None
    assert S.roof_path(M, [], "bldg_steep", s1, s2, 70, 0.5) is not None


def test_a_spot_on_the_roof_is_on_the_slope() -> None:
    top = S.building_spot(M, [], "bldg_gable", None, roof=True)
    assert top.z == pytest.approx(roof_z(top.x, top.y))
    assert S.roof_under(M, [], top) == "bldg_gable"
