"""输入地名生成地图：查地名、拼范围、按小块缓存（重叠的地方不重新下载）、后台任务。用假的 OSM 服务，不联网。"""

from __future__ import annotations

import random
from pathlib import Path

import pytest
from shapely.geometry import box

from smartkeeper.contracts import IllegalState, MapData, Problem, RegionPiece, ValidationFailed
from smartkeeper.mapdata import FileMapStore, OsmMapMaker, convert, dump_map
from smartkeeper.mapdata.tiles import merge, tile_bbox, tiles_for
from tests.fixtures.osm import FakeOsm

A, B, C = RegionPiece(place="R1"), RegionPiece(place="R2"), RegionPiece(place="R3")


def make(tmp_path: Path, max_km2: float = 50.0) -> tuple[OsmMapMaker, FakeOsm, FileMapStore]:
    osm = FakeOsm()
    store = FileMapStore(tmp_path / "maps")
    return OsmMapMaker(store, tmp_path / "cache", osm, max_km2), osm, store


def generate(
    mk: OsmMapMaker, map_id: str, pieces: list[RegionPiece], refresh: bool = False
) -> None:
    mk.start(map_id, map_id, pieces, refresh)
    job = mk.wait()
    assert job is not None and job.state == "done", job


def test_search_finds_areas_and_points_and_caches_the_answer(tmp_path: Path) -> None:
    mk, osm, _ = make(tmp_path)
    found = mk.search("A", "zh")
    assert [c.id for c in found] == ["R1", "N970"]
    ward, station = found
    assert ward.name == "A Ward" and ward.type == "boundary=administrative"
    assert ward.area_km2 == pytest.approx(1.5 * 1.1 * 0.905 * 1.0, rel=0.05)
    assert station.area_km2 == 0
    assert osm.nominatim_calls[0][1]["accept-language"] == "zh"
    # 同一句话再查：不再联网
    assert [c.id for c in mk.search("A", "zh")] == ["R1", "N970"]
    assert len(osm.nominatim_calls) == 1
    # 直接写坐标：不联网
    (pt,) = mk.search("35.665, 139.7075", "zh")
    assert pt.id == "@35.665000,139.707500" and pt.area_km2 == 0
    assert len(osm.nominatim_calls) == 1


def test_search_merges_both_geocoders_and_ranks_matching_names_first(tmp_path: Path) -> None:
    mk, osm, _ = make(tmp_path)
    # Nominatim 查不到，Photon 查到：按 id 向 Nominatim 补全名和边界
    (st,) = mk.search("Station", "ja")
    assert st.id == "N970" and st.name == "Station"
    assert osm.nominatim_calls[-1] == (
        "lookup",
        {"osm_ids": "N970", "polygon_geojson": "1", "accept-language": "ja"},
    )
    # 两边都查到的不重复
    assert [c.id for c in mk.search("A", "en")] == ["R1", "N970"]
    # 名字对得上的排前面
    assert [c.id for c in mk.search("B Ward", "en")] == ["R2", "R1"]


def test_a_place_not_in_the_cache_is_looked_up_by_id(tmp_path: Path) -> None:
    mk, osm, _ = make(tmp_path)
    plan = mk.plan([C])
    assert plan.area_km2 > 0
    assert osm.nominatim_calls == [("lookup", {"osm_ids": "R3", "polygon_geojson": "1"})]


def test_plan_counts_tiles_and_what_is_cached(tmp_path: Path) -> None:
    mk, _, _ = make(tmp_path)
    mk.search("everything", "en")
    plan = mk.plan([A, B])
    # A、B 合起来 0.03° × 0.01°：3 × 1 个小块（边界正好在小块的边上，只碰到边的不算）
    assert plan.tiles == 3 and plan.cached == 0 and plan.oldest is None
    assert plan.area_km2 == pytest.approx(3 * 1.0, rel=0.1)
    generate(mk, "ab", [A, B])
    again = mk.plan([A, B])
    assert again.cached == 3 and again.oldest is not None


def test_overlapping_maps_download_the_shared_part_once(tmp_path: Path) -> None:
    mk, osm, store = make(tmp_path)
    mk.search("everything", "en")
    generate(mk, "ab", [A, B])
    first = list(osm.overpass_calls)
    assert len(first) == 3
    m = store.load("ab")
    names = {f.name for f in m.features if f.kind == "building"}
    # A、B 里的 8 栋，加骑在分界线上的那一栋（只出现一次）；C 里的不要
    assert names == {f"B{k}" for k in range(101, 109)} | {"B900"}
    assert sum(1 for f in m.features if f.name == "B900") == 1
    assert sum(1 for f in m.features if f.kind == "road") == 1
    # 再做 B + C：B 的那一块直接用缓存
    osm.overpass_calls.clear()
    mk.start("bc", "bc", [B, C])
    job = mk.wait()
    assert job is not None and job.state == "done"
    assert (
        job.tiles == 4 and job.cached == 2
    )  # B 那两块（0.01° 宽的区跨两块经度）里，在 A+B 时下载过的
    fetched = {tiles_for(box(w, s, e, n))[0] for s, w, n, e in osm.overpass_calls}
    assert all(tile_bbox(t)[0] >= 35.67 - 1e-9 for t in fetched)  # 只下载了 C 的
    bc = store.load("bc")
    assert {f.name for f in bc.features if f.kind == "building"} >= {"B105", "B109", "B900"}
    assert job.counts["building"] == sum(1 for f in bc.features if f.kind == "building")


