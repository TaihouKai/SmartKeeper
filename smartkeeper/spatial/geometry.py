"""空间查询的实现。建筑一律当作柱体：先在平面上求交，再比较高度区间。不需要完整的 3D 引擎。"""

from __future__ import annotations

import itertools
import math
import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from shapely import (
    STRtree,
    make_valid,
    set_precision,  # pyright: ignore[reportUnknownVariableType]
    union_all,  # pyright: ignore[reportUnknownVariableType]
)
from shapely.geometry import LineString, MultiPoint, Polygon
from shapely.geometry import Point as P2
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from smartkeeper.contracts import (
    Body,
    BuildingHit,
    LosResult,
    MapChange,
    MapData,
    MapRow,
    Point,
    QueryResult,
    SweepShape,
    ValidationFailed,
    ViewSlab,
)

EPS = 1e-6
# 找楼外的点时看周围多远以内的楼（米）
OUTSIDE_SEARCH = 300.0
# 同一栋楼里算“同一层”的高差（米）：楼里看得见的只有同一层的人（不建室内几何）
SAME_FLOOR = 3.0


@dataclass(frozen=True, slots=True)
class _Feat:
    id: str
    kind: str
    name: str
    geom: BaseGeometry
    min_h: float
    h: float


class _Index:
    def __init__(self, m: MapData) -> None:
        feats: list[_Feat] = []
        for f in m.features:
            if f.polygon is not None:
                g: BaseGeometry = Polygon(f.polygon[0], f.polygon[1:])
            elif f.line is not None:
                g = LineString(f.line)
            else:
                assert f.point is not None
                g = P2(f.point)
            feats.append(_Feat(f.id, f.kind, f.name, g, f.min_height, f.height))
        self.feats = feats
        self.by_id = {f.id: f for f in feats}
        self.tree = STRtree([f.geom for f in feats])

    def candidates(self, g: BaseGeometry) -> Iterable[_Feat]:
        for i in self.tree.query(g):
            yield self.feats[int(i)]


_CACHE: dict[tuple[str, int, tuple[float, float, float, float]], _Index] = {}
_LOCK = threading.Lock()


def index(m: MapData) -> _Index:
    key = (m.id, len(m.features), m.bounds)
    with _LOCK:
        idx = _CACHE.get(key)
        if idx is None:
            if len(_CACHE) > 16:
                _CACHE.clear()
            idx = _Index(m)
            _CACHE[key] = idx
        return idx


def effective(changes: Sequence[MapChange]) -> dict[str, float | None]:
    """被毁建筑的有效顶高：None 表示整栋没了。"""
    out: dict[str, float | None] = {}
    for c in changes:
        if c.status != "destroyed":
            continue
        if c.feature in out and out[c.feature] is None:
            continue
        if c.above_z is None:
            out[c.feature] = None
        else:
            prev = out.get(c.feature)
            out[c.feature] = c.above_z if prev is None else min(prev, c.above_z)
    return out


def prism_of(f: _Feat, eff: dict[str, float | None]) -> tuple[float, float] | None:
    """建筑的有效高度区间 [底高, 顶高]；不是建筑或已全毁时返回 None。"""
    if f.kind != "building":
        return None
    top = f.h
    if f.id in eff:
        cut = eff[f.id]
        if cut is None:
            return None
        top = min(top, cut)
    if top <= f.min_h + EPS:
        return None
    return f.min_h, top


def dist3(a: Point, b: Point) -> float:
    return math.sqrt((a.x - b.x) ** 2 + (a.y - b.y) ** 2 + (a.z - b.z) ** 2)


def _interval_dist(z: float, lo: float, hi: float) -> float:
    if z < lo:
        return lo - z
    if z > hi:
        return z - hi
    return 0.0


def _clip(lo: float, hi: float, a: float, b: float) -> tuple[float, float] | None:
    x, y = max(lo, a), min(hi, b)
    return (x, y) if y >= x - EPS else None


def _pieces(geom: BaseGeometry) -> list[LineString]:
    if geom.is_empty:
        return []
    if isinstance(geom, LineString):
        return [geom] if geom.length > EPS else []
    out: list[LineString] = []
    for g in getattr(geom, "geoms", []):
        out += _pieces(g)
    return out


# ---------------- within / sphere ----------------


def within(
    m: MapData, changes: Sequence[MapChange], bodies: Sequence[Body], center: Point, radius: float
) -> QueryResult:
    idx = index(m)
    eff = effective(changes)
    ents = sorted(b.id for b in bodies if dist3(b.pos, center) <= radius + EPS)
    c2 = P2(center.x, center.y)
    feats: list[str] = []
    hits: list[BuildingHit] = []
    for f in idx.candidates(c2.buffer(radius)):
        d_xy = f.geom.distance(c2)
        prism = prism_of(f, eff)
        if f.kind == "building":
            if prism is None:
                continue
            d = math.hypot(d_xy, _interval_dist(center.z, *prism))
            if d <= radius + EPS:
                feats.append(f.id)
                span = math.sqrt(max(radius * radius - d_xy * d_xy, 0.0))
                iv = _clip(prism[0], prism[1], center.z - span, center.z + span)
                if iv is not None:
                    hits.append(BuildingHit(feature=f.id, z_from=iv[0], z_to=iv[1]))
        elif math.hypot(d_xy, center.z) <= radius + EPS:
            feats.append(f.id)
    return QueryResult(
        entities=tuple(ents),
        features=tuple(sorted(feats)),
        buildings=tuple(sorted(hits, key=lambda h: h.feature)),
    )


