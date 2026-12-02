"""范围技能瞄准时在地图上画的样子：形状落到地图上以后的几圈三维的线（每圈首尾不重复）。
界面把所有圈上的点投到屏幕上取凸包当作形状的轮廓（形状都是凸的，凸包就是它的外形），再描出每一圈。
只用来画，不用来判定谁在范围里。"""

from __future__ import annotations

import math

from smartkeeper.contracts import Point, SweepShape

# 一圈分成多少段
SEGMENTS = 32

type Vec = tuple[float, float, float]


def _unit(v: Vec) -> Vec:
    n = math.sqrt(v[0] ** 2 + v[1] ** 2 + v[2] ** 2)
    return (v[0] / n, v[1] / n, v[2] / n) if n > 1e-9 else (0.0, 1.0, 0.0)


def _cross(a: Vec, b: Vec) -> Vec:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _basis(d: Vec) -> tuple[Vec, Vec]:
    """和方向 d 垂直的两个单位向量（第一个是水平的，d 竖直时取正东）。"""
    up: Vec = (0.0, 0.0, 1.0) if abs(d[2]) < 0.99 else (1.0, 0.0, 0.0)
    u = _unit(_cross(d, up))
    return u, _unit(_cross(d, u))


def _circle(c: Point, u: Vec, w: Vec, r: float) -> tuple[Point, ...]:
    out: list[Point] = []
    for k in range(SEGMENTS):
        th = 2 * math.pi * k / SEGMENTS
        a, b = math.cos(th) * r, math.sin(th) * r
        out.append(
            Point(
                x=c.x + u[0] * a + w[0] * b,
                y=c.y + u[1] * a + w[1] * b,
                z=c.z + u[2] * a + w[2] * b,
            )
        )
    return tuple(out)


def rings(s: SweepShape) -> tuple[tuple[Point, ...], ...]:
    """长条（圆柱，两头平）：两头的圆；球：赤道和两条经线；长方体：底面和顶面；锥：底面的圆和顶点。"""
    if s.kind == "sphere" and s.center is not None and s.radius is not None:
        c, r = s.center, s.radius
        return (
            _circle(c, (1, 0, 0), (0, 1, 0), r),
            _circle(c, (1, 0, 0), (0, 0, 1), r),
            _circle(c, (0, 1, 0), (0, 0, 1), r),
        )
    if s.kind == "capsule" and s.a is not None and s.b is not None and s.radius is not None:
        a, b = s.a, s.b
        u, w = _basis(_unit((b.x - a.x, b.y - a.y, b.z - a.z)))
        return (_circle(a, u, w, s.radius), _circle(b, u, w, s.radius))
    o, t = s.origin, s.toward
    if o is None or t is None or s.length is None:
        return ()
    if s.kind == "box" and s.width is not None and s.height is not None:
        hx, hy, _ = _unit((t.x - o.x, t.y - o.y, 0.0))
        nx, ny = -hy * s.width / 2, hx * s.width / 2
        fx, fy = hx * s.length, hy * s.length

        def rect(z: float) -> tuple[Point, ...]:
            return (
                Point(x=o.x + nx, y=o.y + ny, z=z),
                Point(x=o.x + fx + nx, y=o.y + fy + ny, z=z),
                Point(x=o.x + fx - nx, y=o.y + fy - ny, z=z),
                Point(x=o.x - nx, y=o.y - ny, z=z),
            )

        return (rect(o.z - s.height / 2), rect(o.z + s.height / 2))
    if s.kind == "cone" and s.angle is not None:
        d = _unit((t.x - o.x, t.y - o.y, t.z - o.z))
        u, w = _basis(d)
        base = Point(x=o.x + d[0] * s.length, y=o.y + d[1] * s.length, z=o.z + d[2] * s.length)
        return ((o,), _circle(base, u, w, s.length * math.tan(math.radians(s.angle))))
    return ()
