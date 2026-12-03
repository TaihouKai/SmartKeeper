"""管理台输入地名生成地图的接口（假的 OSM 服务，不联网）。"""

from __future__ import annotations

from pathlib import Path

from smartkeeper.mapdata import FileMapStore, OsmMapMaker
from tests.fixtures.osm import FakeOsm
from tests.web.conftest import Site


def test_search_plan_generate_and_poll(site: Site, tmp_path: Path) -> None:
    store = FileMapStore(tmp_path / "maps")
    maker = OsmMapMaker(store, tmp_path / "cache", FakeOsm())
    site.services.mapmaker = maker
    a = site.admin
    found = a.get("/api/admin/mapgen/places", params={"q": "everything", "lang": "en"}).json()
    assert [c["id"] for c in found] == ["R1", "R2", "R3"]
    pieces = [{"place": "R1"}, {"place": "R2"}]
    plan = a.post("/api/admin/mapgen/plan", json={"pieces": pieces}).json()
    assert plan["tiles"] == 3 and plan["cached"] == 0
    assert a.get("/api/admin/mapgen/job").json() is None
    job = a.post(
        "/api/admin/mapgen/jobs", json={"map_id": "ab", "name": "A+B", "pieces": pieces}
    ).json()
    assert job["map_id"] == "ab" and job["state"] == "running"
    maker.wait()
    done = a.get("/api/admin/mapgen/job").json()
    assert done["state"] == "done" and done["counts"]["building"] == 9
    assert store.load("ab").name == "A+B"
    # 同名的地图已经有了
    again = a.post("/api/admin/mapgen/jobs", json={"map_id": "ab", "pieces": pieces})
    assert again.status_code == 409 and again.json()["detail"]["code"] == "map.exists"
    # 只是一个点、没给半径
    r = a.post("/api/admin/mapgen/plan", json={"pieces": [{"place": "@35.665,139.7075"}]})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "mapgen.needs_radius"


def test_players_cannot_generate_maps(site: Site) -> None:
    anon = site.client()
    assert anon.get("/api/admin/mapgen/places", params={"q": "x"}).status_code == 403