# ---------------- sweep ----------------


def _seg_dist(p: Point, a: Point, b: Point) -> float:
    ab = (b.x - a.x, b.y - a.y, b.z - a.z)
    ap = (p.x - a.x, p.y - a.y, p.z - a.z)
    ll = ab[0] ** 2 + ab[1] ** 2 + ab[2] ** 2
    t = 0.0 if ll == 0 else max(0.0, min(1.0, (ap[0] * ab[0] + ap[1] * ab[1] + ap[2] * ab[2]) / ll))
    q = Point(x=a.x + ab[0] * t, y=a.y + ab[1] * t, z=a.z + ab[2] * t)
    return dist3(p, q)


def _need(v: float | None, name: str) -> float:
    if v is None or v <= 0:
        raise ValidationFailed("spatial.bad_shape", param=name)
    return v


def _need_pt(v: Point | None, name: str) -> Point:
    if v is None:
        raise ValidationFailed("spatial.bad_shape", param=name)
    return v


def _heading(o: Point, t: Point) -> tuple[float, float]:
    dx, dy = t.x - o.x, t.y - o.y
    n = math.hypot(dx, dy)
    if n < EPS:
        raise ValidationFailed("spatial.no_direction")
    return dx / n, dy / n


def _sweep_capsule(
    m: MapData, eff: dict[str, float | None], bodies: Sequence[Body], s: SweepShape
) -> QueryResult:
    a, b, r = _need_pt(s.a, "a"), _need_pt(s.b, "b"), _need(s.radius, "radius")
    ents = sorted(x.id for x in bodies if _seg_dist(x.pos, a, b) <= r + EPS)
    idx = index(m)
    seg2 = LineString([(a.x, a.y), (b.x, b.y)]) if math.hypot(b.x - a.x, b.y - a.y) > EPS else None
    footprint = seg2.buffer(r) if seg2 is not None else P2(a.x, a.y).buffer(r)
    hits: list[BuildingHit] = []
    for f in idx.candidates(footprint):
        prism = prism_of(f, eff)
        if prism is None or not f.geom.intersects(footprint):
            continue
        if seg2 is None:
            zlo, zhi = min(a.z, b.z) - r, max(a.z, b.z) + r
        else:
            zs: list[float] = []
            for piece in _pieces(seg2.intersection(f.geom.buffer(r))):
                for x, y in piece.coords:
                    t = seg2.project(P2(x, y), normalized=True)
                    zs.append(a.z + (b.z - a.z) * t)
            if not zs:
                # 线段只擦到缓冲区的一个点
                t = seg2.project(f.geom.centroid, normalized=True)
                zs = [a.z + (b.z - a.z) * t]
            zlo, zhi = min(zs) - r, max(zs) + r
        iv = _clip(prism[0], prism[1], zlo, zhi)
        if iv is not None and iv[1] > iv[0] + EPS:
            hits.append(BuildingHit(feature=f.id, z_from=iv[0], z_to=iv[1]))
    return QueryResult(
        entities=tuple(ents), features=tuple(h.feature for h in hits), buildings=tuple(hits)
    )


def _box_polygon(s: SweepShape) -> tuple[Polygon, float, float]:
    o, t = _need_pt(s.origin, "origin"), _need_pt(s.toward, "toward")
    length, width, height = (
        _need(s.length, "length"),
        _need(s.width, "width"),
        _need(s.height, "height"),
    )
    dx, dy = _heading(o, t)
    nx, ny = -dy, dx
    hw = width / 2
    corners = [
        (o.x + nx * hw, o.y + ny * hw),
        (o.x + dx * length + nx * hw, o.y + dy * length + ny * hw),
        (o.x + dx * length - nx * hw, o.y + dy * length - ny * hw),
        (o.x - nx * hw, o.y - ny * hw),
    ]
    return Polygon(corners), o.z - height / 2, o.z + height / 2


def _sweep_box(
    m: MapData, eff: dict[str, float | None], bodies: Sequence[Body], s: SweepShape
) -> QueryResult:
    poly, zlo, zhi = _box_polygon(s)
    ents = sorted(
        x.id
        for x in bodies
        if zlo - EPS <= x.pos.z <= zhi + EPS and poly.buffer(EPS).covers(P2(x.pos.x, x.pos.y))
    )
    hits: list[BuildingHit] = []
    for f in index(m).candidates(poly):
        prism = prism_of(f, eff)
        if prism is None or not f.geom.intersects(poly):
            continue
        iv = _clip(prism[0], prism[1], zlo, zhi)
        if iv is not None and iv[1] > iv[0] + EPS:
            hits.append(BuildingHit(feature=f.id, z_from=iv[0], z_to=iv[1]))
    return QueryResult(
        entities=tuple(ents), features=tuple(h.feature for h in hits), buildings=tuple(hits)
    )


