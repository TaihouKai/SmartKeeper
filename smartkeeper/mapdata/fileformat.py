"""地图文件格式：一个 GeoJSON 地物集合，坐标已经投影成米。

{
  "type": "FeatureCollection",
  "smartkeeper": {"format": "smartkeeper.map", "format_version": 2, "id": ..., "name": ...,
                  "origin": {"lon": ..., "lat": ...}, "bounds": [minx, miny, maxx, maxy],
                  "attribution": "© OpenStreetMap contributors"},
  "features": [
    {"type": "Feature", "id": "bldg_123",
     "properties": {"kind": "building", "name": "...", "height": 30, "min_height": 0,
                    "type": "amenity=hospital"},
     "geometry": {"type": "Polygon", "coordinates": [[[x, y], ...], ...]}}
  ]
}

由几个部件组成的楼（裙楼加塔楼、架空的连廊……）在 properties 里另有
"parts": [{"polygon": [[[x, y], ...], ...], "height": 180, "min_height": 0}, ...]：楼的实体是这些部件，
geometry 是整栋的轮廓；这时 height、min_height 按部件算（写了也以部件为准）。版本 1 的文件没有 parts，照样能读。
斜屋顶的部件另有 "roof": [[[x, y, z], [x, y, z], [x, y, z]], ...]：铺满部件轮廓的三角面（z 是离地高度），
这时部件的 height 是屋顶最高处。

type（可省略）是这个地方是什么，自由文本：导入的真实地图取自 OSM 标签，自己画的地图（例如跑团副本）
由作者写（“德鲁伊圣所”“盗贼公会的后门”）。KP 看地图挑地方时会看到它。
"""

from __future__ import annotations

import json
from typing import Any, cast

from shapely.geometry import LineString, Polygon

from smartkeeper.contracts import (
    BuildingPart,
    MapData,
    MapFeature,
    MapOrigin,
    Problem,
    ValidationFailed,
)
from smartkeeper.mapdata.projection import to_lonlat

FORMAT = "smartkeeper.map"
FORMAT_VERSION = 2
READABLE_VERSIONS = (1, 2)
KINDS = ("building", "road", "park", "water", "landmark")


def _ring(raw: Any) -> tuple[tuple[float, float], ...]:
    return tuple((float(p[0]), float(p[1])) for p in raw)


def parse_map(text: str) -> MapData:
    """解析并校验地图文件。不合法时抛 ValidationFailed。"""
    try:
        body: Any = json.loads(text)
    except json.JSONDecodeError as e:
        raise ValidationFailed("map.not_json", line=e.lineno) from e
    if not isinstance(body, dict):
        raise ValidationFailed("map.not_feature_collection")
    doc = cast(dict[str, Any], body)
    if doc.get("type") != "FeatureCollection":
        raise ValidationFailed("map.not_feature_collection")
    meta = doc.get("smartkeeper")
    if not isinstance(meta, dict):
        raise ValidationFailed("map.missing_meta")
    meta = cast(dict[str, Any], meta)
    if meta.get("format") != FORMAT or meta.get("format_version") not in READABLE_VERSIONS:
        raise ValidationFailed("map.bad_format")
    problems: list[Problem] = []
    features: list[MapFeature] = []
    seen: set[str] = set()
    for i, raw in enumerate(cast(list[Any], doc.get("features") or [])):
        path = f"features[{i}]"
        try:
            f = _feature(cast(dict[str, Any], raw))
        except (KeyError, TypeError, ValueError, IndexError):
            problems.append(Problem(code="map.bad_feature", path=path))
            continue
        if f.id in seen:
            problems.append(Problem(code="map.duplicate_id", path=path, params={"id": f.id}))
        seen.add(f.id)
        problems += _check_feature(f, path)
        features.append(f)
    if problems:
        raise ValidationFailed("map.invalid", problems)
    try:
        origin = MapOrigin(lon=float(meta["origin"]["lon"]), lat=float(meta["origin"]["lat"]))
        b = [float(x) for x in meta["bounds"]]
        bounds = (b[0], b[1], b[2], b[3])
    except (KeyError, TypeError, ValueError, IndexError) as e:
        raise ValidationFailed("map.bad_meta") from e
    return MapData(
        id=str(meta.get("id", "")),
        name=str(meta.get("name", "")),
        origin=origin,
        bounds=bounds,
        features=tuple(features),
        attribution=str(meta.get("attribution", "© OpenStreetMap contributors")),
    )


