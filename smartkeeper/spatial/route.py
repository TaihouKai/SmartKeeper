"""地面上的路线：道路网上的 A* 最短路。

- 路网取自地图里的道路（kind=road 的折线）。折线的顶点按 0.5 米对齐合并，相邻顶点之间连边；
  路口在原始数据里是共用的顶点，对齐以后自然连上。
- 被地图边缘切断、或者只差几米没连上的断头路：断头（只连着一条边的顶点）接到 BRIDGE 米以内最近的别的路上。
- 起点、终点各自接到最近的一段路上（接在垂足处；从起点直线走到垂足要不穿楼，穿楼就换下一段近的路），中间沿路网走。两点之间直线不穿过建筑时直接走直线。
- 不考虑单行道、红绿灯和人行道宽度：只是“沿着路走”，让路线和耗时像样。
"""

from __future__ import annotations

import heapq
import itertools
import math
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field

from shapely import STRtree
from shapely.geometry import LineString
from shapely.geometry import Point as P2

from smartkeeper.contracts import MapData, Point
from smartkeeper.spatial.geometry import index

SNAP = 0.5  # 顶点对齐的格子（米）
BRIDGE = 8.0  # 断头路最多跨多远接到别的路上（米）
ATTACH_SEARCH = 50.0  # 起点、终点找路接上时先看多远以内（米），找不到不穿楼的就加倍

XY = tuple[float, float]


@dataclass(slots=True)
class _Graph:
    nodes: list[XY] = field(default_factory=lambda: [])
    # 邻接：(邻点, 长度, 中间经过的点)；中间点用在“接到一段路的中间”的边上
    adj: list[list[tuple[int, float, tuple[XY, ...]]]] = field(default_factory=lambda: [])
    segs: list[tuple[int, int]] = field(default_factory=lambda: [])
    tree: STRtree | None = None

    def node(self, p: XY, keys: dict[tuple[int, int], int]) -> int:
        k = (round(p[0] / SNAP), round(p[1] / SNAP))
        hit = keys.get(k)
        if hit is None:
            hit = len(self.nodes)
            keys[k] = hit
            self.nodes.append(p)
            self.adj.append([])
        return hit

    def link(self, a: int, b: int, w: float, mid: tuple[XY, ...] = ()) -> None:
        self.adj[a].append((b, w, mid))
        self.adj[b].append((a, w, tuple(reversed(mid))))

    def seg_line(self, i: int) -> LineString:
        a, b = self.segs[i]
        return LineString([self.nodes[a], self.nodes[b]])


def _d(a: XY, b: XY) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _foot(p: XY, a: XY, b: XY) -> XY:
    """p 到线段 ab 的垂足（落在线段外时取端点）。"""
    dx, dy = b[0] - a[0], b[1] - a[1]
    ll = dx * dx + dy * dy
    if ll <= 1e-12:
        return a
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / ll))
    return (a[0] + dx * t, a[1] + dy * t)


def _build(m: MapData) -> _Graph:
    g = _Graph()
    keys: dict[tuple[int, int], int] = {}
    seen: set[tuple[int, int]] = set()
    for f in m.features:
        if f.kind != "road" or f.line is None:
            continue
        ids = [g.node((x, y), keys) for x, y in f.line]
        for a, b in itertools.pairwise(ids):
            if a == b or (min(a, b), max(a, b)) in seen:
                continue
            seen.add((min(a, b), max(a, b)))
            g.segs.append((a, b))
            g.link(a, b, _d(g.nodes[a], g.nodes[b]))
    if not g.segs:
        return g
    g.tree = STRtree([g.seg_line(i) for i in range(len(g.segs))])
    # 断头接到附近别的路上：接在垂足处（边上记下垂足，走的时候经过它）
    for n in range(len(g.nodes)):
        if len(g.adj[n]) != 1:
            continue
        p = g.nodes[n]
        own = {i for i, (a, b) in enumerate(g.segs) if n in (a, b)}
        best: tuple[float, int, XY] | None = None
        for i in g.tree.query(P2(p).buffer(BRIDGE)):
            i = int(i)
            a, b = g.segs[i]
            if i in own or n in (a, b) or g.adj[n][0][0] in (a, b):
                continue
            q = _foot(p, g.nodes[a], g.nodes[b])
            d = _d(p, q)
            if d <= BRIDGE and (best is None or d < best[0]):
                best = (d, i, q)
        if best is None:
            continue
        d, i, q = best
        a, b = g.segs[i]
        g.link(n, a, d + _d(q, g.nodes[a]), (q,))
        g.link(n, b, d + _d(q, g.nodes[b]), (q,))
    return g


_CACHE: dict[tuple[str, int, tuple[float, float, float, float]], _Graph] = {}
_LOCK = threading.Lock()


def graph(m: MapData) -> _Graph:
    key = (m.id, len(m.features), m.bounds)
    with _LOCK:
        g = _CACHE.get(key)
        if g is None:
            if len(_CACHE) > 16:
                _CACHE.clear()
            g = _build(m)
            _CACHE[key] = g
        return g


