"""飞行路线：两点之间直线飞，撞到楼就按（近似的）最短距离绕开。

三维里绕开一堆柱体的严格最短路没有又准又快的算法，这里取两条候选里短的那条：
- 从上面翻过去：在起点到终点那条直线所在的竖直平面里，越过沿途每栋楼（楼顶上方 ROOF_CLEAR 米）的最短折线
  （起点、终点和各楼两边上方的点组成的上凸包，像拉紧的绳子）。不能高过飞行高度上限。
- 从旁边绕过去：在水平面上绕开挡路的楼（轮廓外扩 WALL_CLEAR 米、连在一起的合成一片取凸包）的最短折线
  （可见图上的最短路），高度沿路线均匀地从起点变到终点。绕的过程中又撞到别的楼就把它也加进来重算。
两条都不行（例如上限太低翻不过去、又被楼围死了）就是飞不过去。不会混着用（一部分绕、一部分翻）。
"""

from __future__ import annotations

import heapq
import itertools
import math
from collections.abc import Sequence

from shapely.geometry import LineString, Polygon
from shapely.geometry import Point as P2
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.prepared import prep

from smartkeeper.contracts import MapChange, MapData, Point
from smartkeeper.spatial.geometry import EPS, effective, flight_blockers, index, prism_of

# 从楼旁边飞过时离墙多远（米）；从楼顶上飞过时高出楼顶多少（米）
WALL_CLEAR = 1.5
ROOF_CLEAR = 2.0
# 从旁边绕：撞到新的楼就加进来重算，最多这么多次
AROUND_ROUNDS = 8


def _length(pts: Sequence[Point]) -> float:
    return sum(math.dist((a.x, a.y, a.z), (b.x, b.y, b.z)) for a, b in itertools.pairwise(pts))


def _over(
    m: MapData, changes: Sequence[MapChange], a: Point, b: Point, ceiling: float
) -> list[Point] | None:
    """从上面翻过去：竖直平面里越过沿途各楼的上凸包。高过上限是 None。"""
    flat = math.hypot(b.x - a.x, b.y - a.y)
    if flat <= EPS:
        return None
    seg = LineString([(a.x, a.y), (b.x, b.y)])
    eff = effective(changes)
    pts: list[tuple[float, float]] = [(0.0, a.z), (flat, b.z)]
    for f in index(m).solids_near(seg.buffer(WALL_CLEAR)):
        prism = prism_of(f, eff)
        if prism is None:
            continue
        hit = seg.intersection(f.geom.buffer(WALL_CLEAR, join_style="mitre"))
        if hit.is_empty:
            continue
        top = prism[1] + ROOF_CLEAR
        for x, y in _coords(hit):
            # 起点、终点在这栋楼的楼顶上：翻越点放在离它一点点的地方（最后竖直落下 ROOF_CLEAR 米）
            pts.append((min(max(seg.project(P2(x, y)), 0.01), flat - 0.01), top))
    hull = _upper_hull(sorted(pts))
    if any(z > ceiling + 1e-6 for _, z in hull):
        return None
    return [
        Point(x=a.x + (b.x - a.x) * s / flat, y=a.y + (b.y - a.y) * s / flat, z=z)
        for s, z in hull[1:-1]
    ]


def _coords(g: BaseGeometry) -> list[tuple[float, float]]:
    if g.is_empty:
        return []
    parts = getattr(g, "geoms", None)
    if parts is not None:
        return [c for p in parts for c in _coords(p)]
    return [(float(x), float(y)) for x, y, *_ in g.coords]


def _upper_hull(pts: Sequence[tuple[float, float]]) -> list[tuple[float, float]]:
    """按横坐标排好的点的上凸包（从最左到最右）。"""
    out: list[tuple[float, float]] = []
    for p in pts:
        while len(out) >= 2:
            (x1, y1), (x2, y2) = out[-2], out[-1]
            # out[-1] 在 out[-2]→p 的连线下面或线上：去掉
            if (x2 - x1) * (p[1] - y1) - (y2 - y1) * (p[0] - x1) >= 0:
                out.pop()
            else:
                break
        out.append(p)
    return out


