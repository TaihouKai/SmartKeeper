"""连续时间上的空间判断：两个都在匀速直线移动的实体，什么时候看得到对方；沿路线什么时候进入某个范围；沿途经过什么。

不取样。两条轨迹都是分段匀速直线，把两条轨迹的拐点时刻合在一起切开，每一小段里两人都是匀速直线，
连线的两个端点是时间 s 的一次函数。这一小段里“看得到”只可能在下面这些时刻改变：

1. 距离等于感知半径：|B(s) - A(s)|² = R²，二次方程；
2. 连线扫过楼的一个角 w：cross(B(s) - A(s), w - A(s)) = 0，二次方程；
3. 一方跨过一面墙所在的直线：cross(Q - P, A(s) - P) = 0，一次方程；
4. 连线在穿过一面墙的地方正好擦过楼顶或楼底：交点在连线上的位置 λ = num(s)/den(s)（都是一次式），
   那里的高度 zA + λ(zB - zA) = h 化成 num·(zB - zA) + (zA - h)·den = 0，二次方程。
   斜屋顶的一块（三角面）顶是一个平面 h = c + gx·x + gy·y，同样化成二次方程；三角面里面连线和顶面的高差
   沿连线是一次函数，只会在边上变号，所以不另有时刻。

把这些根排好，相邻两个根之间“看得到”不变，用静态的视线判断（geometry.line_of_sight）在中点判一次即可。
得到的时间段端点就是方程的根，精确到浮点误差。
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Iterator, Sequence

from shapely.geometry import LineString, MultiPoint, Polygon
from shapely.geometry import Point as P2

from smartkeeper.contracts import MapChange, MapData, Point, Track
from smartkeeper.spatial.geometry import (
    EPS,
    SAME_FLOOR,
    dist3,
    effective,
    eye,
    index,
    line_of_sight,
    prism_of,
)

ROOT_EPS = 1e-9


def _lerp(a: Point, b: Point, f: float) -> Point:
    return Point(x=a.x + (b.x - a.x) * f, y=a.y + (b.y - a.y) * f, z=a.z + (b.z - a.z) * f)


def at(track: Track, t: float) -> tuple[Point, str | None]:
    """t 时刻的位置和所在建筑。超出时间范围时停在两头。"""
    ts, ps = track.times, track.points
    if t <= ts[0]:
        return ps[0], track.inside[0] if track.inside else None
    for i in range(len(ts) - 1):
        if t <= ts[i + 1]:
            span = ts[i + 1] - ts[i]
            f = 0.0 if span <= 0 else (t - ts[i]) / span
            return _lerp(ps[i], ps[i + 1], f), track.inside[i]
    return ps[-1], track.inside[-1] if track.inside else None


def _cuts(a: Track, b: Track) -> list[float]:
    lo = max(a.times[0], b.times[0])
    hi = min(a.times[-1], b.times[-1])
    if hi < lo:
        return []
    ts = sorted({lo, hi, *(t for t in (*a.times, *b.times) if lo < t < hi)})
    return ts


def _roots(qa: float, qb: float, qc: float) -> list[float]:
    """qa·s² + qb·s + qc = 0 的实根（退化成一次、常数时照样处理）。"""
    if abs(qa) < 1e-12:
        if abs(qb) < 1e-12:
            return []
        return [-qc / qb]
    disc = qb * qb - 4 * qa * qc
    if disc < 0:
        if disc > -1e-9 * max(1.0, qb * qb):
            return [-qb / (2 * qa)]
        return []
    r = math.sqrt(disc)
    # 数值稳定的写法
    q = -0.5 * (qb + math.copysign(r, qb))
    out = [q / qa]
    if abs(q) > 1e-12:
        out.append(qc / q)
    return out


def _in_range(
    d0: tuple[float, float, float], w: tuple[float, float, float], length: float, r: float
) -> tuple[float, float] | None:
    """|d0 + w·s| ≤ r 的 s 区间（和 [0, length] 取交集）。"""
    qa = w[0] ** 2 + w[1] ** 2 + w[2] ** 2
    qb = 2 * (d0[0] * w[0] + d0[1] * w[1] + d0[2] * w[2])
    qc = d0[0] ** 2 + d0[1] ** 2 + d0[2] ** 2 - r * r
    if qa < 1e-12:
        return (0.0, length) if qc <= EPS else None
    disc = qb * qb - 4 * qa * qc
    if disc < 0:
        return None
    sq = math.sqrt(disc)
    s1, s2 = (-qb - sq) / (2 * qa), (-qb + sq) / (2 * qa)
    lo, hi = max(0.0, s1), min(length, s2)
    return (lo, hi) if hi >= lo else None


def _rings(geom: Polygon) -> Iterator[list[tuple[float, float]]]:
    yield [(float(x), float(y)) for x, y in geom.exterior.coords]
    for r in geom.interiors:
        yield [(float(x), float(y)) for x, y in r.coords]


def _events(
    m: MapData,
    changes: Sequence[MapChange],
    a0: Point,
    va: tuple[float, float, float],
    b0: Point,
    vb: tuple[float, float, float],
    lo: float,
    hi: float,
) -> list[float]:
    """[lo, hi] 里视线可能改变的时刻（相对这一小段开头的 s）。"""
    pts = [(a0.x + va[0] * s, a0.y + va[1] * s) for s in (lo, hi)] + [
        (b0.x + vb[0] * s, b0.y + vb[1] * s) for s in (lo, hi)
    ]
    hull = MultiPoint(pts).convex_hull
    region = hull.buffer(1.0) if hull.area <= EPS else hull
    eff = effective(changes)
    out: list[float] = []
    # 一次式：A(s) = (ax + vax·s, ay + vay·s)，D(s) = B(s) - A(s)
    ax, ay, az = a0.x, a0.y, a0.z
    bx, by, bz = b0.x, b0.y, b0.z
    dx, dy = bx - ax, by - ay
    wx, wy = vb[0] - va[0], vb[1] - va[1]
    for f in index(m).solids_near(region):
        prism = prism_of(f, eff)
        if prism is None or not isinstance(f.geom, Polygon) or not f.geom.intersects(region):
            continue
        planes = [(prism[0], 0.0, 0.0), (prism[1], 0.0, 0.0)]
        if f.plane is not None:
            planes.append(f.plane)
        for ring in _rings(f.geom):
            for i in range(len(ring) - 1):
                (px, py), (qx, qy) = ring[i], ring[i + 1]
                # 2. 连线扫过角 P：cross(D, P - A) = 0
                #    D = (dx + wx s, dy + wy s)，P - A = (px - ax - va0 s, py - ay - va1 s)
                ux, uy = px - ax, py - ay
                qa_ = -wx * va[1] + wy * va[0]
                qb_ = wx * uy - dx * va[1] - (wy * ux - dy * va[0])
                qc_ = dx * uy - dy * ux
                out += _roots(qa_, qb_, qc_)
                # 3. 一方跨过这面墙所在的直线：cross(Q - P, X(s) - P) = 0
                ex, ey = qx - px, qy - py
                for x0, y0, vx, vy in ((ax, ay, va[0], va[1]), (bx, by, vb[0], vb[1])):
                    out += _roots(0.0, ex * vy - ey * vx, ex * (y0 - py) - ey * (x0 - px))
                # 4. 穿墙处的高度正好等于楼底、楼顶
                #    den(s) = cross(D(s), E)，num(s) = cross(P - A(s), E)，λ = num/den
                d_c = dx * ey - dy * ex
                d_v = wx * ey - wy * ex
                n_c = (px - ax) * ey - (py - ay) * ex
                n_v = -(va[0] * ey - va[1] * ex)
                # 楼底、楼顶各是一个面 z = c + gx·x + gy·y（平顶 gx = gy = 0；斜屋顶是三角面所在的平面，
                # 被毁截掉的高度也是一个平面）。穿墙处 X = A + λD 正好在面上：
                # (zA - c - gx·xA - gy·yA) + λ·(zD - gx·xD - gy·yD) = 0，两个系数都是 s 的一次式
                for c, gx, gy in planes:
                    za_c = az - c - gx * ax - gy * ay
                    za_v = va[2] - gx * va[0] - gy * va[1]
                    zd_c = (bz - az) - gx * dx - gy * dy
                    zd_v = (vb[2] - va[2]) - gx * wx - gy * wy
                    # num·zd + za·den = 0
                    qa2 = n_v * zd_v + za_v * d_v
                    qb2 = n_c * zd_v + n_v * zd_c + za_c * d_v + za_v * d_c
                    qc2 = n_c * zd_c + za_c * d_c
                    out += _roots(qa2, qb2, qc2)
    return sorted(s for s in out if lo + ROOT_EPS < s < hi - ROOT_EPS)


def _visible(
    m: MapData, changes: Sequence[MapChange], a: Point, ai: str | None, b: Point, bi: str | None
) -> bool:
    """一个人看另一个人（两人的眼睛之间，见 geometry.sees）。"""
    if ai is not None and ai == bi:
        return abs(a.z - b.z) < SAME_FLOOR
    return line_of_sight(m, changes, eye(a), eye(b)).visible


def _floor_range(dz0: float, wz: float, lo: float, hi: float) -> tuple[float, float] | None:
    """同一栋楼里 |高差| < SAME_FLOOR 的 s 区间（高差是 s 的一次函数），和 [lo, hi] 取交集。"""
    if abs(wz) < 1e-12:
        return (lo, hi) if abs(dz0) < SAME_FLOOR else None
    a, b = (-SAME_FLOOR - dz0) / wz, (SAME_FLOOR - dz0) / wz
    s0, s1 = max(lo, min(a, b)), min(hi, max(a, b))
    return (s0, s1) if s1 > s0 else None


def _merge(spans: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for lo, hi in sorted(spans):
        if out and lo <= out[-1][1] + 1e-6:
            out[-1] = (out[-1][0], max(out[-1][1], hi))
        else:
            out.append((lo, hi))
    return out


def seen_spans(
    m: MapData, changes: Sequence[MapChange], observer: Track, target: Track, radius: float
) -> list[tuple[float, float]]:
    """observer 看得到 target 的时间段（距离不超过 radius、两人眼睛之间有视线、同一栋楼里要同一层）。"""
    spans: list[tuple[float, float]] = []
    cuts = _cuts(observer, target)
    if not cuts:
        return []
    if len(cuts) == 1:
        cuts = [cuts[0], cuts[0]]
    still = (0.0, 0.0, 0.0)
    for t0, t1 in itertools.pairwise(cuts):
        length = t1 - t0
        # 所在建筑按这一小段中间算（轨迹的 inside 是按段给的，段的分界已经在 cuts 里）
        _, ai = at(observer, t0 + length / 2)
        _, bi = at(target, t0 + length / 2)
        a0, _ = at(observer, t0)
        b0, _ = at(target, t0)
        a1, _ = at(observer, t1)
        b1, _ = at(target, t1)
        if length > 0:
            va = ((a1.x - a0.x) / length, (a1.y - a0.y) / length, (a1.z - a0.z) / length)
            vb = ((b1.x - b0.x) / length, (b1.y - b0.y) / length, (b1.z - b0.z) / length)
        else:
            va = vb = still
        spans += _piece(m, changes, a0, va, ai, b0, vb, bi, t0, length, radius)
    return _merge(spans)


def _piece(
    m: MapData,
    changes: Sequence[MapChange],
    a0: Point,
    va: tuple[float, float, float],
    ai: str | None,
    b0: Point,
    vb: tuple[float, float, float],
    bi: str | None,
    t0: float,
    length: float,
    radius: float,
) -> list[tuple[float, float]]:
    """一小段时间里（两人都匀速直线）看得到的时间段。"""
    spans: list[tuple[float, float]] = []
    d0 = (b0.x - a0.x, b0.y - a0.y, b0.z - a0.z)
    w = (vb[0] - va[0], vb[1] - va[1], vb[2] - va[2])
    rng = _in_range(d0, w, length, radius + EPS)
    if rng is None:
        return spans
    lo, hi = rng
    if ai is not None and ai == bi:
        # 同一栋楼里：只看是不是同一层（高差是一次函数，直接解出来）
        fl = _floor_range(d0[2], w[2], lo, hi)
        if fl is not None:
            spans.append((t0 + fl[0], t0 + fl[1]))
        return spans
    # 视线连两人的眼睛：时刻按眼睛的位置算（和脚底差一个固定的高度，速度一样）
    marks = [lo, *_events(m, changes, eye(a0), va, eye(b0), vb, lo, hi), hi]
    for s0, s1 in itertools.pairwise(marks):
        mid = (s0 + s1) / 2
        pa = Point(x=a0.x + va[0] * mid, y=a0.y + va[1] * mid, z=a0.z + va[2] * mid)
        pb = Point(x=b0.x + vb[0] * mid, y=b0.y + vb[1] * mid, z=b0.z + vb[2] * mid)
        if _visible(m, changes, pa, ai, pb, bi):
            spans.append((t0 + s0, t0 + s1))
    if lo == hi:
        pa = Point(x=a0.x + va[0] * lo, y=a0.y + va[1] * lo, z=a0.z + va[2] * lo)
        pb = Point(x=b0.x + vb[0] * lo, y=b0.y + vb[1] * lo, z=b0.z + vb[2] * lo)
        if _visible(m, changes, pa, ai, pb, bi):
            spans.append((t0 + lo, t0 + lo))
    return spans


def near_spans(a: Track, b: Track, radius: float) -> list[tuple[float, float]]:
    """两人相距不超过 radius 的时间段（不看视线，气息用）。radius <= 0 时没有。"""
    if radius <= 0:
        return []
    spans: list[tuple[float, float]] = []
    cuts = _cuts(a, b)
    if not cuts:
        return []
    if len(cuts) == 1:
        cuts = [cuts[0], cuts[0]]
    for t0, t1 in itertools.pairwise(cuts):
        length = t1 - t0
        a0, _ = at(a, t0)
        b0, _ = at(b, t0)
        a1, _ = at(a, t1)
        b1, _ = at(b, t1)
        d0 = (b0.x - a0.x, b0.y - a0.y, b0.z - a0.z)
        d1 = (b1.x - a1.x, b1.y - a1.y, b1.z - a1.z)
        w = (
            ((d1[0] - d0[0]) / length, (d1[1] - d0[1]) / length, (d1[2] - d0[2]) / length)
            if length > 0
            else (0.0, 0.0, 0.0)
        )
        rng = _in_range(d0, w, length, radius + EPS)
        if rng is not None:
            spans.append((t0 + rng[0], t0 + rng[1]))
    return _merge(spans)


def enters(
    m: MapData, track: Track, center: Point, radius: float, feature_id: str | None = None
) -> float | None:
    """沿轨迹第一次从范围外进入范围的时刻。"""
    poly = None
    if feature_id is not None:
        f = index(m).by_id.get(feature_id)
        if f is None or not isinstance(f.geom, Polygon):
            return None
        poly = f.geom.buffer(EPS)

    def inside(p: Point) -> bool:
        if poly is not None:
            return bool(poly.covers(P2(p.x, p.y)))
        return dist3(p, center) <= radius

    if inside(track.points[0]):
        return None
    for i in range(len(track.times) - 1):
        a, b = track.points[i], track.points[i + 1]
        t0, t1 = track.times[i], track.times[i + 1]
        span = t1 - t0
        if poly is not None:
            if (a.x, a.y) == (b.x, b.y):
                continue
            seg = LineString([(a.x, a.y), (b.x, b.y)])
            hit = seg.intersection(poly)
            if hit.is_empty:
                continue
            f = min(
                seg.project(P2(c), normalized=True)
                for g in getattr(hit, "geoms", [hit])
                for c in g.coords
            )
            return t0 + span * f
        d0 = (a.x - center.x, a.y - center.y, a.z - center.z)
        w = ((b.x - a.x), (b.y - a.y), (b.z - a.z))
        rng = _in_range(d0, w, 1.0, radius)
        if rng is not None:
            return t0 + span * rng[0]
    return None


def along(m: MapData, points: Sequence[Point], radius: float) -> list[str]:
    """折线经过的地物，按在折线上第一次靠近的先后排列。"""
    if not points:
        return []
    xy = [(p.x, p.y) for p in points]
    line = LineString(xy) if len(set(xy)) > 1 else P2(xy[0])
    region = line.buffer(radius)
    hits: list[tuple[float, str]] = []
    for f in index(m).candidates(region):
        if f.geom.distance(line) > radius:
            continue
        pos = 0.0
        if isinstance(line, LineString):
            # 第一次走进离它 radius 米以内的地方
            near = line.intersection(f.geom.buffer(radius))
            coords = [c for g in getattr(near, "geoms", [near]) for c in g.coords]
            if coords:
                pos = min(line.project(P2(c)) for c in coords)
        hits.append((pos, f.id))
    return [fid for _, fid in sorted(hits)]
