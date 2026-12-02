"""屋顶形状：OSM 的 roof:shape（“简单三维建筑”约定，全世界通用）→ 铺满轮廓的三角面。

- 高度：OSM 的 height 是到屋顶最高处；roof:height（或 roof:levels × 层高）是屋顶本身多高，屋檐 = height − roof:height。
  只写了层数（building:levels 不含屋顶那几层）时，屋檐 = 层数 × 层高，屋顶在它上面。
  没写屋顶多高：坡顶按 30° 的坡算（单坡按整个宽度，双坡、四坡按一半宽度），穹顶、圆筒顶按一半宽度（半球、半圆），
  锥顶按 45°；屋顶最多占楼高的 80%。
- 形状按“高度函数” z(x, y) 给：
  - skillion（单坡）：沿 roof:direction（屋顶朝下的方向）线性降低；没写方向按轮廓的短边方向。
  - gabled、saltbox、gambrel（双坡）：屋脊沿轮廓的长边方向（roof:orientation=across 时沿短边；
    roof:direction 给的是坡的朝向，屋脊和它垂直），离屋脊越远越低，线性。round（圆筒）同样的屋脊，截面是半圆。
  - hipped、half-hipped、pyramidal、mansard 等其余的坡顶：离轮廓边越远越高，线性（矩形上正好是四坡、方形上是攒尖）。
  - dome、onion：离轮廓边越远越高，截面是圆弧（圆形上正好是半球）。cone：同样但线性。
  - flat 和不认识的形状：平顶。
- 剖三角形：轮廓按网格切成小块（双坡顶先沿屋脊切开，屋脊正好是三角形的边），每块做约束三角剖分，
  顶点按高度函数抬起来。网格的大小按轮廓大小定（短边的 1/12，1 到 6 米）；双坡、单坡顶每一边本来就是平面，不切网格。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping

from shapely import constrained_delaunay_triangles
from shapely.geometry import LineString, Polygon, box
from shapely.geometry import Point as P2
from shapely.ops import split, unary_union

from smartkeeper.contracts import RoofTriangle
from smartkeeper.mapdata.heights import parse_length, parse_levels

DEFAULT_PITCH = 30.0  # 坡顶没写屋顶多高时的坡度（度）
MAX_ROOF_SHARE = 0.8  # 屋顶最多占楼高的这么多

GABLED = {"gabled", "saltbox", "gambrel"}
SKILLION = {"skillion", "lean_to"}
HIPPED = {"hipped", "half-hipped", "pyramidal", "mansard", "side_hipped", "quadruple_saltbox"}
DOME = {"dome", "onion"}
FLATS = {"flat", ""}

type HeightFn = Callable[[float, float], float]


def roof_shape(tags: Mapping[str, str]) -> str:
    """认识的屋顶形状；平顶或不认识的是空的。"""
    shape = tags.get("roof:shape", "").strip().lower()
    if shape in GABLED | SKILLION | HIPPED | DOME | {"round", "cone"}:
        return shape
    return ""


def _axes(poly: Polygon) -> tuple[tuple[float, float], float, float, tuple[float, float]]:
    """轮廓的最小外接矩形：长边方向（单位向量）、长边、短边、中心。"""
    rect = poly.minimum_rotated_rectangle
    pts = list(rect.exterior.coords)[:4] if isinstance(rect, Polygon) else []
    if len(pts) < 4:
        c = poly.centroid
        return (1.0, 0.0), 0.0, 0.0, (c.x, c.y)
    e1 = (pts[1][0] - pts[0][0], pts[1][1] - pts[0][1])
    e2 = (pts[2][0] - pts[1][0], pts[2][1] - pts[1][1])
    l1, l2 = math.hypot(*e1), math.hypot(*e2)
    long_v, long_l, short_l = (e1, l1, l2) if l1 >= l2 else (e2, l2, l1)
    n = math.hypot(*long_v) or 1.0
    c = rect.centroid
    return (long_v[0] / n, long_v[1] / n), long_l, short_l, (c.x, c.y)


def _compass(deg: str | None) -> tuple[float, float] | None:
    """roof:direction（罗盘方位，0 是北、90 是东，也可以写 N、NE……）→ 平面上的单位向量（y 朝北）。"""
    if deg is None:
        return None
    names = {
        "N": 0,
        "NNE": 22.5,
        "NE": 45,
        "ENE": 67.5,
        "E": 90,
        "ESE": 112.5,
        "SE": 135,
        "SSE": 157.5,
        "S": 180,
        "SSW": 202.5,
        "SW": 225,
        "WSW": 247.5,
        "W": 270,
        "WNW": 292.5,
        "NW": 315,
        "NNW": 337.5,
    }
    v = deg.strip().upper()
    try:
        a = float(names[v]) if v in names else float(v)
    except ValueError:
        return None
    r = math.radians(a)
    return (math.sin(r), math.cos(r))


def roof_rise(tags: Mapping[str, str], shape: str, poly: Polygon, floor_h: float) -> float:
    """屋顶本身多高（米）：写了 roof:height 或 roof:levels 按它，否则按形状和宽度估。"""
    h = parse_length(tags.get("roof:height"))
    if h is not None and h >= 0:
        return h
    levels = parse_levels(tags.get("roof:levels"))
    if levels is not None and levels > 0:
        return levels * floor_h
    _, _, short, _ = _axes(poly)
    half = short / 2
    if shape in DOME or shape == "round":
        return half
    if shape == "cone":
        return half
    if shape in SKILLION:
        return short * math.tan(math.radians(DEFAULT_PITCH))
    return half * math.tan(math.radians(DEFAULT_PITCH))


def _height_fn(
    tags: Mapping[str, str], shape: str, poly: Polygon, eave: float, top: float
) -> tuple[HeightFn, LineString | None]:
    """屋顶的高度函数，和要沿着切开的屋脊线（双坡、圆筒顶）。"""
    rise = top - eave
    long_v, long_l, short_l, (cx, cy) = _axes(poly)
    if shape in GABLED or shape == "round":
        ridge_v = long_v
        if tags.get("roof:orientation", "").lower() == "across":
            ridge_v = (-long_v[1], long_v[0])
        down = _compass(tags.get("roof:direction"))
        if down is not None:
            ridge_v = (-down[1], down[0])
        nx, ny = -ridge_v[1], ridge_v[0]
        coords = list(poly.exterior.coords)
        dmax = max(abs((x - cx) * nx + (y - cy) * ny) for x, y in coords) or 1.0
        span = max(long_l, short_l) * 2 + 10
        ridge = LineString(
            [
                (cx - ridge_v[0] * span, cy - ridge_v[1] * span),
                (cx + ridge_v[0] * span, cy + ridge_v[1] * span),
            ]
        )
        if shape == "round":

            def f(x: float, y: float) -> float:
                d = min(1.0, abs((x - cx) * nx + (y - cy) * ny) / dmax)
                return eave + rise * math.sqrt(max(0.0, 1 - d * d))

            return f, ridge

        def g(x: float, y: float) -> float:
            d = min(1.0, abs((x - cx) * nx + (y - cy) * ny) / dmax)
            return top - rise * d

        return g, ridge
    if shape in SKILLION:
        down = _compass(tags.get("roof:direction")) or (-long_v[1], long_v[0])
        coords = list(poly.exterior.coords)
        proj = [(x - cx) * down[0] + (y - cy) * down[1] for x, y in coords]
        lo, hi = min(proj), max(proj)
        width = (hi - lo) or 1.0

        def k(x: float, y: float) -> float:
            t = ((x - cx) * down[0] + (y - cy) * down[1] - lo) / width
            return top - rise * min(1.0, max(0.0, t))

        return k, None
    # 离轮廓边越远越高
    edge = poly.exterior
    dmax = max(1e-6, _max_inner_distance(poly))
    dome = shape in DOME

    def h(x: float, y: float) -> float:
        d = min(1.0, edge.distance(P2(x, y)) / dmax)
        if dome:
            return eave + rise * math.sqrt(max(0.0, 1 - (1 - d) ** 2))
        return eave + rise * d

    return h, None


def _max_inner_distance(poly: Polygon) -> float:
    """轮廓里离边最远的点有多远（近似：在网格点和中心里找）。"""
    minx, miny, maxx, maxy = poly.bounds
    step = max((maxx - minx), (maxy - miny)) / 24 or 1.0
    best = poly.exterior.distance(poly.representative_point())
    y = miny
    while y <= maxy:
        x = minx
        while x <= maxx:
            p = P2(x, y)
            if poly.contains(p):
                best = max(best, poly.exterior.distance(p))
            x += step
        y += step
    return best


def roof_triangles(
    tags: Mapping[str, str], poly: Polygon, eave: float, top: float
) -> tuple[RoofTriangle, ...]:
    """轮廓 poly 上、屋檐 eave、最高处 top 的屋顶三角面；平顶（或屋顶不高）是空的。"""
    shape = roof_shape(tags)
    if not shape or top - eave < 0.05 or poly.is_empty:
        return ()
    fn, ridge = _height_fn(tags, shape, poly, eave, top)
    _, _, short, _ = _axes(poly)
    # 双坡、单坡顶沿屋脊切开后每一边都是平面，不用再切网格；曲面和离边越远越高的形状按网格切
    planar = shape in GABLED or shape in SKILLION
    cell = math.inf if planar else min(6.0, max(1.0, short / 12))
    pieces = [poly]
    if ridge is not None:
        pieces = [g for g in split(poly, ridge).geoms if isinstance(g, Polygon)] or [poly]
    out: list[RoofTriangle] = []
    for piece in pieces:
        minx, miny, maxx, maxy = piece.bounds
        if math.isinf(cell):
            cell = max(maxx - minx, maxy - miny) + 1
        cells: list[Polygon] = []
        y = miny
        while y < maxy:
            x = minx
            while x < maxx:
                cells.append(box(x, y, x + cell, y + cell))
                x += cell
            y += cell
        for c in cells:
            part = piece.intersection(c)
            for g in getattr(part, "geoms", [part]):
                if not isinstance(g, Polygon) or g.area < 1e-4:
                    continue
                for t in getattr(constrained_delaunay_triangles(g), "geoms", []):
                    if not isinstance(t, Polygon) or t.area < 1e-4:
                        continue
                    (a, b, c3) = [
                        (round(px, 2), round(py, 2)) for px, py in list(t.exterior.coords)[:3]
                    ]
                    out.append(
                        (
                            (a[0], a[1], round(fn(*a), 2)),
                            (b[0], b[1], round(fn(*b), 2)),
                            (c3[0], c3[1], round(fn(*c3), 2)),
                        )
                    )
    if not out:
        return ()
    covered = unary_union([Polygon([(v[0], v[1]) for v in t]) for t in out])
    if covered.area < poly.area * 0.98:
        return ()  # 剖得不完整（轮廓太怪）：按平顶
    return tuple(out)
