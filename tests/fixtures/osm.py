"""假的 OSM 服务（不联网）：Overpass 按查询里的范围返回一份手写的小世界里落在范围里的元素，Nominatim 返回写好的结果。

小世界（东京附近，经纬度）：
- 区 A：139.700..139.715 × 35.660..35.670；区 B 在它东边：139.715..139.730；区 C 在 B 的北边：35.670..35.680。
- 每个区里几栋楼；一栋楼骑在 A、B 的分界线上（经度 139.715，正好也是小块的边界），一条路从 A 穿到 B。
- 一个车站（点，没有边界）在区 A 中间。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

A = (139.700, 35.660, 139.715, 35.670)
B = (139.715, 35.660, 139.730, 35.670)
C = (139.715, 35.670, 139.730, 35.680)
STATION = (139.7075, 35.665)


def _ring(w: float, s: float, e: float, n: float) -> list[dict[str, float]]:
    return [
        {"lon": w, "lat": s},
        {"lon": e, "lat": s},
        {"lon": e, "lat": n},
        {"lon": w, "lat": n},
        {"lon": w, "lat": s},
    ]


def _bldg(i: int, lon: float, lat: float, d: float = 0.0002) -> dict[str, Any]:
    return {
        "type": "way",
        "id": i,
        "tags": {"building": "yes", "height": "12", "name": f"B{i}"},
        "geometry": _ring(lon - d, lat - d, lon + d, lat + d),
    }


def world() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    k = 100
    for w, s, e, n in (A, B, C):
        for fx in (0.25, 0.75):
            for fy in (0.25, 0.75):
                k += 1
                out.append(_bldg(k, w + (e - w) * fx, s + (n - s) * fy))
    out.append(_bldg(900, 139.715, 35.6655, 0.0003))  # 骑在 A、B 分界线上
    out.append(
        {
            "type": "way",
            "id": 950,
            "tags": {"highway": "residential", "name": "Long road"},
            "geometry": [{"lon": 139.705, "lat": 35.6645}, {"lon": 139.725, "lat": 35.6645}],
        }
    )
    out.append(
        {
            "type": "node",
            "id": 970,
            "lon": STATION[0],
            "lat": STATION[1],
            "tags": {"name": "Station", "railway": "station"},
        }
    )
    return out


def _box(b: tuple[float, float, float, float]) -> dict[str, Any]:
    w, s, e, n = b
    return {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}


PLACES: dict[str, dict[str, Any]] = {
    "R1": {
        "osm_type": "relation",
        "osm_id": 1,
        "lon": "139.7075",
        "lat": "35.665",
        "display_name": "A Ward",
        "name": "A Ward",
        "category": "boundary",
        "type": "administrative",
        "geojson": _box(A),
    },
    "R2": {
        "osm_type": "relation",
        "osm_id": 2,
        "lon": "139.7225",
        "lat": "35.665",
        "display_name": "B Ward",
        "name": "B Ward",
        "category": "boundary",
        "type": "administrative",
        "geojson": _box(B),
    },
    "R3": {
        "osm_type": "relation",
        "osm_id": 3,
        "lon": "139.7225",
        "lat": "35.675",
        "display_name": "C Ward",
        "name": "C Ward",
        "category": "boundary",
        "type": "administrative",
        "geojson": _box(C),
    },
    "N970": {
        "osm_type": "node",
        "osm_id": 970,
        "lon": str(STATION[0]),
        "lat": str(STATION[1]),
        "display_name": "Station",
        "name": "Station",
        "category": "railway",
        "type": "station",
        "geojson": {"type": "Point", "coordinates": list(STATION)},
    },
}
SEARCH = {
    "a": ["R1", "N970"],
    "b": ["R2"],
    "c": ["R3"],
    "everything": ["R1", "R2", "R3"],
    "b ward": ["R1", "R2"],  # Nominatim 把不相干的排在前面
}
# Photon 查得到的（Nominatim 查不到的车站）
PHOTON = {"station": [("N", 970)], "a": [("R", 1), ("N", 970)]}
_BBOX = re.compile(r"\((-?[\d.]+),(-?[\d.]+),(-?[\d.]+),(-?[\d.]+)\)")


def _bounds(el: Mapping[str, Any]) -> tuple[float, float, float, float]:
    pts = el.get("geometry") or [{"lon": el["lon"], "lat": el["lat"]}]
    lons = [p["lon"] for p in pts]
    lats = [p["lat"] for p in pts]
    return min(lons), min(lats), max(lons), max(lats)


class FakeOsm:
    def __init__(self) -> None:
        self.elements = world()
        self.overpass_calls: list[tuple[float, float, float, float]] = []
        self.nominatim_calls: list[tuple[str, dict[str, str]]] = []
        self.photon_calls: list[str] = []
        self.fail = False

    def overpass(self, query: str) -> dict[str, Any]:
        if self.fail:
            raise ConnectionError("overpass is down")
        m = _BBOX.search(query)
        assert m is not None
        s, w, n, e = (float(g) for g in m.groups())
        self.overpass_calls.append((s, w, n, e))
        hit = []
        for el in self.elements:
            x0, y0, x1, y1 = _bounds(el)
            if x0 <= e and x1 >= w and y0 <= n and y1 >= s:
                hit.append(el)
        return {"elements": hit}

    def nominatim(self, endpoint: str, params: Mapping[str, str]) -> Any:
        self.nominatim_calls.append((endpoint, dict(params)))
        if endpoint == "search":
            return [PLACES[k] for k in SEARCH.get(params["q"].lower(), [])]
        assert endpoint == "lookup"
        return [PLACES[k] for k in params["osm_ids"].split(",") if k in PLACES]

    def photon(self, params: Mapping[str, str]) -> Any:
        self.photon_calls.append(params["q"])
        return {
            "features": [
                {"properties": {"osm_type": t, "osm_id": i, "name": "x"}}
                for t, i in PHOTON.get(params["q"].lower(), [])
            ]
        }