def _sweep_cone(
    m: MapData, eff: dict[str, float | None], bodies: Sequence[Body], s: SweepShape
) -> QueryResult:
    o, t = _need_pt(s.origin, "origin"), _need_pt(s.toward, "toward")
    length, angle = _need(s.length, "length"), _need(s.angle, "angle")
    if angle >= 90:
        raise ValidationFailed("spatial.bad_shape", param="angle")
    d = (t.x - o.x, t.y - o.y, t.z - o.z)
    n = math.sqrt(sum(c * c for c in d))
    if n < EPS:
        raise ValidationFailed("spatial.no_direction")
    d = (d[0] / n, d[1] / n, d[2] / n)
    cos_a = math.cos(math.radians(angle))

    def inside(p: Point) -> bool:
        v = (p.x - o.x, p.y - o.y, p.z - o.z)
        along = v[0] * d[0] + v[1] * d[1] + v[2] * d[2]
        if along < -EPS or along > length + EPS:
            return False
        vn = math.sqrt(sum(c * c for c in v))
        return vn < EPS or along / vn >= cos_a - EPS

    ents = sorted(x.id for x in bodies if inside(x.pos))
    # 底面圆上取点，和顶点一起求平面投影的凸包
    r = length * math.tan(math.radians(angle))
    up = (0.0, 0.0, 1.0) if abs(d[2]) < 0.9 else (1.0, 0.0, 0.0)
    u = (d[1] * up[2] - d[2] * up[1], d[2] * up[0] - d[0] * up[2], d[0] * up[1] - d[1] * up[0])
    un = math.sqrt(sum(c * c for c in u))
    u = (u[0] / un, u[1] / un, u[2] / un)
    w = (d[1] * u[2] - d[2] * u[1], d[2] * u[0] - d[0] * u[2], d[0] * u[1] - d[1] * u[0])
    base = [(o.x + d[0] * length, o.y + d[1] * length, o.z + d[2] * length)]
    pts3 = [(o.x, o.y, o.z)]
    for k in range(32):
        th = 2 * math.pi * k / 32
        c, sn = math.cos(th) * r, math.sin(th) * r
        pts3.append(
            (
                base[0][0] + u[0] * c + w[0] * sn,
                base[0][1] + u[1] * c + w[1] * sn,
                base[0][2] + u[2] * c + w[2] * sn,
            )
        )
    hull = MultiPoint([(p[0], p[1]) for p in pts3]).convex_hull
    zlo, zhi = min(p[2] for p in pts3), max(p[2] for p in pts3)
    hits: list[BuildingHit] = []
    for f in index(m).candidates(hull):
        prism = prism_of(f, eff)
        if prism is None or not f.geom.intersects(hull):
            continue
        # 简化：用整个锥体的高度范围与建筑的高度区间求交
        iv = _clip(prism[0], prism[1], zlo, zhi)
        if iv is not None and iv[1] > iv[0] + EPS:
            hits.append(BuildingHit(feature=f.id, z_from=iv[0], z_to=iv[1]))
    return QueryResult(
        entities=tuple(ents), features=tuple(h.feature for h in hits), buildings=tuple(hits)
    )


def sweep(
    m: MapData, changes: Sequence[MapChange], bodies: Sequence[Body], shape: SweepShape
) -> QueryResult:
    eff = effective(changes)
    if shape.kind == "sphere":
        return within(
            m, changes, bodies, _need_pt(shape.center, "center"), _need(shape.radius, "radius")
        )
    if shape.kind == "capsule":
        return _sweep_capsule(m, eff, bodies, shape)
    if shape.kind == "box":
        return _sweep_box(m, eff, bodies, shape)
    return _sweep_cone(m, eff, bodies, shape)


# ---------------- 视线与感知 ----------------


def line_of_sight(m: MapData, changes: Sequence[MapChange], a: Point, b: Point) -> LosResult:
    """两点之间的视线被哪些楼挡住。"""
    eff = effective(changes)
    idx = index(m)
    blockers: list[str] = []
    flat = math.hypot(b.x - a.x, b.y - a.y) <= EPS
    if flat:
        p = P2(a.x, a.y)
        zlo, zhi = min(a.z, b.z), max(a.z, b.z)
        for f in idx.candidates(p):
            prism = prism_of(f, eff)
            if prism and f.geom.covers(p) and zhi >= prism[0] - EPS and zlo < prism[1] - EPS:
                blockers.append(f.id)
        return LosResult(visible=not blockers, blockers=tuple(sorted(blockers)))
    seg = LineString([(a.x, a.y), (b.x, b.y)])
    for f in idx.candidates(seg):
        prism = prism_of(f, eff)
        if prism is None:
            continue
        for piece in _pieces(seg.intersection(f.geom)):
            zs = [
                a.z + (b.z - a.z) * seg.project(P2(x, y), normalized=True) for x, y in piece.coords
            ]
            # 楼底闭、楼顶开：地面上的视线会被楼挡住，正好贴着楼顶的视线不算被挡
            if max(zs) >= prism[0] - EPS and min(zs) < prism[1] - EPS:
                blockers.append(f.id)
                break
    return LosResult(visible=not blockers, blockers=tuple(sorted(blockers)))


