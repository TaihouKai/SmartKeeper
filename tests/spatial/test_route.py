"""地面路线：起点、终点接到路网的那一段不穿楼。"""

from __future__ import annotations

from smartkeeper.contracts import MapData, MapFeature, MapOrigin, Point
from smartkeeper.spatial import ShapelySpatial
from tests.fixtures.maps import square

S = ShapelySpatial()


def behind_a_building() -> MapData:
    # 南边一条东西向的路（y=0）；路北是一栋楼（y 5..40）；东边一条南北向的路（x=50）。
    # 站在楼背后 (0, 45)：最近的路是南边那条（45 米），但直线过去要穿楼；东边那条 50 米，不穿楼。
    return MapData(
        id="behind",
        name="Behind",
        origin=MapOrigin(lon=139.7, lat=35.66),
        bounds=(-100.0, -50.0, 100.0, 100.0),
        features=(
            MapFeature(id="bldg_block", kind="building", polygon=square(-20, 5, 20, 40), height=20),
            MapFeature(id="road_south", kind="road", line=((-100, 0), (100, 0))),
            MapFeature(id="road_east", kind="road", line=((50, 0), (50, 100))),
        ),
    )


def crosses(m: MapData, pts: list[tuple[float, float]]) -> bool:
    from shapely.geometry import LineString, Polygon

    block = Polygon(square(-20, 5, 20, 40)[0])
    return LineString(pts).crosses(block)


def test_reaching_the_road_does_not_cut_through_a_building() -> None:
    m = behind_a_building()
    a, b = Point(x=0, y=45), Point(x=0, y=-20)
    pts = S.route(m, a, b)
    assert pts[0] == (50.0, 45.0)  # 接到东边那条路上，而不是穿楼去南边那条
    assert not crosses(m, [(a.x, a.y), *pts, (b.x, b.y)])


def test_the_far_end_too() -> None:
    m = behind_a_building()
    a, b = Point(x=0, y=-20), Point(x=0, y=45)
    pts = S.route(m, a, b)
    assert pts[-1] == (50.0, 45.0)
    assert not crosses(m, [(a.x, a.y), *pts, (b.x, b.y)])


def test_nearest_road_is_used_when_nothing_is_in_the_way() -> None:
    m = behind_a_building()
    # 楼西边、离南边的路 10 米：直接接南边的路
    pts = S.route(m, Point(x=-30, y=10), Point(x=30, y=45))
    assert pts[0] == (-30.0, 0.0)