def _feature(raw: dict[str, Any]) -> MapFeature:
    props = cast(dict[str, Any], raw.get("properties") or {})
    geom = cast(dict[str, Any], raw["geometry"])
    kind = props["kind"]
    gtype = geom["type"]
    coords = geom["coordinates"]
    polygon = line = point = None
    if gtype == "Polygon":
        polygon = tuple(_ring(r) for r in coords)
    elif gtype == "LineString":
        line = _ring(coords)
    elif gtype == "Point":
        point = (float(coords[0]), float(coords[1]))
    else:
        raise ValueError(gtype)
    parts = tuple(
        BuildingPart(
            polygon=tuple(_ring(r) for r in cast(list[Any], q["polygon"])),
            height=float(q.get("height", 0.0)),
            min_height=float(q.get("min_height", 0.0)),
            roof=tuple(
                cast(Any, tuple(tuple(float(c) for c in v[:3]) for v in tri))
                for tri in cast(list[Any], q.get("roof") or [])
            ),
        )
        for q in cast(list[dict[str, Any]], props.get("parts") or [])
    )
    return MapFeature(
        id=str(raw["id"]),
        kind=kind,
        name=str(props.get("name", "")),
        polygon=polygon,
        line=line,
        point=point,
        height=float(props.get("height", 0.0)),
        min_height=float(props.get("min_height", 0.0)),
        parts=parts,
        type=str(props.get("type", "")),
    )


def _check_feature(f: MapFeature, path: str) -> list[Problem]:
    problems: list[Problem] = []
    if f.kind not in KINDS:
        problems.append(Problem(code="map.bad_kind", path=path, params={"kind": f.kind}))
    if f.kind == "building":
        if f.polygon is None:
            problems.append(Problem(code="map.building_needs_polygon", path=path))
        if not f.height > f.min_height >= -1000:
            problems.append(Problem(code="map.bad_height", path=path, params={"id": f.id}))
    if f.parts and f.kind != "building":
        problems.append(Problem(code="map.parts_need_building", path=path, params={"id": f.id}))
    for rings in [f.polygon] if f.polygon is not None else []:
        problems += _check_polygon(rings, f.id, path)
    for k, part in enumerate(f.parts):
        problems += _check_polygon(part.polygon, f.id, f"{path}.parts[{k}]")
        if not part.height > part.min_height >= -1000 or any(
            v[2] < part.min_height or len(tri) != 3 for tri in part.roof for v in tri
        ):
            problems.append(
                Problem(code="map.bad_height", path=f"{path}.parts[{k}]", params={"id": f.id})
            )
    if f.line is not None and (len(f.line) < 2 or LineString(f.line).length == 0):
        problems.append(Problem(code="map.bad_line", path=path, params={"id": f.id}))
    return problems


def _check_polygon(
    rings: tuple[tuple[tuple[float, float], ...], ...], fid: str, path: str
) -> list[Problem]:
    if len(rings[0]) < 4:
        return [Problem(code="map.bad_polygon", path=path, params={"id": fid})]
    if not Polygon(rings[0], rings[1:]).is_valid:
        return [Problem(code="map.invalid_polygon", path=path, params={"id": fid})]
    return []


def dump_map(m: MapData) -> str:
    feats: list[dict[str, Any]] = []
    for f in m.features:
        if f.polygon is not None:
            geom: dict[str, Any] = {
                "type": "Polygon",
                "coordinates": [[list(p) for p in r] for r in f.polygon],
            }
        elif f.line is not None:
            geom = {"type": "LineString", "coordinates": [list(p) for p in f.line]}
        else:
            assert f.point is not None
            geom = {"type": "Point", "coordinates": list(f.point)}
        props: dict[str, Any] = {"kind": f.kind, "name": f.name}
        if f.kind == "building":
            props["height"] = round(f.height, 2)
            props["min_height"] = round(f.min_height, 2)
        if f.parts:
            props["parts"] = [
                {
                    "polygon": [[list(p) for p in r] for r in part.polygon],
                    "height": round(part.height, 2),
                    "min_height": round(part.min_height, 2),
                    **(
                        {"roof": [[[round(c, 2) for c in v] for v in tri] for tri in part.roof]}
                        if part.roof
                        else {}
                    ),
                }
                for part in f.parts
            ]
        if f.type:
            props["type"] = f.type
        feats.append({"type": "Feature", "id": f.id, "properties": props, "geometry": geom})
    body = {
        "type": "FeatureCollection",
        "smartkeeper": {
            "format": FORMAT,
            "format_version": FORMAT_VERSION,
            "id": m.id,
            "name": m.name,
            "origin": {"lon": m.origin.lon, "lat": m.origin.lat},
            "bounds": list(m.bounds),
            "attribution": m.attribution,
        },
        "features": feats,
    }
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"))


