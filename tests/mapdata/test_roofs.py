"""屋顶形状 → 三角面：铺满轮廓、屋脊和屋檐的高度对、坡度对；导入时按 OSM 标签生成。"""

from __future__ import annotations

import math

import pytest
from shapely.geometry import Point as P2
from shapely.geometry import Polygon
from shapely.ops import unary_union

from smartkeeper.contracts import RoofTriangle
from smartkeeper.mapdata import convert
from smartkeeper.mapdata.roofs import roof_triangles


def cover(tris: tuple[RoofTriangle, ...]) -> Polygon:
    g = unary_union([Polygon([(v[0], v[1]) for v in t]) for t in tris])
    assert isinstance(g, Polygon)
    return g


def z_at(tris: tuple[RoofTriangle, ...], x: float, y: float) -> float:
    for t in tris:
        if Polygon([(v[0], v[1]) for v in t]).buffer(1e-6).covers(P2(x, y)):
            (x1, y1, z1), (x2, y2, z2), (x3, y3, z3) = t
            det = (y2 - y3) * (x1 - x3) + (x3 - x2) * (y1 - y3)
            l1 = ((y2 - y3) * (x - x3) + (x3 - x2) * (y - y3)) / det
            l2 = ((y3 - y1) * (x - x3) + (x1 - x3) * (y - y3)) / det
            return l1 * z1 + l2 * z2 + (1 - l1 - l2) * z3
    raise AssertionError((x, y))


RECT = Polygon([(0, 0), (30, 0), (30, 10), (0, 10)])


def test_a_gabled_roof_has_its_ridge_along_the_long_side() -> None:
    tris = roof_triangles({"roof:shape": "gabled"}, RECT, 10, 15)
    assert cover(tris).symmetric_difference(RECT).area < 0.01
    assert z_at(tris, 15, 5) == pytest.approx(15)  # 屋脊在中线
    assert z_at(tris, 15, 0) == pytest.approx(10)  # 屋檐
    assert z_at(tris, 15, 2.5) == pytest.approx(12.5)


def test_a_skillion_roof_falls_toward_its_direction() -> None:
    tris = roof_triangles({"roof:shape": "skillion", "roof:direction": "S"}, RECT, 10, 14)
    assert z_at(tris, 15, 10) == pytest.approx(14)
    assert z_at(tris, 15, 0) == pytest.approx(10)


def test_a_dome_on_a_round_building_is_a_hemisphere() -> None:
    circle = P2(0, 0).buffer(20, quad_segs=32)
    assert isinstance(circle, Polygon)
    tris = roof_triangles({"roof:shape": "dome"}, circle, 30, 50)
    assert z_at(tris, 0, 0) == pytest.approx(50, abs=0.6)
    # 半径一半处：半球的高度 sqrt(1 - 0.5²) ≈ 0.87
    assert z_at(tris, 10, 0) == pytest.approx(30 + 20 * math.sqrt(1 - 0.25), abs=1.0)
    assert z_at(tris, 19.9, 0) < 35


def test_a_hipped_roof_rises_toward_the_middle_from_every_side() -> None:
    tris = roof_triangles({"roof:shape": "hipped"}, RECT, 10, 13)
    assert z_at(tris, 15, 5) == pytest.approx(13, abs=0.3)
    assert z_at(tris, 0.01, 5) == pytest.approx(10, abs=0.1)  # 山墙那头也是低的


def test_flat_and_unknown_shapes_stay_flat() -> None:
    assert roof_triangles({"roof:shape": "flat"}, RECT, 10, 15) == ()
    assert roof_triangles({"roof:shape": "something"}, RECT, 10, 15) == ()


def way(id: int, tags: dict[str, str], pts: list[tuple[float, float]]) -> dict[str, object]:
    return {
        "type": "way",
        "id": id,
        "tags": tags,
        "geometry": [{"lon": a, "lat": b} for a, b in pts],
    }


def test_import_reads_roof_shape_and_heights() -> None:
    lon, lat, d = 139.7000, 35.6600, 0.0003
    sq = [(lon, lat), (lon + d, lat), (lon + d, lat + d / 2), (lon, lat + d / 2), (lon, lat)]
    data = {
        "elements": [
            # 写了总高和屋顶高：屋檐 = 20 - 6
            way(
                1,
                {"building": "church", "height": "20", "roof:shape": "gabled", "roof:height": "6"},
                sq,
            ),
            # 只写了层数：屋檐 = 3 层 × 3 米，屋顶在上面
            way(
                2,
                {
                    "building": "house",
                    "building:levels": "3",
                    "roof:shape": "hipped",
                    "roof:height": "4",
                },
                [(x + 2 * d, y) for x, y in sq],
            ),
            # 平顶：没有部件
            way(
                3,
                {"building": "yes", "height": "12", "roof:shape": "flat"},
                [(x + 4 * d, y) for x, y in sq],
            ),
        ]
    }
    m = convert(data, map_id="t", name="T", bbox=(35.659, 139.699, 35.662, 139.703))
    by = {f.id: f for f in m.features}
    church = by["bldg_1"]
    assert len(church.parts) == 1 and church.parts[0].roof
    assert church.height == pytest.approx(20) and min(
        v[2] for t in church.parts[0].roof for v in t
    ) == pytest.approx(14)
    house = by["bldg_2"]
    assert house.height == pytest.approx(13, abs=0.3)
    assert min(v[2] for t in house.parts[0].roof for v in t) == pytest.approx(9)
    assert by["bldg_3"].parts == () and by["bldg_3"].height == 12
