"""范围技能瞄准时在地图上画的轮廓：形状落到地图上以后的一圈三维的点（首尾不重复）。只用来画，不用来判定谁在范围里。"""

from __future__ import annotations

import math

from smartkeeper.contracts import Point, SweepShape

# 圆和弧分成多少段
SEGMENTS = 48


def _heading(o: Point, t: Point) -> tuple[float, float]:
    """o 朝 t 的水平方向（单位向量）；t 就在 o 的正上方或正下方时朝正北。"""
    dx, dy = t.x - o.x, t.y - o.y
    n = math.hypot(dx, dy)
    return (dx / n, dy / n) if n > 1e-9 else (0.0, 1.0)


def outline(s: SweepShape) -> list[Point]:
    """长条（圆柱）：沿轴线、宽是直径的长方形，两头的高度跟着轴线；球：球心高度上的一圈；
    长方体：起点高度上的长方形；锥：顶点加上底面那一圈在水平面上的弧。"""
    if s.kind == "sphere" and s.center is not None and s.radius is not None:
        c, r = s.center, s.radius
        return [
            Point(
                x=c.x + r * math.cos(2 * math.pi * k / SEGMENTS),
                y=c.y + r * math.sin(2 * math.pi * k / SEGMENTS),
                z=c.z,
            )
            for k in range(SEGMENTS)
        ]
    if s.kind == "capsule" and s.a is not None and s.b is not None and s.radius is not None:
        a, b, r = s.a, s.b, s.radius
        hx, hy = _heading(a, b)
        nx, ny = -hy * r, hx * r
        return [
            Point(x=a.x + nx, y=a.y + ny, z=a.z),
            Point(x=b.x + nx, y=b.y + ny, z=b.z),
            Point(x=b.x - nx, y=b.y - ny, z=b.z),
            Point(x=a.x - nx, y=a.y - ny, z=a.z),
        ]
    o, t = s.origin, s.toward
    if o is None or t is None or s.length is None:
        return []
    hx, hy = _heading(o, t)
    if s.kind == "box" and s.width is not None:
        w = s.width / 2
        nx, ny = -hy * w, hx * w
        fx, fy = hx * s.length, hy * s.length
        return [
            Point(x=o.x + nx, y=o.y + ny, z=o.z),
            Point(x=o.x + fx + nx, y=o.y + fy + ny, z=o.z),
            Point(x=o.x + fx - nx, y=o.y + fy - ny, z=o.z),
            Point(x=o.x - nx, y=o.y - ny, z=o.z),
        ]
    if s.kind == "cone" and s.angle is not None:
        flat = math.hypot(t.x - o.x, t.y - o.y)
        up = math.atan2(t.z - o.z, flat)
        reach, rise = s.length * math.cos(up), s.length * math.sin(up)
        half = math.radians(s.angle)
        base = math.atan2(hy, hx)
        arc = [
            Point(
                x=o.x + reach * math.cos(base - half + 2 * half * k / SEGMENTS),
                y=o.y + reach * math.sin(base - half + 2 * half * k / SEGMENTS),
                z=o.z + rise,
            )
            for k in range(SEGMENTS + 1)
        ]
        return [o, *arc]
    return []