def visible_now(
    m: MapData,
    changes: Sequence[MapChange],
    a: Point,
    a_inside: str | None,
    b: Point,
    b_inside: str | None,
) -> bool:
    """a 看不看得见 b（不管距离）。见 sees。"""
    return sees(m, changes, a, a_inside, b, b_inside, math.inf)


def sees(
    m: MapData,
    changes: Sequence[MapChange],
    a: Point,
    a_inside: str | None,
    b: Point,
    b_inside: str | None,
    reach: float,
) -> bool:
    """a 看不看得见 b：同一栋楼里只看是不是同一层（高差小于 SAME_FLOOR），不建室内几何；否则看视线
    （楼里楼外之间隔着墙，看不见）。距离不超过 reach。
    a 站在楼顶上：楼顶上任何一点能看到就算（人可以走到楼边往下看），见 eyes；b 还是按他站的位置。"""
    if a_inside is not None and a_inside == b_inside:
        return abs(a.z - b.z) < SAME_FLOOR and dist3(a, b) <= reach + EPS
    return any(
        dist3(e, b) <= reach + EPS and line_of_sight(m, changes, e, b).visible
        for e in eyes(m, changes, a, a_inside, b.z, b.z)
    )


# 站在楼顶上算的高差（米）：离楼顶这么近以内
ROOF_TOL = 0.5
# 楼顶上取的看的位置：沿楼边每隔这么多米一个（最少、最多几个），楼顶中间按格子再取几个
ROOF_EDGE_STEP = 6.0
ROOF_EDGE_MIN = 8
ROOF_EDGE_MAX = 24
ROOF_INNER_MAX = 9
# 楼边的点放在轮廓外面这么一点：从那里往外看，视线不会擦进自己站的楼
ROOF_EDGE_OUT = 0.05


def roof_under(
    m: MapData, changes: Sequence[MapChange], p: Point, inside: str | None = None
) -> str | None:
    """p 站在哪栋楼的楼顶上（平面在轮廓里、高度离楼顶不到 ROOF_TOL）；不在楼顶是 None。
    inside 给了就只看那一栋（站在楼顶的人也可能记成在这栋楼里）。"""
    eff = effective(changes)
    idx = index(m)
    here = P2(p.x, p.y)
    feats = (
        [idx.by_id[inside]] if inside is not None and inside in idx.by_id else idx.candidates(here)
    )
    for f in feats:
        prism = prism_of(f, eff)
        if prism is not None and abs(p.z - prism[1]) <= ROOF_TOL and f.geom.covers(here):
            return f.id
    return None


_EYES: dict[tuple[str, str, float, float], tuple[tuple[Point, ...], tuple[Point, ...]]] = {}


def roof_points(m: MapData, building: str, z: float) -> tuple[tuple[Point, ...], tuple[Point, ...]]:
    """楼顶上取的看的位置（高 z）：(楼边的，楼顶中间的)。楼边的沿轮廓均匀取（放在轮廓外一点点），
    中间的按格子取几个。楼顶的视野是这些点各自视野的并集（站在楼顶的人可以走到任何一处）。"""
    f = index(m).by_id.get(building)
    if f is None or not isinstance(f.geom, Polygon):
        return (), ()
    key = (m.id, building, round(z, 2), float(len(m.features)))
    with _LOCK:
        hit = _EYES.get(key)
    if hit is not None:
        return hit
    poly = f.geom
    ring = poly.exterior
    length = ring.length
    n = min(ROOF_EDGE_MAX, max(ROOF_EDGE_MIN, math.ceil(length / ROOF_EDGE_STEP)))
    out: list[Point] = []
    for k in range(n):
        d = length * k / n
        q = ring.interpolate(d)
        a, b = ring.interpolate(d - 0.5), ring.interpolate(d + 0.5)
        tx, ty = b.x - a.x, b.y - a.y
        norm = math.hypot(tx, ty) or 1.0
        nx, ny = -ty / norm, tx / norm
        for sgn in (1.0, -1.0):
            x, y = q.x + sgn * nx * ROOF_EDGE_OUT, q.y + sgn * ny * ROOF_EDGE_OUT
            if not poly.covers(P2(x, y)):
                out.append(Point(x=x, y=y, z=z))
                break
    minx, miny, maxx, maxy = poly.bounds
    side = max(math.sqrt(poly.area / ROOF_INNER_MAX), 1.0)
    inner: list[Point] = []
    y = miny + side / 2
    while y < maxy:
        x = minx + side / 2
        while x < maxx:
            if poly.covers(P2(x, y)):
                inner.append(Point(x=x, y=y, z=z))
            x += side
        y += side
    rp = poly.representative_point()
    got = (tuple(out), tuple(inner[:ROOF_INNER_MAX] or [Point(x=rp.x, y=rp.y, z=z)]))
    with _LOCK:
        if len(_EYES) > 256:
            _EYES.clear()
        _EYES[key] = got
    return got


