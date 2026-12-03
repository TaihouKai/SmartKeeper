"""范围打到的楼被占去了多少：每栋楼从被打到的最低处往上那一截，被范围占去的体积比例。毁不毁由引擎按规则包的阈值定
（够了就从那个高度往上毁掉；最低处是地面就是整栋）。

体积按水平切片算：在范围和这些楼重叠的高度里切成若干层（每层不超过 SLICE 米，最多 MAX_SLICES 层），
每层取范围在这个高度的横截面，和楼的每个部件的轮廓求交，面积乘层厚。已经毁掉的部分不算（分母也不算）。
斜屋顶的三角块按它的最高处算（简化：顶面以下全算楼）。
横截面：长方体是它的底面；球是圆；长条（两头平的圆柱）和锥在斜着的时候是沿轴取一串点，各画一个水平的圆
（这一点到轴的距离以内），相邻两个圆取凸包连起来（近似）。
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence

from shapely.geometry import LineString
from shapely.geometry import Point as P2
from shapely.geometry import box as rect
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from smartkeeper.contracts import BuildingDamage, MapChange, MapData, Point, SweepShape
from smartkeeper.spatial.geometry import EPS, box_polygon, effective, index, prism_of

SLICE = 1.0  # 每层最厚（米）
MAX_SLICES = 64
MIN_SLICES = 8
AXIS_STEPS = 32  # 斜着的长条、锥沿轴取多少段
QUAD = 8  # 圆的每四分之一用几段折线


def _need(v: float | None) -> float:
    return v if v is not None and v > 0 else 0.0


def _span(s: SweepShape) -> tuple[float, float]:
    """范围的高度区间。"""
    if s.kind == "sphere" and s.center is not None:
        r = _need(s.radius)
        return s.center.z - r, s.center.z + r
    if s.kind == "capsule" and s.a is not None and s.b is not None:
        r = _need(s.radius)
        return min(s.a.z, s.b.z) - r, max(s.a.z, s.b.z) + r
    if s.kind == "box":
        _, lo, hi = box_polygon(s)
        return lo, hi
    o, axis, length, rho = _cone(s)
    tip = Point(x=o.x + axis[0] * length, y=o.y + axis[1] * length, z=o.z + axis[2] * length)
    return min(o.z, tip.z - rho), max(o.z, tip.z + rho)


def _bounds(s: SweepShape) -> BaseGeometry:
    """范围在平面上的外接框（找候选的楼用）。"""
    if s.kind == "sphere" and s.center is not None:
        r = _need(s.radius)
        return rect(s.center.x - r, s.center.y - r, s.center.x + r, s.center.y + r)
    if s.kind == "capsule" and s.a is not None and s.b is not None:
        r = _need(s.radius)
        return rect(
            min(s.a.x, s.b.x) - r,
            min(s.a.y, s.b.y) - r,
            max(s.a.x, s.b.x) + r,
            max(s.a.y, s.b.y) + r,
        )
    if s.kind == "box":
        return box_polygon(s)[0]
    o, axis, length, rho = _cone(s)
    tx, ty = o.x + axis[0] * length, o.y + axis[1] * length
    return rect(min(o.x, tx) - rho, min(o.y, ty) - rho, max(o.x, tx) + rho, max(o.y, ty) + rho)


def _cone(s: SweepShape) -> tuple[Point, tuple[float, float, float], float, float]:
    """锥的顶点、轴的方向（单位向量）、长度、底面半径。"""
    assert s.origin is not None and s.toward is not None
    o, t = s.origin, s.toward
    d = (t.x - o.x, t.y - o.y, t.z - o.z)
    n = math.sqrt(sum(c * c for c in d)) or 1.0
    length = _need(s.length)
    return (
        o,
        (d[0] / n, d[1] / n, d[2] / n),
        length,
        length * math.tan(math.radians(_need(s.angle))),
    )


def _discs(centers: Sequence[tuple[float, float, float, float]], z: float) -> BaseGeometry | None:
    """沿轴的一串球（x、y、z、半径）在高度 z 的水平截面，相邻两个取凸包连起来。"""
    rings: list[BaseGeometry | None] = []
    for x, y, cz, r in centers:
        d = z - cz
        rings.append(
            P2(x, y).buffer(math.sqrt(r * r - d * d), quad_segs=QUAD) if abs(d) < r else None
        )
    parts: list[BaseGeometry] = []
    for g, h in itertools.pairwise(rings):
        if g is not None and h is not None:
            parts.append(unary_union([g, h]).convex_hull)
        elif g is not None:
            parts.append(g)
    if rings and rings[-1] is not None:
        parts.append(rings[-1])
    return unary_union(parts) if parts else None


def _section(s: SweepShape, z: float) -> BaseGeometry | None:
    """范围在高度 z 的水平截面；这个高度上没有是 None。"""
    if s.kind == "sphere" and s.center is not None:
        r, d = _need(s.radius), z - s.center.z
        return (
            P2(s.center.x, s.center.y).buffer(math.sqrt(r * r - d * d), quad_segs=QUAD)
            if abs(d) < r
            else None
        )
    if s.kind == "box":
        poly, lo, hi = box_polygon(s)
        return poly if lo - EPS <= z <= hi + EPS else None
    if s.kind == "capsule" and s.a is not None and s.b is not None:
        a, b, r = s.a, s.b, _need(s.radius)
        flat = math.hypot(b.x - a.x, b.y - a.y) > EPS
        if flat and abs(b.z - a.z) <= EPS:
            d = z - a.z
            if abs(d) >= r:
                return None
            return LineString([(a.x, a.y), (b.x, b.y)]).buffer(
                math.sqrt(r * r - d * d), quad_segs=QUAD, cap_style="flat"
            )
        pts = [
            (
                a.x + (b.x - a.x) * k / AXIS_STEPS,
                a.y + (b.y - a.y) * k / AXIS_STEPS,
                a.z + (b.z - a.z) * k / AXIS_STEPS,
                r,
            )
            for k in range(AXIS_STEPS + 1)
        ]
        sec = _discs(pts, z)
        if sec is None or not flat:
            return sec
        # 两头是平的：不往 a 之前、b 之后多出去
        return sec.intersection(LineString([(a.x, a.y), (b.x, b.y)]).buffer(r, cap_style="flat"))
    o, axis, length, rho = _cone(s)
    pts = [
        (
            o.x + axis[0] * length * k / AXIS_STEPS,
            o.y + axis[1] * length * k / AXIS_STEPS,
            o.z + axis[2] * length * k / AXIS_STEPS,
            max(rho * k / AXIS_STEPS, EPS),
        )
        for k in range(AXIS_STEPS + 1)
    ]
    return _discs(pts, z)


def damage(m: MapData, changes: Sequence[MapChange], s: SweepShape) -> tuple[BuildingDamage, ...]:
    eff = effective(changes)
    idx = index(m)
    foot = _bounds(s)
    zlo, zhi = _span(s)
    solids = [
        (sd, p)
        for sd in idx.solids_near(foot)
        if (p := prism_of(sd, eff)) is not None and sd.geom.intersects(foot)
    ]
    if not solids:
        return ()
    # 只在范围和这些楼都有的高度里切
    lo = max(zlo, min(p[0] for _, p in solids))
    hi = min(zhi, max(p[1] for _, p in solids))
    if hi - lo <= EPS:
        return ()
    n = max(MIN_SLICES, min(MAX_SLICES, math.ceil((hi - lo) / SLICE)))
    dz = (hi - lo) / n
    layers = [(lo + k * dz, lo + (k + 1) * dz, _section(s, lo + (k + 0.5) * dz)) for k in range(n)]
    hit: dict[str, float] = {}
    low: dict[str, float] = {}
    for sd, (plo, phi) in solids:
        for z0, z1, sec in layers:
            thick = min(z1, phi) - max(z0, plo)
            if sec is None or thick <= EPS:
                continue
            area = sd.geom.intersection(sec).area
            if area <= EPS:
                continue
            hit[sd.id] = hit.get(sd.id, 0.0) + area * thick
            low[sd.id] = min(low.get(sd.id, math.inf), max(z0, plo))
    out: list[BuildingDamage] = []
    for fid in sorted(hit):
        # 分母：这栋楼从被打到的最低处往上的那一截
        whole = 0.0
        for sd in idx.solids_of.get(fid, []):
            p = prism_of(sd, eff)
            if p is not None and p[1] > low[fid]:
                whole += sd.geom.area * (p[1] - max(p[0], low[fid]))
        if whole > EPS:
            out.append(
                BuildingDamage(
                    feature=fid,
                    share=round(min(1.0, hit[fid] / whole), 4),
                    z_from=round(low[fid], 2),
                )
            )
    return tuple(out)
