"""由几个部件组成的楼：裙楼加塔楼、架空的连廊。挡视线、楼顶、楼里、落脚都按部件算。"""

from __future__ import annotations

import pytest

from smartkeeper.contracts import (
    BuildingPart,
    MapChange,
    MapData,
    MapFeature,
    MapOrigin,
    Point,
    SweepShape,
    ValidationFailed,
)
from smartkeeper.spatial import ShapelySpatial
from tests.fixtures.maps import square

S = ShapelySpatial()

# 一栋楼：裙楼 30 米占整个底座 (0..40, 0..20)，塔楼 30..180 米只占东半边 (20..40)；
# 再往东一栋独立的小楼。
PODIUM = BuildingPart(polygon=square(0, 0, 40, 20), height=30)
TOWER = BuildingPart(polygon=square(20, 0, 40, 20), height=180, min_height=30)


def towered() -> MapData:
    return MapData(
        id="towered",
        name="Towered",
        origin=MapOrigin(lon=139.7, lat=35.66),
        bounds=(-200.0, -200.0, 200.0, 200.0),
        features=(
            MapFeature(
                id="bldg_t",
                kind="building",
                name="Tower Complex",
                polygon=square(0, 0, 40, 20),
                parts=(PODIUM, TOWER),
            ),
            MapFeature(id="bldg_s", kind="building", polygon=square(60, 0, 70, 20), height=10),
        ),
    )


M = towered()


def test_the_building_s_height_comes_from_its_parts() -> None:
    f = M.feature("bldg_t")
    assert f is not None and (f.min_height, f.height) == (0.0, 180.0)
    assert f.solids() == (PODIUM, TOWER)
    g = M.feature("bldg_s")
    assert g is not None and len(g.solids()) == 1 and g.solids()[0].height == 10


def test_sight_passes_over_the_podium_but_not_through_the_tower() -> None:
    # 西边 50 米高的两点之间：只跨过裙楼（30 米）的一段看得见
    assert S.line_of_sight(M, [], Point(x=-10, y=10, z=50), Point(x=10, y=10, z=50)).visible
    # 穿过塔楼的一段看不见
    los = S.line_of_sight(M, [], Point(x=-10, y=10, z=50), Point(x=50, y=10, z=50))
    assert not los.visible and los.blockers == ("bldg_t",)


def test_standing_on_the_podium_roof_is_on_the_roof_beside_the_tower_is_inside_it() -> None:
    assert S.roof_under(M, [], Point(x=10, y=10, z=30)) == "bldg_t"
    assert S.building_at(M, [], Point(x=10, y=10, z=30)) is None
    # 塔楼底下那一块裙楼顶：是塔楼里面，不是楼顶
    assert S.roof_under(M, [], Point(x=30, y=10, z=30)) is None
    assert S.building_at(M, [], Point(x=30, y=10, z=30)) == "bldg_t"
    # 塔楼顶
    assert S.roof_under(M, [], Point(x=30, y=10, z=180)) == "bldg_t"
    # 裙楼上空 50 米、塔楼旁边：在空中，不在楼里
    assert S.building_at(M, [], Point(x=10, y=10, z=50)) is None


def test_landing_on_whichever_roof_is_below() -> None:
    assert S.surface_below(M, [], 10, 10) == (30.0, "bldg_t")
    assert S.surface_below(M, [], 30, 10) == (180.0, "bldg_t")
    assert S.surface_below(M, [], 65, 10) == (10.0, "bldg_s")
    assert S.surface_below(M, [], 100, 100) == (0.0, None)


def test_destroying_the_top_cuts_every_part() -> None:
    cut = [MapChange(feature="bldg_t", above_z=20)]
    assert S.surface_below(M, cut, 30, 10) == (20.0, "bldg_t")
    assert S.surface_below(M, cut, 10, 10) == (20.0, "bldg_t")
    assert S.line_of_sight(M, cut, Point(x=-10, y=10, z=25), Point(x=50, y=10, z=25)).visible


def test_a_spot_on_the_roof_is_on_the_highest_part_and_a_spot_on_a_lower_roof_is_clear_of_the_tower() -> (
    None
):
    top = S.building_spot(M, [], "bldg_t", None, roof=True)
    assert top.z == 180 and 20 <= top.x <= 40
    podium = S.building_spot(M, [], "bldg_t", 30.0)
    assert podium.z == 30 and S.roof_under(M, [], podium) == "bldg_t"
    floor10 = S.building_spot(M, [], "bldg_t", 30.0 + 27)
    assert S.building_at(M, [], floor10) == "bldg_t"
    ground = S.building_spot(M, [], "bldg_t", None)
    assert ground.z == 0 and S.building_at(M, [], ground) == "bldg_t"
    with pytest.raises(ValidationFailed):
        S.building_spot(M, [], "bldg_t", 200.0)


def test_one_hit_per_building_however_many_parts_are_hit() -> None:
    hit = S.within(M, [], [], Point(x=20, y=10, z=30), 15)
    assert hit.features == ("bldg_t",)
    assert len(hit.buildings) == 1 and hit.buildings[0].z_from == pytest.approx(15)
    box = S.sweep(
        M,
        [],
        [],
        SweepShape(
            kind="box",
            origin=Point(x=-10, y=10, z=25),
            toward=Point(x=0, y=10, z=25),
            length=60,
            width=4,
            height=20,
        ),
    )
    assert box.features == ("bldg_t",)
    assert (box.buildings[0].z_from, box.buildings[0].z_to) == (15.0, 35.0)


def test_listing_the_map_shows_the_building_once_with_its_highest_top() -> None:
    rows = [r for r in S.survey(M, [], None, None, None) if r.id == "bldg_t"]
    assert len(rows) == 1 and rows[0].height == 180


def test_view_from_the_podium_roof_sees_past_the_low_part() -> None:
    # 站在裙楼顶西边：塔楼挡住东边，西边的地面看得到
    from shapely.geometry import Point as P2
    from shapely.geometry import Polygon

    slabs = S.viewshed(M, [], Point(x=0.3, y=10, z=30), "bldg_t", 60)

    def seen(x: float, y: float, z: float) -> bool:
        return any(
            s.base <= z <= s.top and any(Polygon(p[0], p[1:]).covers(P2(x, y)) for p in s.polygons)
            for s in slabs
        )

    assert seen(-20, 10, 0)  # 西边楼下的街（站在裙楼边上）
    assert not seen(50, 10, 0)  # 东边被塔楼挡住