def eyes(
    m: MapData,
    changes: Sequence[MapChange],
    p: Point,
    inside: str | None,
    lo: float = -math.inf,
    hi: float = math.inf,
) -> tuple[Point, ...]:
    """看高度在 [lo, hi] 之间的东西时从哪些位置看：一般就是 p 自己；站在楼顶上是楼顶上取的位置
    （roof_points）。楼顶中间的位置往下看都被楼顶挡住，只用来看高过楼顶的；楼顶以下只有楼边的位置看得到；
    高过楼顶的从哪儿看都差不多，楼边的每三个用一个。视野、感知判定、持续时间的判断都按这个规则。"""
    roof = roof_under(m, changes, p, inside)
    if roof is None:
        return (p,)
    edge, inner = roof_points(m, roof, p.z)
    out: list[Point] = []
    if lo <= p.z:
        out += edge
    if hi > p.z:
        out += [e for k, e in enumerate(edge) if k % 3 == 0 and lo > p.z] + list(inner)
    return tuple(out)


def perceivable(
    m: MapData, changes: Sequence[MapChange], observer: Body, bodies: Sequence[Body]
) -> list[str]:
    """视觉：距离不超过“观察者的视觉半径 × 对方的匿踪系数”、看得见（sees，站在楼顶上按整个楼顶算）、
    对方没有隐形。观察者视觉半径 <= 0、对方匿踪系数 <= 0 或隐形时直接看不见，不代进距离计算。"""
    out: list[str] = []
    if observer.sight_radius <= 0:
        return out
    for b in bodies:
        if b.id == observer.id or b.concealment <= 0 or b.invisible:
            continue
        reach = observer.sight_radius * b.concealment
        if sees(m, changes, observer.pos, observer.inside, b.pos, b.inside, reach):
            out.append(b.id)
    return sorted(out)


def locate(m: MapData, name: str | None = None, point: Point | None = None) -> list[str]:
    idx = index(m)
    if name is not None:
        key = name.strip().casefold()
        exact = [f.id for f in idx.feats if f.name and f.name.casefold() == key]
        if exact:
            return sorted(exact)
        return sorted(f.id for f in idx.feats if key and f.name and key in f.name.casefold())
    if point is not None:
        p = P2(point.x, point.y)
        hit = [f.id for f in idx.candidates(p.buffer(5.0)) if f.geom.distance(p) <= 5.0]
        inside = [fid for fid in hit if idx.by_id[fid].geom.covers(p)]
        return sorted(inside or hit)
    return []


_BEARINGS = ("E", "NE", "N", "NW", "W", "SW", "S", "SE")


def bearing(dx: float, dy: float) -> str:
    """从参照点看过去的方向（八个方位，y 朝北）。"""
    k = round(math.degrees(math.atan2(dy, dx)) / 45.0) % 8
    return _BEARINGS[k]


def survey(
    m: MapData,
    changes: Sequence[MapChange],
    center: Point | None,
    radius: float | None,
    origin: Point | None,
) -> list[MapRow]:
    """看地图：范围里（center + radius；不给是整张地图）的地物各是什么、多大、离 origin 多远、在哪个方向。
    整栋毁掉的楼不列；部分毁掉的按剩下的高度。"""
    idx = index(m)
    eff = effective(changes)
    src = {f.id: f for f in m.features}
    c2 = P2(center.x, center.y) if center is not None else None
    area = c2.buffer(radius) if c2 is not None and radius is not None else None
    o = P2(origin.x, origin.y) if origin is not None else None
    rows: list[MapRow] = []
    for f in idx.candidates(area) if area is not None else idx.feats:
        if c2 is not None and radius is not None and f.geom.distance(c2) > radius + EPS:
            continue
        top = 0.0
        if f.kind == "building":
            prism = prism_of(f, eff)
            if prism is None:
                continue
            top = prism[1]
        dist: float | None = None
        way = ""
        if o is not None:
            dist = float(f.geom.distance(o))
            if dist > EPS:
                tip = f.geom.centroid if f.kind != "road" else f.geom.interpolate(f.geom.project(o))
                way = bearing(tip.x - o.x, tip.y - o.y)
        rows.append(
            MapRow(
                id=f.id,
                kind=src[f.id].kind,
                name=f.name,
                type=src[f.id].type,
                area=round(float(f.geom.area), 0) if isinstance(f.geom, Polygon) else 0.0,
                height=round(top, 1),
                distance=None if dist is None else round(dist, 0),
                bearing=way,
            )
        )
    return rows


def in_bounds(m: MapData, p: Point) -> bool:
    minx, miny, maxx, maxy = m.bounds
    return minx - EPS <= p.x <= maxx + EPS and miny - EPS <= p.y <= maxy + EPS


def inside_feature(m: MapData, feature_id: str, p: Point) -> bool:
    f = index(m).by_id.get(feature_id)
    return f is not None and isinstance(f.geom, Polygon) and f.geom.buffer(EPS).covers(P2(p.x, p.y))


