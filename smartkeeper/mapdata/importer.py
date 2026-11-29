"""离线导入工具：OpenStreetMap（Overpass JSON）→ 地图文件。

    uv run python -m smartkeeper.mapdata --bbox 35.655,139.695,35.665,139.705 --id demo --name Demo
    uv run python -m smartkeeper.mapdata --overpass-file export.json --id demo --name Demo
    uv run python -m smartkeeper.mapdata --enrich maps/demo.geojson   # 给已有的地图补上类型和设施

运行时只读导出的地图文件，不联网；联网只发生在这个工具里（从 Overpass 下载导出数据）。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from shapely.geometry import LineString, Point, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.prepared import prep
from shapely.validation import make_valid

from smartkeeper.contracts import FeatureKind, MapData, MapFeature, MapOrigin
from smartkeeper.mapdata.areas import fetch_boundaries, fetch_tiled
from smartkeeper.mapdata.fileformat import dump_map, parse_map
from smartkeeper.mapdata.heights import DEFAULT_HEIGHTS, building_height, building_min_height
from smartkeeper.mapdata.overpass import OVERPASS_URLS, PLACES, overpass_query
from smartkeeper.mapdata.projection import to_lonlat, to_meters

ROAD_TYPES = {
    "motorway",
    "trunk",
    "primary",
    "secondary",
    "tertiary",
    "unclassified",
    "residential",
    "living_street",
    "pedestrian",
    "motorway_link",
    "trunk_link",
    "primary_link",
    "secondary_link",
    "tertiary_link",
}
PARK_TAGS = {
    ("leisure", "park"),
    ("leisure", "garden"),
    ("landuse", "grass"),
    ("landuse", "recreation_ground"),
}
WATER_TAGS = {("natural", "water"), ("waterway", "riverbank"), ("landuse", "reservoir")}
LANDMARK_KEYS = ("tourism", "historic", "amenity", "railway", "public_transport", "healthcare")
# 地物的类型（这是什么地方）取这些标签，按顺序最多两个；building=yes 这种没信息的不要
TYPE_KEYS = (
    "amenity",
    "healthcare",
    "shop",
    "tourism",
    "leisure",
    "office",
    "historic",
    "religion",
    "railway",
    "public_transport",
    "man_made",
    "building",
)
VAGUE = {"yes", "no"}


def feature_type(tags: Mapping[str, str]) -> str:
    """这是什么地方，例如 "amenity=hospital" 或 "amenity=place_of_worship, religion=shinto"。"""
    # healthcare 和 amenity 说的多半是同一件事（amenity=doctors、healthcare=doctor）：有 amenity 就不要它
    keys = [k for k in TYPE_KEYS if not (k == "healthcare" and tags.get("amenity"))]
    parts = [f"{k}={tags[k]}" for k in keys if tags.get(k) and tags[k] not in VAGUE]
    return ", ".join(parts[:2])


def _place_area(tags: Mapping[str, str]) -> bool:
    """不是楼的一片地方，但是有名字的设施（医院、学校的院子、神社的境内）：当一个地标。"""
    return "name" in tags and tags.get("amenity", "") in PLACES.split("|")


def fetch_overpass(
    s: float, w: float, n: float, e: float, urls: Sequence[str] = OVERPASS_URLS
) -> dict[str, Any]:
    """依次尝试几个 Overpass 镜像。"""
    import httpx

    last: Exception | None = None
    for url in urls:
        try:
            resp = httpx.post(
                url,
                data={"data": overpass_query(s, w, n, e)},
                headers={"User-Agent": "SmartKeeper-map-importer/0.1"},
                timeout=360,
            )
            resp.raise_for_status()
            return cast(dict[str, Any], resp.json())
        except (httpx.HTTPError, ValueError) as err:
            print(f"overpass {url} failed: {err}", file=sys.stderr)
            last = err
    assert last is not None
    raise last


def _kind(tags: Mapping[str, str]) -> FeatureKind | None:
    if "building" in tags:
        return "building"
    if tags.get("highway") in ROAD_TYPES:
        return "road"
    if any(tags.get(k) == v for k, v in PARK_TAGS):
        return "park"
    if any(tags.get(k) == v for k, v in WATER_TAGS):
        return "water"
    return None


def convert(
    data: Mapping[str, Any],
    *,
    map_id: str,
    name: str,
    bbox: tuple[float, float, float, float] | None = None,
    defaults: Mapping[str, float] = DEFAULT_HEIGHTS,
    clip: BaseGeometry | None = None,
) -> MapData:
    """把 Overpass 的 `out geom` 结果转成地图。bbox = (south, west, north, east)。"""
    elements = cast(list[dict[str, Any]], data.get("elements", []))
    if bbox is None:
        lats = [p["lat"] for el in elements for p in el.get("geometry", [])] + [
            el["lat"] for el in elements if el.get("type") == "node"
        ]
        lons = [p["lon"] for el in elements for p in el.get("geometry", [])] + [
            el["lon"] for el in elements if el.get("type") == "node"
        ]
        if not lats:
            raise ValueError("no elements")
        bbox = (min(lats), min(lons), max(lats), max(lons))
    s, w, n, e = bbox
    lat0, lon0 = (s + n) / 2, (w + e) / 2

    def m(lon: float, lat: float) -> tuple[float, float]:
        x, y = to_meters(lon0, lat0, lon, lat)
        return round(x, 2), round(y, 2)

    corners = [m(w, s), m(e, s), m(w, n), m(e, n)]
    bounds = (
        min(c[0] for c in corners),
        min(c[1] for c in corners),
        max(c[0] for c in corners),
        max(c[1] for c in corners),
    )
    features: list[MapFeature] = []
    region = prep(clip) if clip is not None else None

    def inside(lonlats: list[tuple[float, float]]) -> bool:
        if region is None:
            return True
        g = Point(lonlats[0]) if len(lonlats) == 1 else LineString(lonlats)
        return bool(region.intersects(g))

    for el in elements:
        tags = cast(dict[str, str], el.get("tags") or {})
        if el.get("type") == "node":
            if (
                "name" in tags
                and any(k in tags for k in LANDMARK_KEYS)
                and inside([(el["lon"], el["lat"])])
            ):
                features.append(
                    MapFeature(
                        id=f"lm_{el['id']}",
                        kind="landmark",
                        name=tags["name"],
                        point=m(el["lon"], el["lat"]),
                        type=feature_type(tags),
                    )
                )
            continue
        if el.get("type") != "way":
            continue
        kind = _kind(tags)
        geom = cast(list[dict[str, float]], el.get("geometry") or [])
        if kind is None and _place_area(tags) and len(geom) >= 3:
            lonlats = [(p["lon"], p["lat"]) for p in geom]
            if inside(lonlats):
                spot = (
                    Polygon(lonlats).representative_point() if len(geom) >= 4 else Point(lonlats[0])
                )
                features.append(
                    MapFeature(
                        id=f"lm_w{el['id']}",
                        kind="landmark",
                        name=tags["name"],
                        point=m(spot.x, spot.y),
                        type=feature_type(tags),
                    )
                )
            continue
        if kind is None or len(geom) < 2:
            continue
        if not inside([(p["lon"], p["lat"]) for p in geom]):
            continue
        pts = tuple(m(p["lon"], p["lat"]) for p in geom)
        fid = {"building": "bldg", "road": "road", "park": "park", "water": "water"}[
            kind
        ] + f"_{el['id']}"
        label = tags.get("name", "")
        what = feature_type(tags)
        if kind == "road":
            if LineString(pts).length > 0:
                features.append(MapFeature(id=fid, kind="road", name=label, line=pts, type=what))
            continue
        if len(pts) < 4 or pts[0] != pts[-1]:
            continue
        poly = Polygon(pts)
        if not poly.is_valid:
            fixed = make_valid(poly)
            if not isinstance(fixed, Polygon):
                continue
            poly = fixed
        if poly.area < 1.0:
            continue
        ring = tuple((round(x, 2), round(y, 2)) for x, y in poly.exterior.coords)
        if kind == "building":
            h = building_height(tags, defaults)
            mh = min(building_min_height(tags), h - 0.5)
            features.append(
                MapFeature(
                    id=fid,
                    kind="building",
                    name=label,
                    polygon=(ring,),
                    height=h,
                    min_height=max(mh, 0.0),
                    type=what,
                )
            )
        else:
            features.append(MapFeature(id=fid, kind=kind, name=label, polygon=(ring,), type=what))
    return MapData(
        id=map_id,
        name=name,
        origin=MapOrigin(lon=lon0, lat=lat0),
        bounds=bounds,
        features=tuple(features),
    )


def enrich(m: MapData, data: Mapping[str, Any]) -> MapData:
    """给已有的地图补上类型和设施地标，已有地物的形状、id、高度一概不动（进行中的局还在用它们）。

    data 是同一片范围的 Overpass 结果：按 id 找到的地物补上 type；地图上还没有的设施地标
    （有名字的医院、警察局、寺社等）加进来，只加落在地图范围里的。"""
    fresh = convert(data, map_id=m.id, name=m.name, bbox=_bbox_of(m))
    # convert 按 data 的范围重新算原点：换回这张地图的原点再比较位置
    lon0, lat0 = m.origin.lon, m.origin.lat
    flon0, flat0 = fresh.origin.lon, fresh.origin.lat
    types = {f.id: f.type for f in fresh.features if f.type}
    have = {f.id for f in m.features}
    minx, miny, maxx, maxy = m.bounds
    out = [f.model_copy(update={"type": types.get(f.id, f.type)}) for f in m.features]
    for f in fresh.features:
        if f.kind != "landmark" or f.id in have or f.point is None:
            continue
        lon, lat = to_lonlat(flon0, flat0, f.point[0], f.point[1])
        x, y = to_meters(lon0, lat0, lon, lat)
        if minx <= x <= maxx and miny <= y <= maxy:
            out.append(f.model_copy(update={"point": (round(x, 2), round(y, 2))}))
    return m.model_copy(update={"features": tuple(out)})


def _bbox_of(m: MapData) -> tuple[float, float, float, float]:
    """地图范围的经纬度 (south, west, north, east)。"""
    minx, miny, maxx, maxy = m.bounds
    w, s = to_lonlat(m.origin.lon, m.origin.lat, minx, miny)
    e, n = to_lonlat(m.origin.lon, m.origin.lat, maxx, maxy)
    return (s, w, n, e)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--bbox", help="south,west,north,east（经纬度）")
    ap.add_argument("--overpass-file", help="已下载的 Overpass JSON（out geom）")
    ap.add_argument("--id")
    ap.add_argument("--name")
    ap.add_argument(
        "--enrich",
        help="给这个已有的地图文件补上类型和设施地标（形状和 id 不动），写回原处或 --out",
    )
    ap.add_argument("--out", help="输出路径，默认 maps/<id>.geojson")
    ap.add_argument("--defaults", help="建筑默认高度的 JSON 配置 {building 类型: 米}")
    ap.add_argument("--save-raw", help="把下载到的 Overpass JSON 另存一份")
    ap.add_argument(
        "--overpass-url", action="append", help="Overpass 服务地址，可重复；默认依次试几个公共镜像"
    )
    ap.add_argument("--areas", help="按行政区导入：区名，逗号分隔（例如 港区,渋谷区,新宿区）")
    ap.add_argument("--within", default="東京都", help="行政区所在的上级区域名")
    ap.add_argument("--admin-level", type=int, default=7)
    ap.add_argument("--tile", type=float, default=0.02, help="分块下载的块大小（度）")
    args = ap.parse_args(argv)
    if args.enrich:
        src = Path(args.enrich)
        old = parse_map(src.read_text(encoding="utf-8"))
        if args.overpass_file:
            raw = json.loads(Path(args.overpass_file).read_text(encoding="utf-8"))
        else:
            raw = fetch_overpass(*_bbox_of(old), urls=args.overpass_url or OVERPASS_URLS)
            if args.save_raw:
                Path(args.save_raw).write_text(json.dumps(raw), encoding="utf-8")
        new = enrich(old, raw)
        dest = Path(args.out or src)
        dest.write_text(dump_map(new), encoding="utf-8")
        typed = sum(1 for f in new.features if f.type)
        added = len(new.features) - len(old.features)
        print(json.dumps({"out": str(dest), "typed": typed, "added": added}, ensure_ascii=False))
        return 0
    if not args.id or not args.name:
        ap.error("--id and --name are required")
    bbox: tuple[float, float, float, float] | None = None
    if args.bbox:
        parts = [float(x) for x in args.bbox.split(",")]
        if len(parts) != 4:
            ap.error("--bbox needs 4 numbers")
        bbox = (parts[0], parts[1], parts[2], parts[3])
    defaults: dict[str, float] = dict(DEFAULT_HEIGHTS)
    if args.defaults:
        defaults.update(json.loads(Path(args.defaults).read_text(encoding="utf-8")))
    clip = None
    urls = args.overpass_url or OVERPASS_URLS
    if args.areas:
        clip = fetch_boundaries(
            [a.strip() for a in args.areas.split(",")], args.within, urls, args.admin_level
        )
        w0, s0, e0, n0 = clip.bounds
        bbox = (s0, w0, n0, e0)
    if args.overpass_file:
        data = json.loads(Path(args.overpass_file).read_text(encoding="utf-8"))
    elif args.areas and bbox is not None:
        data = fetch_tiled(bbox, args.tile, urls)
        if args.save_raw:
            Path(args.save_raw).write_text(json.dumps(data), encoding="utf-8")
    elif bbox is not None:
        data = fetch_overpass(*bbox, urls=args.overpass_url or OVERPASS_URLS)
        if args.save_raw:
            Path(args.save_raw).write_text(json.dumps(data), encoding="utf-8")
    else:
        ap.error("need --bbox or --overpass-file")
    result = convert(data, map_id=args.id, name=args.name, bbox=bbox, defaults=defaults, clip=clip)
    out = Path(args.out or f"maps/{args.id}.geojson")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(dump_map(result), encoding="utf-8")
    counts: dict[str, int] = {}
    for f in result.features:
        counts[f.kind] = counts.get(f.kind, 0) + 1
    print(json.dumps({"out": str(out), "features": counts}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