def test_refresh_downloads_again(tmp_path: Path) -> None:
    mk, osm, _ = make(tmp_path)
    mk.search("everything", "en")
    generate(mk, "ab", [A, B])
    osm.overpass_calls.clear()
    generate(mk, "ab2", [A, B], refresh=True)
    assert len(osm.overpass_calls) == 3


def test_a_circle_around_a_point(tmp_path: Path) -> None:
    mk, _, store = make(tmp_path)
    mk.search("A", "en")
    with pytest.raises(ValidationFailed) as err:
        mk.plan([RegionPiece(place="N970")])
    assert err.value.code == "mapgen.needs_radius"
    with pytest.raises(ValidationFailed):
        mk.plan([RegionPiece(place="N970", radius_m=5)])
    generate(mk, "st", [RegionPiece(place="N970", radius_m=200)])
    m = store.load("st")
    # 半径 200 米：车站在，A 区四个角上的楼都不在
    assert any(f.name == "Station" for f in m.features)
    assert not any(f.kind == "building" and f.name.startswith("B1") for f in m.features)
    assert mk.plan([RegionPiece(place="N970", radius_m=200)]).area_km2 == pytest.approx(
        3.14159 * 0.04, rel=0.01
    )


def test_refusals(tmp_path: Path) -> None:
    mk, _, store = make(tmp_path, max_km2=2.0)
    mk.search("everything", "en")
    with pytest.raises(ValidationFailed) as big:
        mk.start("ab", "ab", [A, B])
    assert big.value.code == "mapgen.too_big"
    with pytest.raises(ValidationFailed) as bad:
        mk.start("no good", "x", [A])
    assert bad.value.code == "map.bad_id"
    with pytest.raises(ValidationFailed) as empty:
        mk.start("x", "x", [])
    assert empty.value.code == "mapgen.no_region"
    generate(mk, "a", [A])
    assert store.list_ids() == ["a"]
    with pytest.raises(IllegalState) as dup:
        mk.start("a", "a", [A])
    assert dup.value.code == "map.exists"


def test_a_failed_download_is_reported_on_the_job(tmp_path: Path) -> None:
    mk, osm, store = make(tmp_path)
    mk.search("A", "en")
    osm.fail = True
    mk.start("a", "a", [A])
    job = mk.wait()
    assert job is not None and job.state == "failed"
    assert job.error is not None and job.error.code == "mapgen.failed"
    assert "overpass is down" in str(job.error.params["error"])
    assert store.list_ids() == []


class RejectingStore(FileMapStore):
    def save(self, map_id: str, text: str) -> MapData:
        bad = Problem(code="map.invalid_polygon", path="features[3]", params={"id": "bldg_9"})
        raise ValidationFailed("map.invalid", [bad])


def test_a_map_that_fails_validation_says_which_shape(tmp_path: Path) -> None:
    mk = OsmMapMaker(RejectingStore(tmp_path / "maps"), tmp_path / "cache", FakeOsm())
    mk.search("A", "en")
    mk.start("a", "a", [A])
    job = mk.wait()
    assert job is not None and job.state == "failed" and job.error is not None
    assert job.error.code == "mapgen.failed"
    assert "map.invalid_polygon" in str(job.error.params["error"])
    assert "bldg_9" in str(job.error.params["error"])


def test_the_map_does_not_depend_on_how_the_data_was_split() -> None:
    osm = FakeOsm()
    chunks = [
        osm.overpass(f"({s},{w},{n},{e})")["elements"]
        for s, w, n, e in [(35.66, 139.70, 35.67, 139.71), (35.66, 139.71, 35.67, 139.72)]
    ]
    shuffled = [list(c) for c in reversed(chunks)]
    for c in shuffled:
        random.Random(3).shuffle(c)
    bbox = (35.66, 139.70, 35.67, 139.72)
    one = convert(merge(chunks), map_id="x", name="x", bbox=bbox)
    two = convert(merge(shuffled), map_id="x", name="x", bbox=bbox)
    assert dump_map(one) == dump_map(two)
