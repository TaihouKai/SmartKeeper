"""手写的小地图（米制坐标），只用 contracts 构造，不依赖 mapdata。"""

from __future__ import annotations

from smartkeeper.contracts import BuildingPart, MapData, MapFeature, MapOrigin, RoofTriangle


def square(x0: float, y0: float, x1: float, y1: float) -> tuple[tuple[tuple[float, float], ...]]:
    return (((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)),)


def small_map() -> MapData:
    return MapData(
        id="small",
        name="Small",
        origin=MapOrigin(lon=139.7, lat=35.66),
        bounds=(-100.0, -100.0, 200.0, 200.0),
        features=(
            MapFeature(
                id="bldg_tower",
                kind="building",
                name="Tower",
                polygon=square(0, 0, 20, 20),
                height=30,
            ),
            MapFeature(
                id="bldg_low",
                kind="building",
                name="Low House",
                polygon=square(40, 0, 60, 20),
                height=10,
            ),
            MapFeature(
                id="bldg_float",
                kind="building",
                name="Skybridge",
                polygon=square(80, 0, 90, 20),
                height=40,
                min_height=20,
            ),
            MapFeature(
                id="road_main", kind="road", name="Main Street", line=((-100, -10), (200, -10))
            ),
            MapFeature(
                id="park_green", kind="park", name="Green Park", polygon=square(0, 50, 50, 100)
            ),
            MapFeature(id="lm_clock", kind="landmark", name="Clock", point=(25.0, 75.0)),
        ),
    )


def gable_roof(
    x0: float, y0: float, x1: float, y1: float, eave: float, ridge: float
) -> tuple[RoofTriangle, ...]:
    """x0..x1 × y0..y1 的双坡顶：屋脊沿 y 方向的中线、高 ridge，南北两边屋檐高 eave。"""
    ym = (y0 + y1) / 2
    s0, s1 = (x0, y0, eave), (x1, y0, eave)
    r0, r1 = (x0, ym, ridge), (x1, ym, ridge)
    n0, n1 = (x0, y1, eave), (x1, y1, eave)
    return ((s0, s1, r1), (s0, r1, r0), (r0, r1, n1), (r0, n1, n0))


def roofs_map() -> MapData:
    """斜屋顶的小地图：gentle 是 30° 的双坡顶（0..20 × 0..10，屋檐 10 米）；steep 是 60° 的（40..60 × 0..10）；
    一条路 y = -10。"""
    import math

    gentle = 10 + 5 * math.tan(math.radians(30))
    steep = 10 + 5 * math.tan(math.radians(60))
    return MapData(
        id="roofs",
        name="Roofs",
        origin=MapOrigin(lon=139.7, lat=35.66),
        bounds=(-100.0, -100.0, 200.0, 200.0),
        features=(
            MapFeature(
                id="bldg_gentle",
                kind="building",
                name="Gentle",
                polygon=square(0, 0, 20, 10),
                parts=(
                    BuildingPart(
                        polygon=square(0, 0, 20, 10), roof=gable_roof(0, 0, 20, 10, 10, gentle)
                    ),
                ),
            ),
            MapFeature(
                id="bldg_steep",
                kind="building",
                name="Steep",
                polygon=square(40, 0, 60, 10),
                parts=(
                    BuildingPart(
                        polygon=square(40, 0, 60, 10), roof=gable_roof(40, 0, 60, 10, 10, steep)
                    ),
                ),
            ),
            MapFeature(
                id="road_main", kind="road", name="Main Street", line=((-100, -10), (200, -10))
            ),
        ),
    )