def clear_path(m: MapData, a: XY, b: XY) -> bool:
    """平面上 a 到 b 的直线不穿过建筑（a、b 所在的那栋不算：从楼里走出来、走进楼里）。"""
    if _d(a, b) <= 1e-9:
        return True
    seg = LineString([a, b])
    pa, pb = P2(a), P2(b)
    for f in index(m).candidates(seg):
        if f.kind != "building" or f.h <= f.min_h:
            continue
        if f.geom.covers(pa) or f.geom.covers(pb):
            continue
        if seg.crosses(f.geom) or seg.within(f.geom):
            return False
    return True


def _attach(m: MapData, g: _Graph, p: XY) -> tuple[int, XY] | None:
    """p 接到哪段路上、接在哪（垂足）：从 p 直线走到垂足不穿楼的路里最近的一段。
    由近到远找（搜索半径逐次加倍到整张图）；哪段都得穿楼（例如被楼围死的天井）时取最近的一段。"""
    if g.tree is None:
        return None
    nearest = g.tree.nearest(P2(p))
    if nearest is None:
        return None
    x0, y0, x1, y1 = m.bounds
    span = math.hypot(x1 - x0, y1 - y0) + _d(p, ((x0 + x1) / 2, (y0 + y1) / 2))
    tried: set[int] = set()
    r = ATTACH_SEARCH
    while True:
        found: list[tuple[float, int, XY]] = []
        for i in g.tree.query(P2(p).buffer(r)):
            i = int(i)
            if i in tried:
                continue
            a, b = g.segs[i]
            q = _foot(p, g.nodes[a], g.nodes[b])
            if _d(p, q) <= r:
                found.append((_d(p, q), i, q))
        for _, i, q in sorted(found):
            tried.add(i)
            if clear_path(m, p, q):
                return i, q
        if r >= span:
            break
        r *= 2
    a, b = g.segs[int(nearest)]
    return int(nearest), _foot(p, g.nodes[a], g.nodes[b])


def route(m: MapData, a: Point, b: Point) -> list[XY]:
    """拐点（不含 a、b）。直线不穿楼、没有路网、路网连不上时是空的（走直线）。"""
    pa, pb = (a.x, a.y), (b.x, b.y)
    if clear_path(m, pa, pb):
        return []
    g = graph(m)
    sa, sb = _attach(m, g, pa), _attach(m, g, pb)
    if sa is None or sb is None:
        return []
    (ia, fa), (ib, fb) = sa, sb
    # 临时的起点 S、终点 T，接在各自那段路的两端（经过垂足）
    S, T = len(g.nodes), len(g.nodes) + 1
    extra: dict[int, list[tuple[int, float, tuple[XY, ...]]]] = {S: [], T: []}
    for side, (i, foot, p) in ((S, (ia, fa, pa)), (T, (ib, fb, pb))):
        for end in g.segs[i]:
            w = _d(p, foot) + _d(foot, g.nodes[end])
            extra[side].append((end, w, (foot,)))
    if ia == ib:  # 接在同一段路上：沿这段路直接过去
        extra[S].append((T, _d(pa, fa) + _d(fa, fb) + _d(fb, pb), (fa, fb)))
    to_t = {end: w for end, w, _ in extra[T]}
    t_mid = {end: mid for end, _, mid in extra[T]}

    def pos(n: int) -> XY:
        return pa if n == S else pb if n == T else g.nodes[n]

    def edges(n: int) -> Sequence[tuple[int, float, tuple[XY, ...]]]:
        out = list(extra[n]) if n in extra else list(g.adj[n])
        if n in to_t:
            out.append((T, to_t[n], tuple(reversed(t_mid[n]))))
        return out

    best: dict[int, float] = {S: 0.0}
    prev: dict[int, tuple[int, tuple[XY, ...]]] = {}
    heap: list[tuple[float, float, int]] = [(_d(pa, pb), 0.0, S)]
    while heap:
        _, cost, n = heapq.heappop(heap)
        if n == T:
            break
        if cost > best.get(n, math.inf) + 1e-9:
            continue
        for nb, w, mid in edges(n):
            c = cost + w
            if c < best.get(nb, math.inf) - 1e-9:
                best[nb] = c
                prev[nb] = (n, mid)
                heapq.heappush(heap, (c + _d(pos(nb), pb), c, nb))
    if T not in prev:
        return []
    # 从 T 倒着找回 S，再按顺序排：每条边先经过它的中间点，再到它的终点
    pts: list[XY] = []
    chain: list[tuple[int, tuple[XY, ...]]] = []
    n = T
    while n != S:
        p, mid = prev[n]
        chain.append((n, mid))
        n = p
    chain.reverse()
    for node, mid in chain:
        pts.extend(mid)
        if node != T:
            pts.append(g.nodes[node])
    # 去掉重复的相邻点和与端点重合的点
    out: list[XY] = []
    for p in pts:
        if (out and _d(out[-1], p) < 0.05) or _d(p, pa) < 0.05 or _d(p, pb) < 0.05:
            continue
        out.append(p)
    return out