def feature_within(
    m: MapData, changes: Sequence[MapChange], feature_id: str, center: Point, radius: float
) -> bool:
    f = index(m).by_id.get(feature_id)
    if f is None:
        return False
    d_xy = f.geom.distance(P2(center.x, center.y))
    lo, hi = (f.min_h, f.h) if f.kind == "building" else (0.0, 0.0)
    return math.hypot(d_xy, _interval_dist(center.z, lo, hi)) <= radius + EPS


# ---------------- 飞行用 ----------------


def tallest_between(m: MapData, changes: Sequence[MapChange], a: Point, b: Point) -> float:
    """平面上 a 到 b 的直线经过的建筑里最高的顶（米）；没有是 0。"""
    eff = effective(changes)
    if math.hypot(b.x - a.x, b.y - a.y) <= EPS:
        geom: BaseGeometry = P2(a.x, a.y)
    else:
        geom = LineString([(a.x, a.y), (b.x, b.y)])
    top = 0.0
    for f in index(m).candidates(geom):
        prism = prism_of(f, eff)
        if prism is not None and f.geom.intersects(geom):
            top = max(top, prism[1])
    return top


def outside_point(
    m: MapData, feature_id: str, p: Point, margin: float = 1.5
) -> tuple[float, float]:
    """所有楼外离 p 最近的一点（轮廓外 margin 米）：从楼里走出来起飞、或者落在楼外再走进去。
    连在一起的楼合起来算（不然会落进隔壁那栋）；天井、中庭这种楼围起来的露天也算楼外。"""
    idx = index(m)
    here = P2(p.x, p.y)
    polys = [
        f.geom
        for f in idx.candidates(here.buffer(OUTSIDE_SEARCH))
        if f.kind == "building" and isinstance(f.geom, Polygon) and f.h > f.min_h
    ]
    own = idx.by_id.get(feature_id)
    if own is not None and isinstance(own.geom, Polygon):
        polys.append(own.geom)
    if not polys:
        return (p.x, p.y)
    block = unary_union(polys)
    part = next((q for q in getattr(block, "geoms", [block]) if q.covers(here)), None)
    if part is None:
        return (p.x, p.y)  # 本来就在楼外
    edge = part.boundary
    foot = edge.interpolate(edge.project(here))
    dx, dy = foot.x - p.x, foot.y - p.y
    d = math.hypot(dx, dy)
    if d <= EPS:  # 正好在墙上：从这一片楼的中心往外
        c = part.centroid
        dx, dy = foot.x - c.x, foot.y - c.y
        d = max(math.hypot(dx, dy), EPS)
    out = (foot.x + dx / d * margin, foot.y + dy / d * margin)
    for k in (2, 4, 8, 16):  # 凹进去的角：再往外推
        if not block.covers(P2(*out)):
            break
        out = (foot.x + dx / d * margin * k, foot.y + dy / d * margin * k)
    return out


def building_at(
    m: MapData, changes: Sequence[MapChange], p: Point, roof_tol: float = 0.5
) -> str | None:
    """p 在哪栋楼里（平面在轮廓里、高度在楼底和楼顶之间，站在楼顶不算）；不在楼里是 None。"""
    eff = effective(changes)
    here = P2(p.x, p.y)
    for f in index(m).candidates(here):
        prism = prism_of(f, eff)
        if (
            prism is not None
            and f.geom.covers(here)
            and prism[0] - EPS <= p.z < prism[1] - roof_tol
        ):
            return f.id
    return None


def flight_blockers(m: MapData, changes: Sequence[MapChange], pts: Sequence[Point]) -> list[str]:
    """一条飞行折线（升空、平飞、降落）撞到的建筑：逐段按视线的算法查（楼底闭、楼顶开：贴着楼顶飞不算撞）。"""
    hit: set[str] = set()
    for a, b in itertools.pairwise(pts):
        hit |= set(line_of_sight(m, changes, a, b).blockers)
    return sorted(hit)


# 视野的射线数：每条射线管 360/VIEW_RAYS 度的一个扇形
VIEW_RAYS = 360
# 视野按高度切层：楼多的低处另外按这些高度（米，离地）切细，看得清楼的遮挡
VIEW_LEVELS = (0, 3, 6, 10, 15, 20, 30, 45, 60, 80)
# 球按角度均匀切：从球心往上、往下各切这么多层（每层 90/VIEW_ARC 度），轮廓贴着球面，越靠近顶越薄
VIEW_ARC = 36

type Ring = tuple[tuple[float, float], ...]
type Area = tuple[tuple[Ring, ...], ...]  # 几块多边形，每块是外圈和洞

# 一个线性条件 c0 + c1 * u >= k（ge）或 < k；u = 1 / t
type _Cond = tuple[float, float, float, bool]


def _solve(lo: float, hi: float, conds: Sequence[_Cond]) -> tuple[float, float] | None:
    """u 在 [lo, hi] 里满足全部线性条件的那一段；没有是 None。"""
    for c0, c1, k, ge in conds:
        if abs(c1) <= EPS:
            ok = c0 >= k - EPS if ge else c0 < k - EPS
            if not ok:
                return None
            continue
        root = (k - c0) / c1
        if ge == (c1 > 0):
            lo = max(lo, root)
        else:
            hi = min(hi, root)
    return (lo, hi) if hi > lo + EPS else None


