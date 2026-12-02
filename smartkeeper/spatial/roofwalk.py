"""在一栋楼的楼顶上走：沿着顶面走，不走太陡的面，不迈太高的坎。

- 能走的面：这栋楼每一块（部件、斜屋顶的三角面）露在外面的顶——不被别的部件压着（压着的那块是别的部件里面），
  坡度不超过 max_slope。每块的露天部分剖成三角形。
- 相邻两块（平面上共用一段边）之间能过去：共用边上两边顶面的高差不超过 max_step（台阶）。
  同一块里的三角形之间高差是 0。
- 在三角形图上找最短路（经过共用边的中点），再把能拉直的拐点去掉（同一块里、直线不出这一块的露天部分）。
  两个相邻拐点总在同一个三角形里，连线就贴着顶面。
- 起点或终点不在能走的面上、或者两头不连通，是 None（只能从楼里上下）。
"""

from __future__ import annotations

import heapq
import math
import threading
from collections.abc import Sequence
from dataclasses import dataclass

from shapely import STRtree, constrained_delaunay_triangles
from shapely.geometry import LineString, Polygon
from shapely.geometry import Point as P2
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from smartkeeper.contracts import MapChange, MapData, Point
from smartkeeper.spatial.geometry import (
    EPS,
    ROOF_TOL,
    Solid,
    effective,
    index,
    slope_deg,
    top_at,
)

# 平面上算“同一点”“共用一段边”的容差（米）
TOUCH = 0.05


@dataclass(frozen=True, slots=True)
class _Tri:
    poly: Polygon
    solid: int  # 属于第几块（_Surface.solids 的下标）


@dataclass(frozen=True, slots=True)
class _Surface:
    solids: tuple[Solid, ...]
    open_area: tuple[BaseGeometry, ...]  # 每一块露天、能走的部分
    tris: tuple[_Tri, ...]
    # 三角形之间的连接：(另一个三角形, 共用边的中点 x, y)
    links: tuple[tuple[tuple[int, float, float], ...], ...]
    tree: STRtree


def _z(sd: Solid, eff: dict[str, float | None], x: float, y: float) -> float:
    z = top_at(sd, eff, x, y)
    return sd.h if z is None else z


def _build(
    m: MapData, changes: Sequence[MapChange], fid: str, max_slope: float, max_step: float
) -> _Surface | None:
    idx = index(m)
    eff = effective(changes)
    mine = [sd for sd in idx.solids_of.get(fid, []) if top_at(sd, eff, *_mid(sd)) is not None]
    solids: list[Solid] = []
    areas: list[BaseGeometry] = []
    for sd in mine:
        if slope_deg(sd) > max_slope + 1e-9:
            continue
        mx, my = _mid(sd)
        top = _z(sd, eff, mx, my)
        # 压在这块顶上的别的部件（这栋楼的、别的楼的都算）
        over = [
            o.geom
            for o in idx.solids_near(sd.geom)
            if o is not sd
            and o.min_h - EPS <= top < _z(o, eff, mx, my) - ROOF_TOL
            and o.geom.intersects(sd.geom)
        ]
        area = sd.geom.difference(unary_union(over)) if over else sd.geom
        if area.area <= TOUCH * TOUCH:
            continue
        solids.append(sd)
        areas.append(area)
    if not solids:
        return None
    tris: list[_Tri] = []
    for k, area in enumerate(areas):
        for g in getattr(area, "geoms", [area]):
            if not isinstance(g, Polygon) or g.area <= EPS:
                continue
            for t in getattr(constrained_delaunay_triangles(g), "geoms", []):
                if isinstance(t, Polygon) and t.area > EPS:
                    tris.append(_Tri(t, k))
    if not tris:
        return None
    tree = STRtree([t.poly for t in tris])
    links: list[list[tuple[int, float, float]]] = [[] for _ in tris]
    for i, t in enumerate(tris):
        for j in tree.query(t.poly.buffer(TOUCH)):
            j = int(j)
            if j <= i:
                continue
            u = tris[j]
            # 共用的一段边：两条边界正好重合时就是它，否则（两块各自剖的三角形边不对齐）取挨着的那一段
            shared = t.poly.boundary.intersection(u.poly.boundary)
            if shared.length <= TOUCH * 2:
                shared = t.poly.boundary.intersection(u.poly.buffer(TOUCH))
            if shared.length <= TOUCH * 2:
                continue
            longest = max(_pieces(shared), key=lambda g: g.length)
            c = longest.interpolate(0.5, normalized=True)
            sa, sb = solids[t.solid], solids[u.solid]
            if t.solid != u.solid:
                # 共用边上两边的高差（两头和中点里最大的）
                ends = [c.x, c.y], *[list(q) for q in _ends(shared)]
                gap = max(abs(_z(sa, eff, x, y) - _z(sb, eff, x, y)) for x, y in ends)
                if gap > max_step + 1e-9:
                    continue
            links[i].append((j, c.x, c.y))
            links[j].append((i, c.x, c.y))
    return _Surface(tuple(solids), tuple(areas), tuple(tris), tuple(tuple(x) for x in links), tree)


