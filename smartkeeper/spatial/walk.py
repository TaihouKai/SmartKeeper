"""地面上不沿路的走法：两点之间直线能不能走（clear_path），以及绕开楼的最短路（free_route）。

- 挡路的是楼（有高度的建筑轮廓）；起点、终点所在的那栋不算（从楼里走出来、走进楼里）。
- 路永远能走：地图上从楼底下、楼里穿过去的路（车站的通道、骑楼）照样走得过去，楼只挡路以外的地方。
  所以“不沿路走”是在空地和路上找最短的走法，不是哪儿都不许进楼（不然车站一带的楼连成一片，出不去）。
- free_route：在两点周围的一块地方铺格子（边长按范围大小定，至少 MIN_CELL 米），楼（往外扩一点，留出离墙的距离；
  路经过的地方除外）占的格子不能走，格子上按 8 个方向找最短路（Dijkstra），再把折线拉直：能直接走到的就不拐。
  范围里走不通就把范围扩大一倍再找；整张图都走不通（被楼围死）时是空的（走直线）。
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from typing import Any, cast

import numpy as np
import shapely
from scipy.sparse import coo_matrix  # pyright: ignore[reportMissingTypeStubs]
from scipy.sparse.csgraph import (  # pyright: ignore[reportMissingTypeStubs]
    dijkstra,  # pyright: ignore[reportUnknownVariableType]
)
from shapely.geometry import LineString
from shapely.geometry import Point as P2
from shapely.geometry import box as rect
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from smartkeeper.contracts import MapData
from smartkeeper.spatial.geometry import index

XY = tuple[float, float]

MIN_CELL = 1.0  # 格子最小边长（米）
MAX_CELLS = 200_000  # 一次最多铺多少格（范围大时格子变大）
MARGIN = 60.0  # 两点的外接框往外多留多少（米），至少；也至少是两点距离的一半
WALL_GAP = 0.3  # 离墙至少多远（米）
PASSAGE = 2.0  # 穿过楼的路两边各算多宽能走（米）


def _d(a: XY, b: XY) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def walls(m: MapData, area: BaseGeometry, a: XY, b: XY) -> Iterator[BaseGeometry]:
    """area 附近挡路的楼的轮廓（a、b 所在的那栋不算）。"""
    pa, pb = P2(a), P2(b)
    for f in index(m).candidates(area):
        if f.kind != "building" or f.h <= f.min_h:
            continue
        if f.geom.covers(pa) or f.geom.covers(pb):
            continue
        yield f.geom


def _blocks(seg: LineString, g: BaseGeometry) -> bool:
    return seg.crosses(g) or seg.within(g)


def clear_path(m: MapData, a: XY, b: XY) -> bool:
    """平面上 a 到 b 的直线不穿过建筑（a、b 所在的那栋不算）。"""
    if _d(a, b) <= 1e-9:
        return True
    seg = LineString([a, b])
    return not any(_blocks(seg, w) for w in walls(m, seg, a, b))


class _Field:
    """一块范围里能走的地方：楼减去穿过它的路（两边各 PASSAGE 米）是障碍。"""

    def __init__(self, m: MapData, a: XY, b: XY, area: tuple[float, float, float, float]) -> None:
        frame = rect(*area)
        ws = list(walls(m, frame, a, b))
        roads = [
            f.geom
            for f in index(m).candidates(frame)
            if f.kind == "road" and any(f.geom.intersects(w) for w in ws)
        ]
        self.passages: BaseGeometry | None = unary_union(roads).buffer(PASSAGE) if roads else None
        pieces: list[BaseGeometry] = []
        for w in ws:
            g = w.difference(self.passages) if self.passages is not None else w
            pieces += [p for p in getattr(g, "geoms", [g]) if not p.is_empty]
        self.obstacles = pieces
        self.tree = shapely.STRtree(pieces)

    def clear(self, a: XY, b: XY) -> bool:
        if _d(a, b) <= 1e-9:
            return True
        seg = LineString([a, b])
        return not any(_blocks(seg, self.obstacles[int(i)]) for i in self.tree.query(seg))


def free_route(m: MapData, a: XY, b: XY) -> list[XY]:
    """不沿路、绕开楼从 a 走到 b 的拐点（不含 a、b）。直线能走、或者怎么都走不通时是空的。"""
    if clear_path(m, a, b):
        return []
    mx0, my0, mx1, my1 = m.bounds
    bx0, by0 = min(mx0, a[0], b[0]), min(my0, a[1], b[1])
    bx1, by1 = max(mx1, a[0], b[0]), max(my1, a[1], b[1])
    margin = max(MARGIN, _d(a, b) / 2)
    while True:
        area = (
            max(bx0, min(a[0], b[0]) - margin),
            max(by0, min(a[1], b[1]) - margin),
            min(bx1, max(a[0], b[0]) + margin),
            min(by1, max(a[1], b[1]) + margin),
        )
        field = _Field(m, a, b, area)
        if field.clear(a, b):  # 只隔着一条穿楼的路：直接走
            return []
        cells = _grid_path(field, a, b, area)
        if cells is not None:
            return _straighten(field, [a, *cells, b])[1:-1]
        if area == (bx0, by0, bx1, by1):
            return []
        margin *= 2


def _grid_path(
    field: _Field, a: XY, b: XY, area: tuple[float, float, float, float]
) -> list[XY] | None:
    """格子上的最短路（格子中心，从 a 附近到 b 附近）；走不通是 None。"""
    x0, y0, x1, y1 = area
    w, h = max(x1 - x0, 1e-6), max(y1 - y0, 1e-6)
    cell = max(MIN_CELL, math.sqrt(w * h / MAX_CELLS))
    nx, ny = max(2, math.ceil(w / cell)), max(2, math.ceil(h / cell))
    xs = x0 + (np.arange(nx) + 0.5) * cell
    ys = y0 + (np.arange(ny) + 0.5) * cell
    gx, gy = np.meshgrid(xs, ys)
    px, py = gx.ravel(), gy.ravel()
    centers = shapely.points(px, py)
    free = np.ones(ny * nx, dtype=bool)
    # 障碍往外扩：格子中心离墙比半格远，相邻两格之间走直线不会擦到楼角（斜着走另有两边的格子也得能走）；
    # 路经过的地方不扩（窄的通道也走得过去）
    if field.obstacles:
        grown = shapely.STRtree([o.buffer(WALL_GAP + cell * 0.5) for o in field.obstacles])
        free[grown.query(centers, predicate="intersects")[0]] = False
        if field.passages is not None:
            free[shapely.contains_xy(field.passages, px, py)] = True
    if not free.any():
        return None
    ok = free.reshape(ny, nx)

    def nearest(p: XY) -> int:
        d2 = (px - p[0]) ** 2 + (py - p[1]) ** 2
        d2[~free] = np.inf
        return int(np.argmin(d2))

    s, t = nearest(a), nearest(b)
    ids = np.arange(ny * nx).reshape(ny, nx)
    rows: list[Any] = []
    cols: list[Any] = []
    wts: list[Any] = []

    def link(src: Any, dst: Any, mask: Any, length: float) -> None:
        rows.append(src[mask])
        cols.append(dst[mask])
        wts.append(np.full(int(mask.sum()), length))

    link(ids[:, :-1], ids[:, 1:], ok[:, :-1] & ok[:, 1:], cell)  # 向东
    link(ids[:-1, :], ids[1:, :], ok[:-1, :] & ok[1:, :], cell)  # 向北
    # 斜着走：两边的格子也得能走（不从两栋楼的夹角之间挤过去）
    diag = cell * math.sqrt(2)
    box4 = ok[:-1, :-1] & ok[1:, 1:] & ok[:-1, 1:] & ok[1:, :-1]
    link(ids[:-1, :-1], ids[1:, 1:], box4, diag)
    link(ids[:-1, 1:], ids[1:, :-1], box4, diag)
    n = ny * nx
    graph = coo_matrix(
        (np.concatenate(wts), (np.concatenate(rows), np.concatenate(cols))), shape=(n, n)
    ).tocsr()
    dist, pred = cast(
        tuple[Any, Any],
        dijkstra(graph, directed=False, indices=s, return_predecessors=True),
    )
    if not np.isfinite(dist[t]):
        return None
    chain: list[int] = [t]
    while chain[-1] != s:
        chain.append(int(pred[chain[-1]]))
    chain.reverse()
    return [(float(px[k]), float(py[k])) for k in chain]


def _straighten(field: _Field, pts: list[XY]) -> list[XY]:
    """把折线拉直：从每个点尽量直接走到更远的点（直线不穿障碍）。先倍增着往前试，再二分找最远的。"""
    out = [pts[0]]
    i = 0
    last = len(pts) - 1
    while i < last:
        good, step = i + 1, 1
        while good + step <= last and field.clear(pts[i], pts[good + step]):
            good += step
            step *= 2
        lo, hi = good, min(good + step, last + 1)
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if field.clear(pts[i], pts[mid]):
                lo = mid
            else:
                hi = mid
        i = lo
        out.append(pts[i])
    return out