def _blocked(
    a: float, b: float, base: float, top: float, z0: float, h: float
) -> list[tuple[float, float]]:
    """视线从高 z0 的观察者射向射线上 t 米外、高 h 的一点；一栋楼占射线的 [a, b] 段、高度区间 [base, top]。
    返回被这栋楼挡住的 t 的区间（和 line_of_sight 同样的规则：楼底闭、楼顶开）。

    视线高度 z(s) = z0 + (h - z0) s / t 随 s 单调，所以在楼那一段上的最高、最低点就是两端：
    目标在楼外（t > b）时是 s = a、s = b 两处，目标在楼的轮廓里（a < t <= b）时是 s = a 和目标本身。
    记 u = 1 / t，两端的高度都是 u 的一次式，“最高处 >= 楼底、最低处 < 楼顶”就是 u 的一段区间。"""
    d = h - z0
    out: list[tuple[float, float]] = []
    ua = math.inf if a <= EPS else 1.0 / a
    ub = 1.0 / b
    za = (z0, d * a)  # s = a 处的高度 = z0 + d a u
    zb = (z0, d * b)
    if d < 0:  # 视线往下：s 越大越低
        inner: list[_Cond] = [(*za, base, True), (h, 0.0, top, False)]
        outer: list[_Cond] = [(*za, base, True), (*zb, top, False)]
    elif d > 0:  # 往上
        inner = [(h, 0.0, base, True), (*za, top, False)]
        outer = [(*zb, base, True), (*za, top, False)]
    else:  # 水平
        inner = outer = [(z0, 0.0, base, True), (z0, 0.0, top, False)]
    for lo, hi, conds in ((ub, ua, inner), (0.0, ub, outer)):
        got = _solve(lo, hi, conds)
        if got is not None:
            u1, u2 = got
            out.append((1.0 / u2 if u2 < math.inf else 0.0, 1.0 / u1 if u1 > EPS else math.inf))
    return out


def _slabs(z0: float, radius: float) -> list[tuple[float, float]]:
    """球（球心高 z0）在地面以上的部分切成的层：按球面角度均匀切，低处再按 VIEW_LEVELS 切细。
    太近的分界（不到半径的 0.2%，至少 0.2 米）合并。"""
    lo, hi = max(0.0, z0 - radius), z0 + radius
    cuts = {lo, hi}
    cuts.update(float(x) for x in VIEW_LEVELS if lo < x < hi)
    for k in range(-VIEW_ARC + 1, VIEW_ARC):
        h = z0 + radius * math.sin(math.radians(90.0 * k / VIEW_ARC))
        if lo < h < hi:
            cuts.add(h)
    gap = max(0.2, radius * 0.002)
    merged: list[float] = []
    for c in sorted(cuts):
        if merged and c - merged[-1] < gap:
            if c == hi:
                merged[-1] = hi
            continue
        merged.append(c)
    return list(itertools.pairwise(merged))


