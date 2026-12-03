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


def through(pts: list[tuple[float, float]], *blocks: tuple[float, float, float, float]) -> bool:
    from shapely.geometry import LineString, box

    line = LineString(pts)
    return any(line.crosses(box(*b)) or line.within(box(*b)) for b in blocks)


def test_off_road_walking_goes_around_the_building_not_along_the_road() -> None:
    m = behind_a_building()
    a, b = Point(x=0, y=45), Point(x=0, y=-20)
    pts = S.route(m, a, b, roads=False)
    full = [(a.x, a.y), *pts, (b.x, b.y)]
    assert pts and not crosses(m, full)
    # 绕楼角走，比沿东边那条路（先往东 50 米）近得多
    from shapely.geometry import LineString

    assert LineString(full).length < 100
    assert all(abs(x) < 25 for x, _ in pts)


def island_road() -> MapData:
    # 一栋大楼（-30..30 × 0..40）的北边有一小段孤立的路（y=45，和别的路不连）；南边一条长路（y=-10），
    # 西边一条南北向的路（x=-60）从南边的路一直通到北边，但到不了那一小段（隔着 20 米空地）。
    return MapData(
        id="island",
        name="Island",
        origin=MapOrigin(lon=139.7, lat=35.66),
        bounds=(-100.0, -50.0, 100.0, 100.0),
        features=(
            MapFeature(id="bldg_big", kind="building", polygon=square(-30, 0, 30, 40), height=30),
            MapFeature(id="road_bit", kind="road", line=((-20, 45), (20, 45))),
            MapFeature(id="road_south", kind="road", line=((-100, -10), (100, -10))),
            MapFeature(id="road_west", kind="road", line=((-60, -10), (-60, 100))),
        ),
    )


def test_an_isolated_bit_of_road_is_joined_to_the_network() -> None:
    m = island_road()
    a, b = Point(x=0, y=48), Point(x=0, y=-20)  # 站在那一小段路边上，要去楼南边
    pts = S.route(m, a, b)
    full = [(a.x, a.y), *pts, (b.x, b.y)]
    assert pts, "接上了路网，不是直线"
    assert not through(full, (-30, 0, 30, 40))


def test_a_road_through_a_building_is_a_passage() -> None:
    # 楼（-30..30 × 0..40）中间有一条南北向的路穿过（车站的通道）：不沿路走也可以从通道穿过去
    m = MapData(
        id="passage",
        name="Passage",
        origin=MapOrigin(lon=139.7, lat=35.66),
        bounds=(-100.0, -50.0, 100.0, 100.0),
        features=(
            MapFeature(
                id="bldg_station", kind="building", polygon=square(-30, 0, 30, 40), height=15
            ),
            MapFeature(id="road_through", kind="road", line=((0, -20), (0, 60))),
        ),
    )
    a, b = Point(x=1, y=-10), Point(x=1, y=50)
    for roads in (True, False):
        pts = S.route(m, a, b, roads=roads)
        full = [(a.x, a.y), *pts, (b.x, b.y)]
        assert all(abs(x) <= 2.5 for x, _ in full), (roads, full)  # 走通道，不绕楼


def test_without_a_connected_road_walking_still_goes_around_buildings() -> None:
    # 只有楼北边一小段路，没有别的路：沿路走也连不上，就绕开楼走（以前是穿楼走直线）
    m = MapData(
        id="noroad",
        name="No road",
        origin=MapOrigin(lon=139.7, lat=35.66),
        bounds=(-100.0, -50.0, 100.0, 100.0),
        features=(
            MapFeature(id="bldg_big", kind="building", polygon=square(-30, 0, 30, 40), height=30),
            MapFeature(id="road_bit", kind="road", line=((-20, 45), (20, 45))),
            MapFeature(
                id="bldg_wall", kind="building", polygon=square(-100, 60, 100, 70), height=30
            ),
        ),
    )
    a, b = Point(x=0, y=50), Point(x=0, y=-20)
    pts = S.route(m, a, b)
    assert pts and not through(
        [(a.x, a.y), *pts, (b.x, b.y)], (-30, 0, 30, 40), (-100, 60, 100, 70)
    )