def _mid(sd: Solid) -> tuple[float, float]:
    p = sd.geom.representative_point()
    return p.x, p.y


def _pieces(g: BaseGeometry) -> list[LineString]:
    if isinstance(g, LineString):
        return [g]
    out: list[LineString] = []
    for piece in getattr(g, "geoms", []):
        out += _pieces(piece)
    return out


def _ends(g: BaseGeometry) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for piece in getattr(g, "geoms", [g]):
        coords = list(getattr(piece, "coords", []))
        if coords:
            out += [(coords[0][0], coords[0][1]), (coords[-1][0], coords[-1][1])]
    return out


_CACHE: dict[tuple[object, ...], _Surface | None] = {}
_LOCK = threading.Lock()


def _surface(
    m: MapData, changes: Sequence[MapChange], fid: str, max_slope: float, max_step: float
) -> _Surface | None:
    eff = effective(changes)
    key = (m.id, len(m.features), m.bounds, fid, eff.get(fid, "-"), fid in eff, max_slope, max_step)
    with _LOCK:
        if key in _CACHE:
            return _CACHE[key]
    surf = _build(m, changes, fid, max_slope, max_step)
    with _LOCK:
        if len(_CACHE) > 64:
            _CACHE.clear()
        _CACHE[key] = surf
    return surf


def _tri_at(surf: _Surface, x: float, y: float) -> int | None:
    here = P2(x, y)
    best: tuple[float, int] | None = None
    for i in surf.tree.query(here.buffer(TOUCH)):
        d = surf.tris[int(i)].poly.distance(here)
        if d <= TOUCH and (best is None or d < best[0]):
            best = (d, int(i))
    return None if best is None else best[1]


def roof_path(
    m: MapData,
    changes: Sequence[MapChange],
    fid: str,
    a: Point,
    b: Point,
    max_slope: float,
    max_step: float,
) -> list[Point] | None:
    """在楼 fid 的楼顶上从 a 走到 b 的中间拐点（不含 a、b），贴着顶面；走不过去是 None。"""
    surf = _surface(m, changes, fid, max_slope, max_step)
    if surf is None:
        return None
    eff = effective(changes)
    ia, ib = _tri_at(surf, a.x, a.y), _tri_at(surf, b.x, b.y)
    if ia is None or ib is None:
        return None
    # Dijkstra：结点是三角形，到达一个三角形的位置是进它时经过的共用边中点
    start = (a.x, a.y)
    dist: dict[int, float] = {ia: 0.0}
    prev: dict[int, tuple[int, float, float]] = {}
    pos: dict[int, tuple[float, float]] = {ia: start}
    heap = [(0.0, ia)]
    while heap:
        d, i = heapq.heappop(heap)
        if i == ib:
            break
        if d > dist.get(i, math.inf) + 1e-9:
            continue
        x0, y0 = pos[i]
        for j, x, y in surf.links[i]:
            nd = d + math.hypot(x - x0, y - y0)
            if nd < dist.get(j, math.inf) - 1e-9:
                dist[j] = nd
                prev[j] = (i, x, y)
                pos[j] = (x, y)
                heapq.heappush(heap, (nd, j))
    if ib not in dist:
        return None
    # 倒着找回去：每个拐点记下它两边的三角形
    chain: list[tuple[float, float, int, int]] = []  # (x, y, 来的三角形, 去的三角形)
    k = ib
    while k != ia:
        i, x, y = prev[k]
        chain.append((x, y, i, k))
        k = i
    chain.reverse()
    # 拉直：同一块里、直线不出这一块的露天部分，就不必经过中间的拐点
    pts: list[tuple[float, float, int]] = [(a.x, a.y, surf.tris[ia].solid)]
    for x, y, ti, tj in chain:
        si, sj = surf.tris[ti].solid, surf.tris[tj].solid
        pts.append((x, y, si))
        if sj != si:
            pts.append((x, y, sj))
    pts.append((b.x, b.y, surf.tris[ib].solid))
    kept = [pts[0]]
    i = 0
    while i < len(pts) - 1:
        j = len(pts) - 1
        while j > i + 1:
            x0, y0, s0 = pts[i]
            x1, y1, s1 = pts[j]
            if (
                s0 == s1
                and all(p[2] == s0 for p in pts[i : j + 1])
                and surf.open_area[s0].buffer(TOUCH).covers(LineString([(x0, y0), (x1, y1)]))
            ):
                break
            j -= 1
        kept.append(pts[j])
        i = j
    out: list[Point] = []
    for x, y, k2 in kept[1:-1]:
        sd = surf.solids[k2]
        out.append(Point(x=x, y=y, z=_z(sd, eff, x, y)))
    return out