def _obstacles(m: MapData, ids: set[str], a: Point, b: Point) -> list[Polygon]:
    """这些楼外扩 WALL_CLEAR 米、连在一起的合成一片；每一片取凸包（起点或终点落在凸包里时用这一片本身）。
    起点或终点离某一片里的楼不到 WALL_CLEAR 米（贴着墙停着）：这一片只外扩它离墙距离的一半，免得它被围在里面出不去。"""
    idx = index(m)
    raw = {i: idx.by_id[i].geom for i in sorted(ids) if i in idx.by_id}
    if not raw:
        return []
    ends = (P2(a.x, a.y), P2(b.x, b.y))
    merged = unary_union(
        [g.buffer(WALL_CLEAR, join_style="mitre", mitre_limit=2.0) for g in raw.values()]
    )
    out: list[Polygon] = []
    for part in getattr(merged, "geoms", [merged]):
        if not isinstance(part, Polygon):
            continue
        shape: BaseGeometry = part
        if any(part.contains(e) for e in ends):
            mine = unary_union([g for g in raw.values() if g.intersects(part)])
            gap = min(mine.distance(e) for e in ends)
            shape = mine.buffer(min(WALL_CLEAR, gap / 2), join_style="mitre", mitre_limit=2.0)
        for piece in getattr(shape, "geoms", [shape]):
            if not isinstance(piece, Polygon):
                continue
            hull = piece.convex_hull
            if isinstance(hull, Polygon) and not any(hull.contains(e) for e in ends):
                out.append(hull)
                continue
            thin = Polygon(piece.exterior).simplify(0.1)
            out.append(thin if isinstance(thin, Polygon) else Polygon(piece.exterior))
    return out


def _shortest_2d(
    start: tuple[float, float], end: tuple[float, float], polys: Sequence[Polygon]
) -> list[tuple[float, float]] | None:
    """水平面上从 start 到 end、不穿过这些多边形内部的最短折线（可见图 + Dijkstra），含两头。"""
    shrunk = [p.buffer(-0.01) for p in polys]
    blocks = [prep(s) for s in shrunk if not s.is_empty]
    nodes: list[tuple[float, float]] = [start, end]
    for p in polys:
        nodes += [(float(x), float(y)) for x, y in list(p.exterior.coords)[:-1]]

    def visible(u: tuple[float, float], v: tuple[float, float]) -> bool:
        if math.dist(u, v) <= EPS:
            return True
        line = LineString([u, v])
        return not any(bl.intersects(line) for bl in blocks)

    n = len(nodes)
    dist = [math.inf] * n
    prev = [-1] * n
    dist[0] = 0.0
    heap = [(0.0, 0)]
    done = [False] * n
    while heap:
        d, i = heapq.heappop(heap)
        if done[i]:
            continue
        done[i] = True
        if i == 1:
            break
        for j in range(n):
            if done[j] or j == i:
                continue
            nd = d + math.dist(nodes[i], nodes[j])
            if nd < dist[j] - 1e-9 and visible(nodes[i], nodes[j]):
                dist[j] = nd
                prev[j] = i
                heapq.heappush(heap, (nd, j))
    if not done[1]:
        return None
    path = [1]
    while path[-1] != 0:
        path.append(prev[path[-1]])
    return [nodes[i] for i in reversed(path)]


def _with_heights(flat: Sequence[tuple[float, float]], za: float, zb: float) -> list[Point]:
    """水平的折线配上高度：沿路线的长度从 za 均匀变到 zb。含两头。"""
    lens = [0.0]
    for u, v in itertools.pairwise(flat):
        lens.append(lens[-1] + math.dist(u, v))
    total = lens[-1]
    return [
        Point(x=x, y=y, z=za + (zb - za) * (lens[k] / total if total > EPS else 0.0))
        for k, (x, y) in enumerate(flat)
    ]


def _around(m: MapData, changes: Sequence[MapChange], a: Point, b: Point) -> list[Point] | None:
    """从旁边绕过去：撞到哪些楼就绕开哪些，绕的路上又撞到的再加进来。"""
    ids = set(flight_blockers(m, changes, [a, b]))
    for _ in range(AROUND_ROUNDS):
        flat = _shortest_2d((a.x, a.y), (b.x, b.y), _obstacles(m, ids, a, b))
        if flat is None:
            return None
        pts = _with_heights(flat, a.z, b.z)
        pts[0], pts[-1] = a, b
        hit = set(flight_blockers(m, changes, pts))
        if not hit:
            return pts[1:-1]
        if hit <= ids:
            return None  # 绕不开（例如起点、终点贴着楼）
        ids |= hit
    return None


def flight_path(
    m: MapData, changes: Sequence[MapChange], a: Point, b: Point, ceiling: float
) -> list[Point] | None:
    """从 a 飞到 b 的中间拐点（不含 a、b）：直线不撞楼就是空的；否则取从上面翻、从旁边绕里短的那条。
    都不行是 None。a、b 本身要在楼外（或者正好在楼顶上）。"""
    if not flight_blockers(m, changes, [a, b]):
        return []
    best: list[Point] | None = None
    for cand in (_over(m, changes, a, b, ceiling), _around(m, changes, a, b)):
        if cand is None:
            continue
        full = [a, *cand, b]
        if flight_blockers(m, changes, full) or any(p.z > ceiling + 1e-6 for p in full):
            continue
        if best is None or _length(full) < _length([a, *best, b]):
            best = cand
    return best