def viewshed(
    m: MapData,
    changes: Sequence[MapChange],
    observer: Point,
    inside: str | None,
    radius: float,
    rays: int = VIEW_RAYS,
) -> tuple[ViewSlab, ...]:
    """视觉看得到的空间：和 sees 同样的规则，按高度切成一层层（ViewSlab）。每层取中间的高度，
    从看的位置向四周射 rays 条射线，每条射线上去掉被楼挡住的段，相邻射线之间拼成扇形；
    离看的位置不超过 radius（球在这一高度截出的圆）。站在楼顶上是楼顶上各个位置（eyes）的视野合起来。
    在楼里（不在楼顶）只看得到这栋楼里同一层（高差小于 SAME_FLOOR）：这一层的楼的轮廓。"""
    if radius <= 0:
        return ()
    eff = effective(changes)
    idx = index(m)
    here = P2(observer.x, observer.y)
    if inside is not None:
        f = idx.by_id.get(inside)
        prism = prism_of(f, eff) if f is not None else None
        if f is not None and prism is not None and observer.z < prism[1] - ROOF_TOL:
            lo = max(prism[0], observer.z - SAME_FLOOR, 0.0)
            hi = min(prism[1], observer.z + SAME_FLOOR)
            area = _area(f.geom.intersection(here.buffer(radius, quad_segs=32)))
            return (ViewSlab(base=lo, top=hi, polygons=area),) if area and hi > lo else ()
    pts = eyes(m, changes, observer, inside)  # 全部看的位置（选哪些看哪一层按 eyes 的规则）
    many = len(pts) > 1
    region = MultiPoint([(e.x, e.y) for e in pts]).convex_hull.buffer(radius, quad_segs=32)
    near = [(f, pr) for f in idx.candidates(region) if (pr := prism_of(f, eff)) is not None]
    tree = STRtree([f.geom for f, _ in near]) if near else None
    slabs = _slabs(observer.z, radius)
    layers: list[list[BaseGeometry]] = [[] for _ in slabs]
    # 每一层按中间的高度选看的位置（和 sees 同一个规则）
    use = [
        {(e.x, e.y) for e in eyes(m, changes, observer, inside, (lo + hi) / 2, (lo + hi) / 2)}
        for lo, hi in slabs
    ]
    for e in pts:
        wanted = [(e.x, e.y) in u for u in use]
        if not any(wanted):
            continue
        got = _eye_layers(e, radius, slabs, near, tree, rays // 2 if many else rays, wanted)
        for k, g in enumerate(got):
            layers[k] += g
    out: list[ViewSlab] = []
    for (lo, hi), parts in zip(slabs, layers, strict=True):
        if not parts:
            continue
        # 带网格精度合并：几百个共顶点的细长三角形直接合并，GEOS 偶尔会算丢一块
        g = parts[0] if len(parts) == 1 else union_all(parts, grid_size=0.01)
        area = _area(g.simplify(0.3))
        if area:
            out.append(ViewSlab(base=lo, top=hi, polygons=area))
    return tuple(out)


def _eye_layers(
    eye: Point,
    radius: float,
    slabs: Sequence[tuple[float, float]],
    near: Sequence[tuple[_Feat, tuple[float, float]]],
    tree: STRtree | None,
    rays: int,
    wanted: Sequence[bool],
) -> list[list[BaseGeometry]]:
    """从一个位置看，每一层看得到的范围（几块多边形，还没合并）；wanted 是哪几层要算。
    每条射线从这个位置起看得到的第一段连成一个星形多边形，后面零散看得到的段是一块块扇形。"""
    here = P2(eye.x, eye.y)
    step = 2 * math.pi / rays
    # 扇形的边：相邻两个扇形共用同一组数，合并时严丝合缝
    edges = [(math.cos((k - 0.5) * step), math.sin((k - 0.5) * step)) for k in range(rays + 1)]
    # 每条射线穿过的楼：[a, b] 段和高度区间（各层共用）
    crossings: list[list[tuple[float, float, float, float]]] = []
    for i in range(rays):
        ang = i * step
        end = (eye.x + radius * math.cos(ang), eye.y + radius * math.sin(ang))
        ray = LineString([(eye.x, eye.y), end])
        hits: list[tuple[float, float, float, float]] = []
        for j in tree.query(ray) if tree is not None else ():
            f, (base, top) = near[int(j)]
            for piece in _pieces(ray.intersection(f.geom)):
                ts = [ray.project(P2(x, y)) for x, y in piece.coords]
                hits.append((min(ts), max(ts), base, top))
        crossings.append(hits)
    out: list[list[BaseGeometry]] = []
    for (lo, hi), want in zip(slabs, wanted, strict=True):
        h = (lo + hi) / 2
        reach = math.sqrt(max(0.0, radius * radius - (h - eye.z) ** 2))
        if reach <= EPS or not want:
            out.append([])
            continue
        star: list[tuple[float, float]] = []
        pieces: list[BaseGeometry] = []
        open_all = True  # 这一层哪条射线都没被挡：直接是圆
        for i, hits in enumerate(crossings):
            blocked = sorted(
                iv for a, b, base, top in hits for iv in _blocked(a, b, base, top, eye.z, h)
            )
            t = 0.0
            runs: list[tuple[float, float]] = []
            for b0, b1 in blocked:
                if b0 > t + EPS:
                    runs.append((t, min(b0, reach)))
                t = max(t, b1)
                if t >= reach:
                    break
            if t < reach - EPS:
                runs.append((t, reach))
            if runs != [(0.0, reach)]:
                open_all = False
            (c0, s0), (c1, s1) = edges[i], edges[i + 1]
            # 星形：这条射线从起点看得到多远（一出发就被挡是 0，用一点点代替，免得多边形退化）
            first = runs[0][1] if runs and runs[0][0] <= EPS else 0.0
            r = max(first, 0.01)
            star += [(eye.x + r * c0, eye.y + r * s0), (eye.x + r * c1, eye.y + r * s1)]
            for t0, t1 in runs:
                if t0 <= EPS or t1 - t0 <= EPS:
                    continue
                pieces.append(
                    Polygon(
                        [
                            (eye.x + t0 * c0, eye.y + t0 * s0),
                            (eye.x + t1 * c0, eye.y + t1 * s0),
                            (eye.x + t1 * c1, eye.y + t1 * s1),
                            (eye.x + t0 * c1, eye.y + t0 * s1),
                        ]
                    )
                )
        if open_all:
            out.append([here.buffer(reach, quad_segs=32)])
            continue
        shape = Polygon(star)
        out.append([shape if shape.is_valid else make_valid(shape), *pieces])
    return out


def _area(g: BaseGeometry) -> Area:
    """几块多边形：坐标对齐到 5 厘米的网格（对齐之后仍是合法的多边形，不会自相交）。"""
    g = set_precision(make_valid(g), 0.05)
    out: list[tuple[Ring, ...]] = []
    for poly in getattr(g, "geoms", [g]):
        if not isinstance(poly, Polygon) or poly.is_empty:
            continue
        rings = [poly.exterior, *poly.interiors]
        out.append(tuple(tuple((float(x), float(y)) for x, y in r.coords) for r in rings))
    return tuple(out)
