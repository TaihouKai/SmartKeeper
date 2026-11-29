"""看地图（kind=map 的空间查询）：KP 要给玩家指一个地方时，列出地物让它挑。"""

from __future__ import annotations

import pytest

from smartkeeper.contracts import (
    MapFeature,
    MapRow,
    PatchOp,
    Point,
    SpatialQuery,
    TargetRef,
    ValidationFailed,
)
from smartkeeper.spatial import geometry as G
from tests.engine.harness import MemoryMapStore, Table, setup_table
from tests.engine.test_space import closed, place
from tests.fixtures.maps import small_map, square


def typed_map():  # type: ignore[no-untyped-def]
    """小地图加上类型、两栋没名字的楼、同一条路的另一段。"""
    m = small_map()
    feats = [
        f.model_copy(update={"type": "amenity=hospital"}) if f.id == "bldg_low" else f
        for f in m.features
    ]
    feats += [
        MapFeature(id="bldg_shed", kind="building", polygon=square(120, 120, 130, 125), height=4),
        MapFeature(id="bldg_hall", kind="building", polygon=square(150, 150, 190, 190), height=12),
        MapFeature(
            id="road_main2", kind="road", name="Main Street", line=((-100, 190), (200, 190))
        ),
        MapFeature(id="road_alley", kind="road", line=((100, -100), (100, 200))),
    ]
    return m.model_copy(update={"features": tuple(feats)})


def table() -> Table:
    t = setup_table("single", 1)
    maps = t.engine._maps  # pyright: ignore[reportPrivateUsage]
    assert isinstance(maps, MemoryMapStore)
    maps.maps["small"] = typed_map()
    t = closed(t)
    place(t, {t.entities(t.players[0])[0]: (-50.0, -40.0, 0.0, None)})
    return t


_N = [0]


def ask(t: Table, **kw: object) -> tuple[MapRow, ...]:
    _N[0] += 1
    q = SpatialQuery.model_validate({"query_id": f"q{_N[0]}", "kind": "map", **kw})
    res = t.engine.spatial_query(t.game_id, q)
    assert res.total is not None and res.total >= len(res.rows)
    return res.rows


def test_survey_rows_say_what_how_big_how_far_and_which_way() -> None:
    m = typed_map()
    rows = {r.id: r for r in G.survey(m, [], None, None, Point(x=-50, y=-40, z=0))}
    low = rows["bldg_low"]
    assert low.type == "amenity=hospital" and low.area == 400 and low.height == 10
    assert low.bearing == "NE" and 95 < (low.distance or 0) < 100
    assert rows["lm_clock"].area == 0 and rows["lm_clock"].bearing == "NE"
    # 范围：只有圈里的；毁掉的楼不列
    near = {r.id for r in G.survey(m, [], Point(x=10, y=10, z=0), 15, None)}
    assert "bldg_tower" in near and "bldg_hall" not in near
    from smartkeeper.contracts import MapChange

    gone = [MapChange(feature="bldg_tower", status="destroyed")]
    assert "bldg_tower" not in {r.id for r in G.survey(m, gone, None, None, None)}


def test_real_places_are_found_by_name_or_type_nearest_first() -> None:
    t = table()
    me = t.entities(t.players[0])[0]
    rows = ask(t, entity=me, name="hospital clinic")
    assert [r.id for r in rows] == ["bldg_low"]
    rows = ask(t, entity=me, kinds=["building"])
    assert [r.id for r in rows][:2] == ["bldg_tower", "bldg_low"]  # 近的在前
    # 一条路的很多段只列一段（最近的），没名字的路段不列
    roads = ask(t, entity=me, kinds=["road"])
    assert [r.id for r in roads] == ["road_main"]


def test_fictional_places_pick_from_unnamed_buildings_and_named_ones_count_as_taken() -> None:
    t = table()
    me = t.entities(t.players[0])[0]
    rows = ask(t, entity=me, kinds=["building"], named=False, sort="area")
    assert [r.id for r in rows] == ["bldg_hall", "bldg_shed"]  # 大的在前
    # 剧情里给它起过名字以后就不算“没名字”了，结果里带着那个名字
    t.engine.admin_patch(
        t.game_id,
        [
            PatchOp(
                op="add",
                path="/places/pl_x",
                value={
                    "name": "Druid Grove",
                    "pos": {"x": 170, "y": 170, "z": 0},
                    "feature": "bldg_hall",
                },
            )
        ],
    )
    assert [r.id for r in ask(t, entity=me, kinds=["building"], named=False, limit=5)] == [
        "bldg_shed"
    ]
    taken = ask(t, entity=me, name="grove")
    assert taken[0].id == "bldg_hall" and taken[0].place == "Druid Grove"


def test_limit_and_area_and_bad_params() -> None:
    t = table()
    me = t.entities(t.players[0])[0]
    q = SpatialQuery(query_id="lim", kind="map", entity=me, limit=2)
    res = t.engine.spatial_query(t.game_id, q)
    assert len(res.rows) == 2 and (res.total or 0) > 2
    around = ask(t, center={"kind": "feature", "id": "park_green"}, radius=10)
    assert {r.id for r in around} >= {"park_green", "lm_clock"}
    assert all(r.distance is not None for r in around)  # 没给 entity：从 center 算
    with pytest.raises(ValidationFailed):
        t.engine.spatial_query(
            t.game_id,
            SpatialQuery(
                query_id="bad", kind="map", center=TargetRef(kind="feature", id="park_green")
            ),
        )
