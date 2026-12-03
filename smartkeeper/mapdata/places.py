"""查地名（Nominatim，全世界通用），和由几块拼成的地图范围。

- 查到的每个地点（OSM 的对象：行政区、车站、楼……）连同它的边界存进缓存目录，生成地图时按 id 取，不再联网。
  同一句话查过就直接用上次的结果（Nominatim 的使用规定要求缓存）。
- 直接输入“纬度,经度”也行：不联网，是一个点。
- 一块范围是一个地点的边界，或者它周围一个圆；几块合起来（并集）就是地图的范围。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from shapely.geometry import MultiPolygon, Polygon, shape
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from smartkeeper.contracts import NotFound, PlaceCandidate, RegionPiece, ValidationFailed
from smartkeeper.mapdata.osmhttp import OsmSource
from smartkeeper.mapdata.projection import geom_to_lonlat, geom_to_meters

MIN_RADIUS = 50.0
MAX_RADIUS = 10_000.0
_COORDS = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*[,，\s]\s*(-?\d+(?:\.\d+)?)\s*$")
_ID = re.compile(r"^[NWR]\d{1,15}$")
_TYPES = {"node": "N", "way": "W", "relation": "R"}


def area_km2(geom: BaseGeometry) -> float:
    """经纬度的几何形状有多少平方公里。"""
    if geom.is_empty:
        return 0.0
    c = geom.centroid
    return geom_to_meters(c.x, c.y, geom).area / 1e6


def _areal(geom: BaseGeometry) -> BaseGeometry | None:
    """只留面（行政区、楼的轮廓）；点和线没有边界。"""
    if isinstance(geom, Polygon | MultiPolygon) and not geom.is_empty:
        return geom if geom.is_valid else geom.buffer(0)
    return None


def _coords(query: str) -> PlaceCandidate | None:
    m = _COORDS.match(query)
    if m is None:
        return None
    lat, lon = float(m.group(1)), float(m.group(2))
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return PlaceCandidate(
        id=f"@{lat:.6f},{lon:.6f}", name=f"{lat:.6f}, {lon:.6f}", lon=lon, lat=lat
    )


class PlaceBook:
    """查地名，和查到的地点（含边界）的缓存。"""

    def __init__(self, directory: Path, source: OsmSource) -> None:
        self._dir = directory
        self._source = source

    def _place_path(self, pid: str) -> Path:
        return self._dir / "places" / f"{pid}.json"

    def _keep(self, raw: Mapping[str, Any]) -> PlaceCandidate | None:
        """Nominatim 的一条结果存起来，换成候选地点。"""
        kind = _TYPES.get(str(raw.get("osm_type")))
        if kind is None or raw.get("osm_id") is None:
            return None
        pid = f"{kind}{int(raw['osm_id'])}"
        geojson = raw.get("geojson")
        geom = _areal(shape(cast(dict[str, Any], geojson))) if isinstance(geojson, dict) else None
        cand = PlaceCandidate(
            id=pid,
            name=str(raw.get("display_name") or raw.get("name") or pid),
            type=f"{raw.get('category', '')}={raw.get('type', '')}".strip("="),
            lon=float(raw["lon"]),
            lat=float(raw["lat"]),
            area_km2=round(area_km2(geom), 3) if geom is not None else 0.0,
        )
        record = {
            "candidate": cand.model_dump(),
            "geometry": geom.__geo_interface__ if geom is not None else None,
        }
        path = self._place_path(pid)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        return cand

    def search(self, query: str, lang: str) -> list[PlaceCandidate]:
        query = query.strip()
        if not query:
            return []
        point = _coords(query)
        if point is not None:
            return [point]
        key = hashlib.sha1(f"{lang}\n{query}".encode()).hexdigest()[:16]
        cache = self._dir / "searches" / f"{key}.json"
        if cache.is_file():
            ids = cast(list[str], json.loads(cache.read_text(encoding="utf-8")))
            found = [self._load(pid) for pid in ids]
            if all(f is not None for f in found):
                return [f[0] for f in found if f is not None]
        raws: list[dict[str, Any]] = []
        errors: list[Exception] = []
        try:
            got = self._source.nominatim(
                "search",
                {
                    "q": query,
                    "limit": "8",
                    "polygon_geojson": "1",
                    "polygon_threshold": "0.00005",  # 边界简化到约 5 米，行政区的边界不会太大
                    "accept-language": lang,
                },
            )
            raws += cast(list[dict[str, Any]], got if isinstance(got, list) else [])
        except Exception as err:
            errors.append(err)
        # Photon 查到、Nominatim 没查到的：按 OSM 的 id 向 Nominatim 补边界和（本地语言的）全名
        try:
            extra = self._photon(query, {_pid(r) for r in raws})
        except Exception as err:
            errors.append(err)
            extra = []
        if extra:
            looked = self._source.nominatim(
                "lookup",
                {"osm_ids": ",".join(extra), "polygon_geojson": "1", "accept-language": lang},
            )
            raws += cast(list[dict[str, Any]], looked if isinstance(looked, list) else [])
        if len(errors) == 2:
            raise errors[0]
        out: list[tuple[int, PlaceCandidate]] = []
        for r in raws:
            c = self._keep(r)
            if c is not None and all(o.id != c.id for _, o in out):
                out.append((_rank(query, str(r.get("name") or "")), c))
        ranked = [c for _, c in sorted(out, key=lambda x: x[0])]
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps([c.id for c in ranked]), encoding="utf-8")
        return ranked

    def _photon(self, query: str, have: set[str]) -> list[str]:
        """Photon 查到的地点里 Nominatim 没给的那些（OSM 的 id）。"""
        got = self._source.photon({"q": query, "limit": "8"})
        body = cast(dict[str, Any], got) if isinstance(got, dict) else {}
        feats = cast(list[dict[str, Any]], body.get("features") or [])
        out: list[str] = []
        for f in feats:
            props = cast(dict[str, Any], f.get("properties") or {})
            kind, oid = str(props.get("osm_type", "")), props.get("osm_id")
            if kind in ("N", "W", "R") and oid is not None:
                pid = f"{kind}{int(oid)}"
                if pid not in have and pid not in out:
                    out.append(pid)
        return out

    def _load(self, pid: str) -> tuple[PlaceCandidate, BaseGeometry | None] | None:
        path = self._place_path(pid)
        if not path.is_file():
            return None
        rec = json.loads(path.read_text(encoding="utf-8"))
        geo = rec.get("geometry")
        return PlaceCandidate.model_validate(rec["candidate"]), (
            shape(cast(dict[str, Any], geo)) if isinstance(geo, dict) else None
        )

    def place(self, pid: str) -> tuple[PlaceCandidate, BaseGeometry | None]:
        """一个地点和它的边界（只是一个点的没有）。缓存里没有的向 Nominatim 补查。"""
        if pid.startswith("@"):
            c = _coords(pid[1:])
            if c is None:
                raise NotFound("mapgen.unknown_place", place=pid)
            return c, None
        if not _ID.match(pid):
            raise NotFound("mapgen.unknown_place", place=pid)
        hit = self._load(pid)
        if hit is not None:
            return hit
        raw = self._source.nominatim("lookup", {"osm_ids": pid, "polygon_geojson": "1"})
        for r in cast(list[dict[str, Any]], raw if isinstance(raw, list) else []):
            self._keep(r)
        hit = self._load(pid)
        if hit is None:
            raise NotFound("mapgen.unknown_place", place=pid)
        return hit

    def region(self, pieces: Sequence[RegionPiece]) -> BaseGeometry:
        """几块合起来的范围（经纬度）。"""
        if not pieces:
            raise ValidationFailed("mapgen.no_region")
        parts: list[BaseGeometry] = []
        for p in pieces:
            cand, geom = self.place(p.place)
            if p.radius_m is not None:
                if not MIN_RADIUS <= p.radius_m <= MAX_RADIUS:
                    raise ValidationFailed(
                        "mapgen.bad_radius", min=MIN_RADIUS, max=MAX_RADIUS, radius=p.radius_m
                    )
                parts.append(circle(cand.lon, cand.lat, p.radius_m))
            elif geom is not None:
                parts.append(geom)
            else:
                raise ValidationFailed("mapgen.needs_radius", place=cand.name)
        return unary_union(parts)


def circle(lon: float, lat: float, radius_m: float) -> Polygon:
    """(lon, lat) 周围 radius_m 米的圆（经纬度）。"""
    n = 64
    ring = [
        (radius_m * math.cos(2 * math.pi * k / n), radius_m * math.sin(2 * math.pi * k / n))
        for k in range(n)
    ]
    return geom_to_lonlat(lon, lat, Polygon(ring))


def _pid(raw: Mapping[str, Any]) -> str:
    return f"{_TYPES.get(str(raw.get('osm_type')), '?')}{raw.get('osm_id')}"


def _rank(query: str, name: str) -> int:
    """名字和查的话对得上的排前面：一样 0，互相包含 1，别的 2。"""
    q, n = query.casefold(), name.casefold()
    if n == q:
        return 0
    if n and (q in n or n in q):
        return 1
    return 2