def _plane(tri: tuple[tuple[float, float, float], ...]) -> list[float] | None:
    """三角面所在的平面 z = c + gx·x + gy·y（米制坐标）：[c, gx, gy]；退化、或者是平的是 None。"""
    (x1, y1, z1), (x2, y2, z2), (x3, y3, z3) = tri
    det = (x2 - x1) * (y3 - y1) - (x3 - x1) * (y2 - y1)
    if abs(det) < 1e-9:
        return None
    gx = ((z2 - z1) * (y3 - y1) - (z3 - z1) * (y2 - y1)) / det
    gy = ((x2 - x1) * (z3 - z1) - (x3 - x1) * (z2 - z1)) / det
    if abs(gx) + abs(gy) < 1e-12:
        return None
    return [round(z1 - gx * x1 - gy * y1, 4), round(gx, 6), round(gy, 6)]


def display_geojson(m: MapData) -> dict[str, Any]:
    """给地图组件用的经纬度 GeoJSON（MapLibre 只认经纬度）。由几个部件组成的楼画成几块（每个部件一块，
    properties 里的 id 都是这栋楼的 id，height、min_height 是这个部件的，top 是整栋的顶高）；
    其余的楼 top 就是 height。斜屋顶的部件每个三角面画一块（高到这一块的最高处），properties.plane 是
    顶面 z = c + gx·x + gy·y 的 [c, gx, gy]（x、y 是以地图原点为准的米），拖名牌、写“楼顶”按它算。"""
    lon0, lat0 = m.origin.lon, m.origin.lat

    def ll(p: tuple[float, float]) -> list[float]:
        lon, lat = to_lonlat(lon0, lat0, p[0], p[1])
        return [round(lon, 7), round(lat, 7)]

    feats: list[dict[str, Any]] = []
    for f in m.features:
        if f.parts:
            for k, part in enumerate(f.parts):
                pieces: list[tuple[list[list[list[float]]], float, list[float] | None]] = []
                if part.roof:
                    for tri in part.roof:
                        plane = _plane(tri)
                        ring = [ll((v[0], v[1])) for v in (*tri, tri[0])]
                        pieces.append(([ring], max(v[2] for v in tri), plane))
                else:
                    rings = [[ll(p) for p in r] for r in part.polygon]
                    pieces.append((rings, part.height, None))
                for n, (rings, top, plane) in enumerate(pieces):
                    props: dict[str, Any] = {
                        "id": f.id,
                        "kind": f.kind,
                        "name": f.name,
                        "height": top,
                        "min_height": part.min_height,
                        "top": f.height,
                    }
                    if plane is not None:
                        props["plane"] = plane
                    feats.append(
                        {
                            "type": "Feature",
                            "id": f"{f.id}#{k}" + (f".{n}" if part.roof else ""),
                            "properties": props,
                            "geometry": {"type": "Polygon", "coordinates": rings},
                        }
                    )
            continue
        if f.polygon is not None:
            geom: dict[str, Any] = {
                "type": "Polygon",
                "coordinates": [[ll(p) for p in r] for r in f.polygon],
            }
        elif f.line is not None:
            geom = {"type": "LineString", "coordinates": [ll(p) for p in f.line]}
        else:
            assert f.point is not None
            geom = {"type": "Point", "coordinates": ll(f.point)}
        feats.append(
            {
                "type": "Feature",
                "id": f.id,
                "properties": {
                    "id": f.id,
                    "kind": f.kind,
                    "name": f.name,
                    "height": f.height,
                    "min_height": f.min_height,
                    "top": f.height,
                },
                "geometry": geom,
            }
        )
    minx, miny, maxx, maxy = m.bounds
    sw = to_lonlat(lon0, lat0, minx, miny)
    ne = to_lonlat(lon0, lat0, maxx, maxy)
    return {
        "type": "FeatureCollection",
        "features": feats,
        "id": m.id,
        "name": m.name,
        "origin": {"lon": lon0, "lat": lat0},
        "bounds_lonlat": [sw[0], sw[1], ne[0], ne[1]],
        "attribution": m.attribution,
    }
