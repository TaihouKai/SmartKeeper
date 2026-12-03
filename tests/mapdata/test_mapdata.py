"""mapdata 的单独测试：几栋建筑的样例数据，不导入 eventlog、world、kp、web。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from smartkeeper.contracts import ValidationFailed
from smartkeeper.mapdata import (
    FileMapStore,
    building_height,
    building_min_height,
    convert,
    display_geojson,
    dump_map,
    floor_z,
    parse_map,
    to_lonlat,
    to_meters,
)

LON0, LAT0 = 139.70, 35.66


def test_height_rules() -> None:
    assert building_height({"building": "yes", "height": "42.5"}) == 42.5
    assert building_height({"building": "yes", "height": "12 m", "building:levels": "9"}) == 12
    assert building_height({"building": "yes", "building:levels": "7"}) == 21
    assert building_height({"building": "house"}) == 6
    assert building_height({"building": "nonsense"}) == 9
    assert building_height({"building": "office"}, {"office": 50, "default": 1}) == 50
    assert building_height({"building": "yes", "height": "junk", "building:levels": "2"}) == 6
    assert building_min_height({"min_height": "20"}) == 20
    assert building_min_height({"building:min_level": "3"}) == 9
    assert building_min_height({}) == 0


def test_floor_z() -> None:
    assert floor_z(1) == 0
    assert floor_z(5) == 12
    assert floor_z(-1) == -3


@given(st.floats(-0.04, 0.04), st.floats(-0.04, 0.04))
def test_projection_roundtrip_under_1m(dlon: float, dlat: float) -> None:
    lon, lat = LON0 + dlon, LAT0 + dlat
    x, y = to_meters(LON0, LAT0, lon, lat)
    lon2, lat2 = to_lonlat(LON0, LAT0, x, y)
    x2, y2 = to_meters(LON0, LAT0, lon2, lat2)
    assert abs(x - x2) < 1 and abs(y - y2) < 1
    assert abs(lon - lon2) * 90000 < 1 and abs(lat - lat2) * 111000 < 1


def test_projection_axes() -> None:
    x, y = to_meters(LON0, LAT0, LON0 + 0.01, LAT0)
    assert 890 < x < 920 and abs(y) < 5  # 向东约 900 米
    x, y = to_meters(LON0, LAT0, LON0, LAT0 + 0.01)
    assert abs(x) < 1 and 1100 < y < 1120  # 向北约 1110 米


def way(id: int, tags: dict[str, str], pts: list[tuple[float, float]]) -> dict[str, object]:
    return {
        "type": "way",
        "id": id,
        "tags": tags,
        "geometry": [{"lon": a, "lat": b} for a, b in pts],
    }


def sq(lon: float, lat: float, d: float = 0.0002) -> list[tuple[float, float]]:
    return [(lon, lat), (lon + d, lat), (lon + d, lat + d), (lon, lat + d), (lon, lat)]


SAMPLE = {
    "elements": [
        way(1, {"building": "yes", "height": "45"}, sq(139.7000, 35.6600)),
        way(
            2,
            {"building": "apartments", "building:levels": "4", "name": "Flat"},
            sq(139.7010, 35.6600),
        ),
        way(3, {"building": "house"}, sq(139.7020, 35.6600)),
        way(
            4, {"highway": "primary", "name": "Big Road"}, [(139.699, 35.6595), (139.703, 35.6595)]
        ),
        way(5, {"highway": "footway"}, [(139.699, 35.6596), (139.703, 35.6596)]),
        way(6, {"leisure": "park", "name": "Park"}, sq(139.7000, 35.6610, 0.0005)),
        {
            "type": "node",
            "id": 7,
            "lat": 35.6605,
            "lon": 139.7005,
            "tags": {"name": "Statue", "tourism": "artwork"},
        },
        {"type": "node", "id": 8, "lat": 35.6605, "lon": 139.7005, "tags": {"amenity": "bench"}},
    ]
}


def test_convert_and_roundtrip(tmp_path: Path) -> None:
    m = convert(SAMPLE, map_id="t", name="T", bbox=(35.659, 139.699, 35.662, 139.703))
    by = {f.id: f for f in m.features}
    assert set(by) == {"bldg_1", "bldg_2", "bldg_3", "road_4", "park_6", "lm_7"}
    assert (by["bldg_1"].height, by["bldg_2"].height, by["bldg_3"].height) == (45, 12, 6)
    assert by["bldg_2"].name == "Flat"
    x0, y0, x1, y1 = m.bounds
    assert x0 < 0 < x1 and y0 < 0 < y1
    text = dump_map(m)
    again = parse_map(text)
    assert again.features == m.features
    store = FileMapStore(tmp_path)
    store.save("t", text)
    assert store.list_ids() == ["t"]
    assert store.load("t").id == "t"
    disp = display_geojson(again)
    coords = disp["features"][0]["geometry"]["coordinates"][0][0]
    assert abs(coords[0] - 139.7) < 0.001 and abs(coords[1] - 35.66) < 0.001


def test_types_are_kept_and_named_facility_areas_become_landmarks() -> None:
    from smartkeeper.mapdata.importer import feature_type

    assert feature_type({"building": "yes"}) == ""
    assert feature_type(
        {"amenity": "place_of_worship", "religion": "shinto", "building": "yes"}
    ) == ("amenity=place_of_worship, religion=shinto")
    data = {
        "elements": [
            *SAMPLE["elements"],  # type: ignore[misc]
            way(9, {"amenity": "hospital", "name": "General"}, sq(139.7015, 35.6612, 0.0004)),
            way(10, {"amenity": "parking"}, sq(139.7015, 35.6612)),  # 没名字、不是要找的设施
        ]
    }
    m = convert(data, map_id="t", name="T", bbox=(35.659, 139.699, 35.662, 139.703))
    by = {f.id: f for f in m.features}
    assert by["bldg_2"].type == "building=apartments" and by["bldg_1"].type == ""
    assert by["lm_7"].type == "tourism=artwork"
    assert by["lm_w9"].kind == "landmark" and by["lm_w9"].type == "amenity=hospital"
    assert "lm_w10" not in by
    assert parse_map(dump_map(m)).features == m.features  # type 写进文件、读得回来


def test_enrich_adds_types_and_facilities_without_touching_shapes() -> None:
    from smartkeeper.mapdata.importer import enrich

    old = convert(
        {
            "elements": [
                {
                    **e,
                    "tags": {
                        k: v
                        for k, v in e["tags"].items()
                        if k in ("name", "height", "highway", "leisure", "building", "tourism")
                    },
                }
                for e in SAMPLE["elements"]
                if e.get("type") == "way"
            ]
        },  # type: ignore[union-attr]
        map_id="t",
        name="T",
        bbox=(35.659, 139.699, 35.662, 139.703),
    )
    old = old.model_copy(
        update={"features": tuple(f.model_copy(update={"type": ""}) for f in old.features)}
    )
    data = {
        "elements": [
            *SAMPLE["elements"],  # type: ignore[misc]
            {
                "type": "node",
                "id": 11,
                "lat": 35.6601,
                "lon": 139.7001,
                "tags": {"name": "Koban", "amenity": "police"},
            },
            {
                "type": "node",
                "id": 12,
                "lat": 36.0,
                "lon": 140.0,
                "tags": {"name": "Far", "amenity": "police"},
            },
        ]
    }
    new = enrich(old, data)
    by = {f.id: f for f in new.features}
    for f in old.features:  # 形状、高度、id 一概不动
        assert by[f.id].model_copy(update={"type": ""}) == f
    assert by["bldg_2"].type == "building=apartments"
    assert by["lm_11"].type == "amenity=police" and "lm_12" not in by  # 范围外的不加
    x, _y = by["lm_11"].point  # type: ignore[misc]
    assert abs(x - old.feature("bldg_1").polygon[0][0][0]) < 15  # type: ignore[union-attr]


@pytest.mark.parametrize(
    "mutate",
    [
        lambda b: b.update(type="Nope"),
        lambda b: b.pop("smartkeeper"),
        lambda b: b["features"][0]["properties"].update(kind="castle"),
        lambda b: b["features"][0]["properties"].update(height=-1),
        lambda b: b["features"].append(b["features"][0]),
        lambda b: b["features"][0]["geometry"].update(coordinates=[[[0, 0], [1, 1], [0, 0]]]),
    ],
)
def test_invalid_maps_rejected(mutate: object) -> None:
    m = convert(SAMPLE, map_id="t", name="T")
    body = json.loads(dump_map(m))
    mutate(body)  # type: ignore[operator]
    with pytest.raises(ValidationFailed):
        parse_map(json.dumps(body))


def test_bad_map_id(tmp_path: Path) -> None:
    with pytest.raises(ValidationFailed):
        FileMapStore(tmp_path).load("../etc")


def relation(
    id: int, tags: dict[str, str], members: list[tuple[str, int, list[tuple[float, float]]]]
) -> dict[str, object]:
    return {
        "type": "relation",
        "id": id,
        "tags": {"type": "multipolygon", **tags},
        "members": [
            {
                "type": "way",
                "ref": ref,
                "role": role,
                "geometry": [{"lon": a, "lat": b} for a, b in pts],
            }
            for role, ref, pts in members
        ],
    }


def test_multipolygon_buildings_keep_their_courtyards_and_split_outer_rings() -> None:
    lon, lat, d = 139.7000, 35.6600, 0.0006
    # 外圈分成两段（OSM 里常见），中间一个天井
    outer_a = [(lon, lat), (lon + d, lat), (lon + d, lat + d)]
    outer_b = [(lon + d, lat + d), (lon, lat + d), (lon, lat)]
    hole = sq(lon + d / 3, lat + d / 3, d / 3)
    data = {
        "elements": [
            relation(
                50,
                {"building": "yes", "name": "Court House", "height": "20"},
                [("outer", 501, outer_a), ("outer", 502, outer_b), ("inner", 503, hole)],
            ),
            # 外圈本身也标了 building 的线：不另算一栋
            way(502, {"building": "yes"}, [*outer_b, outer_b[0]]),
        ]
    }
    m = convert(data, map_id="t", name="T", bbox=(35.659, 139.699, 35.662, 139.703))
    bldgs = [f for f in m.features if f.kind == "building"]
    assert [f.id for f in bldgs] == ["bldg_r50"]
    f = bldgs[0]
    assert f.name == "Court House" and f.height == 20
    assert f.polygon is not None and len(f.polygon) == 2  # 外圈加天井
    parse_map(dump_map(m))  # 写出去再读回来仍然合法


def test_shapes_stay_valid_after_rounding_to_centimetres() -> None:
    """一栋楼中间有一道 8 毫米宽的缝：浮点下合法，取整到厘米后缝的两条边重合。转换结果写出去要能读回来。"""
    bbox = (35.659, 139.699, 35.662, 139.703)
    o = convert({"elements": []}, map_id="t", name="T", bbox=bbox).origin
    ring = [(0, 0), (10, 0), (10, 4.996), (2, 4.996), (2, 5.004), (10, 5.004), (10, 10), (0, 10)]
    pts = [to_lonlat(o.lon, o.lat, x, y) for x, y in [*ring, ring[0]]]
    m = convert({"elements": [way(70, {"building": "yes"}, pts)]}, map_id="t", name="T", bbox=bbox)
    assert [f.id for f in m.features if f.kind == "building"] == ["bldg_70"]
    parse_map(dump_map(m))


def test_building_parts_go_into_their_building() -> None:
    lon, lat, d = 139.7000, 35.6600, 0.0004
    data = {
        "elements": [
            way(
                60, {"building": "commercial", "name": "Complex", "height": "180"}, sq(lon, lat, d)
            ),
            # 裙楼占整个底座，塔楼只占东半边、从 30 米起
            way(61, {"building:part": "yes", "height": "30"}, sq(lon, lat, d)),
            way(
                62,
                {"building:part": "yes", "height": "180", "min_height": "30"},
                [
                    (lon + d / 2, lat),
                    (lon + d, lat),
                    (lon + d, lat + d),
                    (lon + d / 2, lat + d),
                    (lon + d / 2, lat),
                ],
            ),
            # 没写高度的部件取整栋的高度
            way(63, {"building:part": "yes"}, sq(lon + d / 4, lat + d / 4, d / 8)),
            # 不在任何楼里的部件自己算一栋
            way(64, {"building:part": "yes", "building:levels": "2"}, sq(lon + 3 * d, lat, d / 2)),
        ]
    }
    m = convert(data, map_id="t", name="T", bbox=(35.659, 139.699, 35.662, 139.703))
    by = {f.id: f for f in m.features}
    assert set(by) == {"bldg_60", "bldgpart_64"}
    c = by["bldg_60"]
    assert sorted((p.min_height, p.height) for p in c.parts) == [(0, 30), (0, 180), (30, 180)]
    assert (c.min_height, c.height) == (0, 180)
    assert by["bldgpart_64"].height == 6 and not by["bldgpart_64"].parts
    again = parse_map(dump_map(m))
    assert again.features == m.features
    disp = display_geojson(again)
    pieces = [x for x in disp["features"] if x["properties"]["id"] == "bldg_60"]
    assert len(pieces) == 3 and {x["properties"]["top"] for x in pieces} == {180}


def test_parts_given_in_levels_use_the_building_s_own_floor_height() -> None:
    lon, lat, d = 139.7000, 35.6600, 0.0004
    data = {
        "elements": [
            # 整栋 220 米 44 层：一层 5 米
            way(
                70,
                {"building": "office", "height": "220", "building:levels": "44"},
                sq(lon, lat, d),
            ),
            way(71, {"building:part": "yes", "building:levels": "40"}, sq(lon, lat, d)),
            way(
                72,
                {"building:part": "yes", "building:levels": "44", "building:min_level": "40"},
                sq(lon + d / 4, lat + d / 4, d / 2),
            ),
        ]
    }
    m = convert(data, map_id="t", name="T", bbox=(35.659, 139.699, 35.662, 139.703))
    f = m.feature("bldg_70")
    assert f is not None
    assert sorted((p.min_height, p.height) for p in f.parts) == [(0, 200), (200, 220)]


def test_an_outline_lower_than_its_tower_is_the_podium() -> None:
    # 轮廓画的是 5 层的裙楼，塔楼画成从第 5 层起的部件：裙楼不能丢（不然塔楼悬空）
    lon, lat, d = 139.7000, 35.6600, 0.0004
    data = {
        "elements": [
            way(80, {"building": "retail", "building:levels": "5"}, sq(lon, lat, d)),
            way(
                81,
                {"building:part": "yes", "building:levels": "24", "building:min_level": "5"},
                sq(lon, lat, d / 2),
            ),
        ]
    }
    m = convert(data, map_id="t", name="T", bbox=(35.659, 139.699, 35.662, 139.703))
    f = m.feature("bldg_80")
    assert f is not None
    assert sorted((p.min_height, p.height) for p in f.parts) == [(0, 15), (15, 72)]


def test_the_part_of_an_outline_no_part_covers_keeps_the_outline_s_height() -> None:
    # 只把塔楼画成部件、只占西半边：东半边按整栋的高度算，不会变成空地
    lon, lat, d = 139.7000, 35.6600, 0.0004
    data = {
        "elements": [
            way(90, {"building": "yes", "height": "100"}, sq(lon, lat, d)),
            way(
                91,
                {"building:part": "yes", "height": "100"},
                [
                    (lon, lat),
                    (lon + d / 2, lat),
                    (lon + d / 2, lat + d),
                    (lon, lat + d),
                    (lon, lat),
                ],
            ),
        ]
    }
    m = convert(data, map_id="t", name="T", bbox=(35.659, 139.699, 35.662, 139.703))
    f = m.feature("bldg_90")
    assert f is not None and len(f.parts) == 2
    from shapely.geometry import Polygon

    total = sum(Polygon(p.polygon[0], p.polygon[1:]).area for p in f.parts)
    assert f.polygon is not None
    assert abs(total - Polygon(f.polygon[0]).area) < 0.02 * total


def test_a_roof_park_stays_a_park_too() -> None:
    lon, lat, d = 139.7000, 35.6600, 0.0004
    data = {
        "elements": [
            way(95, {"building": "commercial", "building:levels": "3"}, sq(lon, lat, d)),
            way(
                96,
                {"building:part": "roof", "leisure": "park", "name": "Roof Park"},
                sq(lon, lat, d),
            ),
        ]
    }
    m = convert(data, map_id="t", name="T", bbox=(35.659, 139.699, 35.662, 139.703))
    by = {f.id: f for f in m.features}
    assert by["park_96"].kind == "park" and len(by["bldg_95"].parts) == 1
