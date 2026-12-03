"""导入：OpenStreetMap（Overpass JSON）→ 地图文件。命令行用法：

    uv run python -m smartkeeper.mapdata --bbox 35.655,139.695,35.665,139.705 --id demo --name Demo
    uv run python -m smartkeeper.mapdata --overpass-file export.json --id demo --name Demo
    uv run python -m smartkeeper.mapdata --enrich maps/demo.geojson   # 给已有的地图补上类型和设施

管理台的“输入地名生成地图”（maker.py）用的也是这里的转换。数据按 0.01° 的小块下载并缓存（tiles.py，
命令行和服务器共用同一个缓存目录）。对局运行时只读地图文件，不联网。

建筑取 OSM 的普通闭合线和多边形关系（multipolygon：带天井、中庭的楼，几块分开的楼）；楼的部件
（building:part，OSM 的“简单三维建筑”约定，全世界通用）按所在的楼归进去：有部件的楼，实体就是这些部件
（各自的高度、底高），整栋的轮廓只管名字和在不在楼里。部件没写高度的取整栋的高度。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from shapely import STRtree
from shapely.geometry import LineString, Point, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import polygonize, unary_union
from shapely.prepared import prep
from shapely.validation import make_valid

from smartkeeper.contracts import BuildingPart, FeatureKind, MapData, MapFeature, MapOrigin
from smartkeeper.mapdata.areas import fetch_boundaries
from smartkeeper.mapdata.fileformat import dump_map, parse_map
from smartkeeper.mapdata.heights import (
    DEFAULT_HEIGHTS,
    FLOOR_HEIGHT,
    building_height,
    building_min_height,
    parse_length,
    parse_levels,
)
from smartkeeper.mapdata.osmhttp import HttpOsm, OsmSource
from smartkeeper.mapdata.overpass import OVERPASS_URLS, PLACES
from smartkeeper.mapdata.projection import to_lonlat, to_meters
from smartkeeper.mapdata.roofs import MAX_ROOF_SHARE, roof_rise, roof_shape, roof_triangles
from smartkeeper.mapdata.tiles import TileCache, merge, tiles_for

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


type XY = tuple[float, float]


def _polygons(geom: BaseGeometry, depth: int = 0) -> list[Polygon]:
    """合法的多边形块（面积不到 1 平方米的不要）。坐标已经取整到厘米（就是写进地图文件的样子）：
    合法的形状取整后可能自相交（几乎贴在一起的两条边），取整后再修一次，读文件时才不会被拒。"""
    if not geom.is_valid:
        geom = make_valid(geom)
    out: list[Polygon] = []
    for g in getattr(geom, "geoms", [geom]):
        if isinstance(g, Polygon) and g.area >= 1.0:
            rings = _ring_tuple(g)
            snapped = Polygon(rings[0], rings[1:])
            if snapped.is_valid:
                if snapped.area >= 1.0:
                    out.append(snapped)
            elif depth < 2:
                out += _polygons(make_valid(snapped), depth + 1)
        elif hasattr(g, "geoms"):
            out += _polygons(g, depth)
    return out


def _assemble(outer: list[list[XY]], inner: list[list[XY]]) -> list[Polygon]:
    """多边形关系的成员线拼成多边形：外圈（可能分成几段）连成环，内圈是洞。"""

    def rings(lines: list[list[XY]]) -> list[Polygon]:
        segs = [LineString(ln) for ln in lines if len(ln) >= 2]
        if not segs:
            return []
        return list(polygonize(segs))

    holes = unary_union(rings(inner)) if inner else None
    out: list[Polygon] = []
    for p in rings(outer):
        shape: BaseGeometry = p.difference(holes) if holes is not None else p
        out += _polygons(shape)
    return out


def _ring_tuple(poly: Polygon) -> tuple[tuple[XY, ...], ...]:
    return tuple(
        tuple((round(x, 2), round(y, 2)) for x, y in r.coords)
        for r in [poly.exterior, *poly.interiors]
    )


def _explicit_height(tags: Mapping[str, str], floor_h: float) -> float | None:
    """写明的顶高：height，或者层数 × 层高；都没写是 None。"""
    h = parse_length(tags.get("height"))
    if h is not None and h > 0:
        return h
    levels = parse_levels(tags.get("building:levels"))
    if levels is not None and levels > 0:
        return levels * floor_h
    return None


def _explicit_base(tags: Mapping[str, str], floor_h: float) -> float:
    """写明的底高：min_height，或者底下空着的层数 × 层高；都没写是 0。"""
    h = parse_length(tags.get("min_height"))
    if h is not None and h >= 0:
        return h
    levels = parse_levels(tags.get("building:min_level"))
    return levels * floor_h if levels is not None else 0.0


def _floor_height(tags: Mapping[str, str]) -> float:
    """这栋楼一层多高：整栋写了高度又写了层数时按两者算（高层办公楼一层常有四五米），否则 3 米。
    部件只写层数时用它换算成米。"""
    h = parse_length(tags.get("height"))
    levels = parse_levels(tags.get("building:levels"))
    if h is not None and h > 0 and levels is not None and levels >= 1:
        return h / levels
    return FLOOR_HEIGHT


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

    # 楼和部件先收起来，最后把部件归到楼里：(id, 标签, 多边形)
    buildings: list[tuple[str, Mapping[str, str], Polygon]] = []
    parts: list[tuple[str, Mapping[str, str], Polygon]] = []
    # 多边形关系的外圈本身也标了 building 的线：按关系算，线不再单算一栋
    in_relation: set[int] = set()
    for el in elements:
        tags = cast(dict[str, str], el.get("tags") or {})
        if el.get("type") != "relation" or tags.get("type") != "multipolygon":
            continue
        if "building" not in tags and "building:part" not in tags:
            continue
        members = cast(list[dict[str, Any]], el.get("members") or [])
        lines: dict[str, list[list[XY]]] = {"outer": [], "inner": []}
        lonlats: list[tuple[float, float]] = []
        for mb in members:
            if mb.get("type") != "way" or not mb.get("geometry"):
                continue
            pts = [(p["lon"], p["lat"]) for p in cast(list[dict[str, float]], mb["geometry"])]
            lonlats += pts
            role = "inner" if mb.get("role") == "inner" else "outer"
            lines[role].append([m(lon, lat) for lon, lat in pts])
            if role == "outer" and "building" in tags:
                in_relation.add(int(mb.get("ref", 0)))
        if not lonlats or not inside(lonlats):
            continue
        polys = _assemble(lines["outer"], lines["inner"])
        for k, poly in enumerate(polys):
            if "building" in tags:
                fid = f"bldg_r{el['id']}" if len(polys) == 1 else f"bldg_r{el['id']}_{k}"
                buildings.append((fid, tags, poly))
            else:
                pid = f"bldgpart_r{el['id']}" if len(polys) == 1 else f"bldgpart_r{el['id']}_{k}"
                parts.append((pid, tags, poly))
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
        if "building:part" in tags and "building" not in tags:
            pts = [
                (p["lon"], p["lat"]) for p in cast(list[dict[str, float]], el.get("geometry") or [])
            ]
            if len(pts) >= 4 and pts[0] == pts[-1] and inside(pts):
                parts += [
                    (f"bldgpart_{el['id']}", tags, p)
                    for p in _polygons(Polygon([m(lon, lat) for lon, lat in pts]))
                ]
            # 同时是别的东西（例如楼顶上的公园）：照样按那个算
            if _kind(tags) is None:
                continue
        if "building" in tags and int(el.get("id", 0)) in in_relation:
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
        # 画错的（自相交成好几块）取最大的一块
        pieces = _polygons(Polygon(pts))
        if not pieces:
            continue
        poly = max(pieces, key=lambda x: x.area)
        ring = _ring_tuple(poly)[0]
        if kind == "building":
            buildings.append((fid, tags, poly))
        else:
            features.append(MapFeature(id=fid, kind=kind, name=label, polygon=(ring,), type=what))
    features = _buildings(buildings, parts, defaults) + features
    return MapData(
        id=map_id,
        name=name,
        origin=MapOrigin(lon=lon0, lat=lat0),
        bounds=bounds,
        features=tuple(features),
    )


# 部件和楼重叠不到部件面积的这个比例，就不算这栋楼的部件
PART_OVERLAP = 0.5
# 轮廓里没被部件盖住的地方，比轮廓面积的这个比例小（或者窄得不到 1 米）就不管
REMAINDER_MIN = 0.02


def _buildings(
    buildings: list[tuple[str, Mapping[str, str], Polygon]],
    parts: list[tuple[str, Mapping[str, str], Polygon]],
    defaults: Mapping[str, float],
) -> list[MapFeature]:
    """楼加上各自的部件。

    - 部件归到和它重叠最多的那栋楼（重叠要超过部件面积的一半）；不在任何楼里的部件自己算一栋楼。
    - 部件只写层数时，层高按整栋的高度和层数算（见 _floor_height）；没写高度的部件取整栋的高度。
    - 有部件的楼，实体是部件（OSM 的约定：整栋的轮廓只是外框，高度是最高的部件）。实际数据常常不守约定，
      两种情况下轮廓本身也算实体：
      1. 轮廓写明的高度比最高的部件矮：画图的人把裙楼画成了轮廓、只把塔楼画成部件。轮廓整个算一块（裙楼）。
      2. 部件没把轮廓盖满：没盖住的地方按轮廓的高度算（数据没说那里多高，按整栋的算，和没有部件时一样）。"""
    tree = STRtree([b for _, _, b in buildings]) if buildings else None
    owned: dict[int, list[tuple[Mapping[str, str], Polygon]]] = {}
    alone: list[tuple[str, Mapping[str, str], Polygon]] = []
    for pid, tags, poly in parts:
        best: tuple[float, float, int] | None = None
        for i in [int(i) for i in tree.query(poly)] if tree is not None else []:
            shared = buildings[i][2].intersection(poly).area
            key = (shared, -buildings[i][2].area, i)
            if shared > poly.area * PART_OVERLAP and (best is None or key > best):
                best = key
        if best is not None:
            owned.setdefault(best[2], []).append((tags, poly))
        else:
            alone.append((pid, tags, poly))
    out: list[MapFeature] = []
    for i, (fid, tags, poly) in enumerate(buildings):
        floor_h = _floor_height(tags)
        told = _explicit_height(tags, floor_h)
        h = building_height(tags, defaults)
        mh = max(min(building_min_height(tags), h - 0.5), 0.0)
        pieces: list[BuildingPart] = []
        for ptags, ppoly in owned.get(i, []):
            ph = _explicit_height(ptags, floor_h) or h
            pmh = max(min(_explicit_base(ptags, floor_h), ph - 0.5), 0.0)
            pieces.append(_shaped(ptags, ppoly, floor_h, ph, pmh))
        if pieces:
            tallest = max(x.height for x in pieces)
            if told is not None and told < tallest - 0.5:
                pieces.insert(0, BuildingPart(polygon=_ring_tuple(poly), height=h, min_height=mh))
            else:
                h = max(h, tallest) if told is None else h
                covered = unary_union([Polygon(x.polygon[0], x.polygon[1:]) for x in pieces])
                rest = poly.difference(covered).buffer(-0.5).buffer(0.5, join_style="mitre")
                for piece in _polygons(rest.intersection(poly)):
                    if piece.area >= poly.area * REMAINDER_MIN:
                        pieces.append(
                            BuildingPart(polygon=_ring_tuple(piece), height=h, min_height=mh)
                        )
        if not pieces and roof_shape(tags):
            whole = _shaped(tags, poly, floor_h, h, mh)
            pieces = [whole] if whole.roof else []
        out.append(
            MapFeature(
                id=fid,
                kind="building",
                name=tags.get("name", ""),
                polygon=_ring_tuple(poly),
                height=h,
                min_height=mh,
                parts=tuple(pieces),
                type=feature_type(tags),
            )
        )
    for pid, tags, poly in alone:
        h = _explicit_height(tags, FLOOR_HEIGHT) or building_height(tags, defaults)
        mh = max(min(_explicit_base(tags, FLOOR_HEIGHT), h - 0.5), 0.0)
        shaped = _shaped(tags, poly, FLOOR_HEIGHT, h, mh)
        out.append(
            MapFeature(
                id=pid,
                kind="building",
                name=tags.get("name", ""),
                polygon=_ring_tuple(poly),
                height=h,
                min_height=mh,
                parts=(shaped,) if shaped.roof else (),
                type=feature_type(tags),
            )
        )
    return out


def _shaped(
    tags: Mapping[str, str], poly: Polygon, floor_h: float, height: float, base: float
) -> BuildingPart:
    """一块（部件或整栋）：有认识的屋顶形状就生成斜屋顶（见 roofs）。height 是按标签算出来的高度：
    写了 height 的是到屋顶最高处（屋檐在它下面）；只写了层数的是到屋檐（屋顶在它上面）；
    都没写的默认高度当作到最高处。"""
    flat = BuildingPart(polygon=_ring_tuple(poly), height=height, min_height=base)
    shape = roof_shape(tags)
    if not shape:
        return flat
    rise = roof_rise(tags, shape, poly, floor_h)
    told = parse_length(tags.get("height"))
    levels = parse_levels(tags.get("building:levels"))
    if (told is None or told <= 0) and levels is not None and levels > 0:
        eave, top = height, height + rise
    else:
        top, eave = height, height - rise
    eave = max(eave, top - MAX_ROOF_SHARE * (top - base))
    roof = roof_triangles(tags, poly, eave, top)
    if not roof:
        return flat
    return BuildingPart(polygon=_ring_tuple(poly), min_height=base, roof=roof)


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


def fetch_region(
    region: BaseGeometry, cache_dir: Path, source: OsmSource, refresh: bool = False
) -> dict[str, Any]:
    """范围（经纬度）里的 OSM 数据：按小块取，有缓存用缓存（tiles.py）。"""
    cache = TileCache(cache_dir / "tiles", source)
    tiles = tiles_for(region)
    chunks: list[list[dict[str, Any]]] = []
    for k, t in enumerate(tiles):
        elements, hit = cache.get(t, refresh)
        chunks.append(elements)
        print(f"tile {k + 1}/{len(tiles)} {t}: {'cache' if hit else 'download'}", file=sys.stderr)
    return merge(chunks)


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
    ap.add_argument("--save-raw", help="把用到的 Overpass 数据（合并后）另存一份")
    ap.add_argument(
        "--overpass-url", action="append", help="Overpass 服务地址，可重复；默认依次试几个公共镜像"
    )
    ap.add_argument("--cache-dir", default="data/cache", help="OSM 数据的缓存目录（和服务器共用）")
    ap.add_argument("--refresh", action="store_true", help="不用缓存，全部重新下载")
    ap.add_argument("--areas", help="按行政区导入：区名，逗号分隔（例如 港区,渋谷区,新宿区）")
    ap.add_argument(
        "--within", help="行政区所在的上级区域名（和 --areas 一起用，例如 東京都、Île-de-France）"
    )
    ap.add_argument(
        "--admin-level", type=int, default=7, help="这些行政区在 OSM 里的 admin_level（各国不同）"
    )
    args = ap.parse_args(argv)
    source = HttpOsm(args.overpass_url or OVERPASS_URLS)
    cache_dir = Path(args.cache_dir)

    def download(region: BaseGeometry) -> dict[str, Any]:
        data = fetch_region(region, cache_dir, source, args.refresh)
        if args.save_raw:
            Path(args.save_raw).write_text(json.dumps(data), encoding="utf-8")
        return data

    if args.enrich:
        src = Path(args.enrich)
        old = parse_map(src.read_text(encoding="utf-8"))
        if args.overpass_file:
            raw = json.loads(Path(args.overpass_file).read_text(encoding="utf-8"))
        else:
            s0, w0, n0, e0 = _bbox_of(old)
            raw = download(box(w0, s0, e0, n0))
        new = enrich(old, raw)
        dest = Path(args.out or src)
        dest.write_text(dump_map(new), encoding="utf-8")
        typed = sum(1 for f in new.features if f.type)
        added = len(new.features) - len(old.features)
        print(json.dumps({"out": str(dest), "typed": typed, "added": added}, ensure_ascii=False))
        return 0
    if not args.id or not args.name:
        ap.error("--id and --name are required")
    region: BaseGeometry | None = None
    if args.bbox:
        parts = [float(x) for x in args.bbox.split(",")]
        if len(parts) != 4:
            ap.error("--bbox needs 4 numbers")
        region = box(parts[1], parts[0], parts[3], parts[2])
    if args.areas:
        if not args.within:
            ap.error("--areas needs --within")
        region = fetch_boundaries(
            [a.strip() for a in args.areas.split(",")], args.within, source, args.admin_level
        )
    defaults: dict[str, float] = dict(DEFAULT_HEIGHTS)
    if args.defaults:
        defaults.update(json.loads(Path(args.defaults).read_text(encoding="utf-8")))
    bbox: tuple[float, float, float, float] | None = None
    if region is not None:
        w0, s0, e0, n0 = region.bounds
        bbox = (s0, w0, n0, e0)
    if args.overpass_file:
        data = json.loads(Path(args.overpass_file).read_text(encoding="utf-8"))
    elif region is not None:
        data = download(region)
    else:
        ap.error("need --bbox, --areas or --overpass-file")
    result = convert(
        data, map_id=args.id, name=args.name, bbox=bbox, defaults=defaults, clip=region
    )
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
