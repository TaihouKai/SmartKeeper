"""空间查询的实现。建筑由一个或几个部件组成，每个部件是一个柱体（平面轮廓 × 底高到顶高）：
先在平面上求交，再比较高度区间。不需要完整的 3D 引擎。挡视线、撞飞行、站在楼顶上都按部件算；
“这是哪栋楼”（名字、在不在楼里、地图上列出来）按整栋。"""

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
    EYE_HEIGHT,
    Body,
    BuildingHit,
    BuildingPart,
    LosResult,
    MapChange,
    MapData,
    MapRow,
    Point,
    QueryResult,
    RoofTriangle,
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
    h: float  # 顶高；斜顶（plane）时是这一块的最高处
    # 斜屋顶的一个三角面：顶面 z = c + gx·x + gy·y；None 是平顶（高 h）
    plane: tuple[float, float, float] | None = None


# 建筑的一块实体（部件，或斜屋顶的一个三角面），给同一个包里的别的文件用
Solid = _Feat


def _plane_of(tri: RoofTriangle) -> tuple[float, float, float] | None:
    """过三个点的平面 z = c + gx·x + gy·y；三点共线（平面上退化）是 None。"""
    (x1, y1, z1), (x2, y2, z2), (x3, y3, z3) = tri
    det = (x2 - x1) * (y3 - y1) - (x3 - x1) * (y2 - y1)
    if abs(det) < 1e-9:
        return None
    gx = ((z2 - z1) * (y3 - y1) - (z3 - z1) * (y2 - y1)) / det
    gy = ((x2 - x1) * (z3 - z1) - (x3 - x1) * (z2 - z1)) / det
    return (z1 - gx * x1 - gy * y1, gx, gy)


def _roof_solids(fid: str, kind: str, name: str, part: BuildingPart) -> list[_Feat]:
    """部件的实体：平顶是一整块；斜屋顶是每个三角面一块（底是部件的底，顶是三角面所在的平面）。"""
    if not part.roof:
        return [
            _Feat(
                fid,
                kind,
                name,
                Polygon(part.polygon[0], part.polygon[1:]),
                part.min_height,
                part.height,
            )
        ]
    out: list[_Feat] = []
    for tri in part.roof:
        plane = _plane_of(tri)
        if plane is None:
            continue
        out.append(
            _Feat(
                fid,
                kind,
                name,
                Polygon([(v[0], v[1]) for v in tri]),
                part.min_height,
                max(v[2] for v in tri),
                plane if abs(plane[1]) + abs(plane[2]) > 1e-12 else None,
            )
        )
    return out


class _Index:
    """地物（按整栋）和建筑的实体部件（solids：id 是所属的楼，几何和高度是这个部件的）各一棵树。
    没有部件的楼，它的实体就是它自己。"""

    def __init__(self, m: MapData) -> None:
        feats: list[_Feat] = []
        solids: list[_Feat] = []
        for f in m.features:
            if f.polygon is not None:
                g: BaseGeometry = Polygon(f.polygon[0], f.polygon[1:])
            elif f.line is not None:
                g = LineString(f.line)
            else:
                assert f.point is not None
                g = P2(f.point)
            feat = _Feat(f.id, f.kind, f.name, g, f.min_height, f.height)
            feats.append(feat)
            if f.kind == "building" and f.parts:
                for part in f.parts:
                    solids += _roof_solids(f.id, f.kind, f.name, part)
            elif f.kind == "building":
                solids.append(feat)
        self.feats = feats
        self.by_id = {f.id: f for f in feats}
        self.tree = STRtree([f.geom for f in feats])
        self.solids = solids
        self.solid_tree = STRtree([sd.geom for sd in solids])
        self.solids_of: dict[str, list[_Feat]] = {}
        for sd in solids:
            self.solids_of.setdefault(sd.id, []).append(sd)

    def candidates(self, g: BaseGeometry) -> Iterable[_Feat]:
        for i in self.tree.query(g):
            yield self.feats[int(i)]

    def solids_near(self, g: BaseGeometry) -> Iterable[_Feat]:
        """平面上和 g 的外接框挨着的建筑部件。"""
        for i in self.solid_tree.query(g):
            yield self.solids[int(i)]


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
    """建筑（或建筑的一个部件）的有效高度区间 [底高, 顶高]；不是建筑或已全毁时返回 None。
    楼被毁掉某个高度以上（MapChange.above_z）时，每个部件都截到这个高度。"""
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


def top_at(f: _Feat, eff: dict[str, float | None], x: float, y: float) -> float | None:
    """这一块在 (x, y) 处的顶高（斜顶按平面算，被毁的截到剩下的高度）；整栋没了、或顶不高过底是 None。"""
    top = f.plane[0] + f.plane[1] * x + f.plane[2] * y if f.plane is not None else f.h
    if f.id in eff:
        cut = eff[f.id]
        if cut is None:
            return None
        top = min(top, cut)
    return top if top > f.min_h + EPS else None


def _cut(f: _Feat, eff: dict[str, float | None]) -> float | None:
    """这一块被截到的高度（没被毁是 None）。"""
    c = eff.get(f.id)
    return c if f.id in eff and c is not None else None


def slope_deg(f: _Feat) -> float:
    """这一块顶面的坡度（度）：平顶是 0。"""
    if f.plane is None:
        return 0.0
    return math.degrees(math.atan(math.hypot(f.plane[1], f.plane[2])))


def _merge(hits: Sequence[BuildingHit]) -> list[BuildingHit]:
    """同一栋楼几个部件的命中合成一条（高度取并起来的范围），按楼排好。"""
    by: dict[str, tuple[float, float]] = {}
    for h in hits:
        lo, hi = by.get(h.feature, (h.z_from, h.z_to))
        by[h.feature] = (min(lo, h.z_from), max(hi, h.z_to))
    return [BuildingHit(feature=k, z_from=v[0], z_to=v[1]) for k, v in sorted(by.items())]


def _hits(ents: Sequence[str], hits: Sequence[BuildingHit]) -> QueryResult:
    merged = _merge(hits)
    return QueryResult(
        entities=tuple(ents), features=tuple(h.feature for h in merged), buildings=tuple(merged)
    )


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
    feats: set[str] = set()
    hits: list[BuildingHit] = []
    region = c2.buffer(radius)
    for f in idx.candidates(region):
        if f.kind != "building" and math.hypot(f.geom.distance(c2), center.z) <= radius + EPS:
            feats.add(f.id)
    for f in idx.solids_near(region):
        prism = prism_of(f, eff)
        if prism is None:
            continue
        d_xy = f.geom.distance(c2)
        if math.hypot(d_xy, _interval_dist(center.z, *prism)) <= radius + EPS:
            feats.add(f.id)
            span = math.sqrt(max(radius * radius - d_xy * d_xy, 0.0))
            iv = _clip(prism[0], prism[1], center.z - span, center.z + span)
            if iv is not None:
                hits.append(BuildingHit(feature=f.id, z_from=iv[0], z_to=iv[1]))
    return QueryResult(
        entities=tuple(ents), features=tuple(sorted(feats)), buildings=tuple(_merge(hits))
    )


# ---------------- sweep ----------------


def _axis_dist(p: Point, a: Point, b: Point) -> float | None:
    """p 到轴线 a→b 的距离；p 在 a 之前或 b 之后（圆柱两头的平面以外）是 None。a、b 重合时是到 a 的距离。"""
    ab = (b.x - a.x, b.y - a.y, b.z - a.z)
    ap = (p.x - a.x, p.y - a.y, p.z - a.z)
    ll = ab[0] ** 2 + ab[1] ** 2 + ab[2] ** 2
    if ll == 0:
        return dist3(p, a)
    t = (ap[0] * ab[0] + ap[1] * ab[1] + ap[2] * ab[2]) / ll
    if t < -EPS or t > 1 + EPS:
        return None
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
    ents = sorted(
        x.id for x in bodies if (d := _axis_dist(x.pos, a, b)) is not None and d <= r + EPS
    )
    idx = index(m)
    seg2 = LineString([(a.x, a.y), (b.x, b.y)]) if math.hypot(b.x - a.x, b.y - a.y) > EPS else None
    # 地面上的投影：两头是平的（不往 a 之前、b 之后多出半圆）
    footprint = seg2.buffer(r, cap_style="flat") if seg2 is not None else P2(a.x, a.y).buffer(r)
    hits: list[BuildingHit] = []
    for f in idx.solids_near(footprint):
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
    return _hits(ents, hits)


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
    for f in index(m).solids_near(poly):
        prism = prism_of(f, eff)
        if prism is None or not f.geom.intersects(poly):
            continue
        iv = _clip(prism[0], prism[1], zlo, zhi)
        if iv is not None and iv[1] > iv[0] + EPS:
            hits.append(BuildingHit(feature=f.id, z_from=iv[0], z_to=iv[1]))
    return _hits(ents, hits)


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
    for f in index(m).solids_near(hull):
        prism = prism_of(f, eff)
        if prism is None or not f.geom.intersects(hull):
            continue
        # 简化：用整个锥体的高度范围与建筑的高度区间求交
        iv = _clip(prism[0], prism[1], zlo, zhi)
        if iv is not None and iv[1] > iv[0] + EPS:
            hits.append(BuildingHit(feature=f.id, z_from=iv[0], z_to=iv[1]))
    return _hits(ents, hits)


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
    blockers: set[str] = set()
    flat = math.hypot(b.x - a.x, b.y - a.y) <= EPS
    if flat:
        p = P2(a.x, a.y)
        zlo, zhi = min(a.z, b.z), max(a.z, b.z)
        for f in idx.solids_near(p):
            prism = prism_of(f, eff)
            if prism and f.geom.covers(p) and zhi >= prism[0] - EPS and zlo < prism[1] - EPS:
                blockers.add(f.id)
        return LosResult(visible=not blockers, blockers=tuple(sorted(blockers)))
    seg = LineString([(a.x, a.y), (b.x, b.y)])
    for f in idx.solids_near(seg):
        prism = prism_of(f, eff)
        if prism is None or f.id in blockers:
            continue
        if f.plane is not None:
            if _plane_blocks(f, prism[0], _cut(f, eff), seg, a, b):
                blockers.add(f.id)
            continue
        for piece in _pieces(seg.intersection(f.geom)):
            zs = [
                a.z + (b.z - a.z) * seg.project(P2(x, y), normalized=True) for x, y in piece.coords
            ]
            # 楼底闭、楼顶开：地面上的视线会被楼挡住，正好贴着楼顶的视线不算被挡
            if max(zs) >= prism[0] - EPS and min(zs) < prism[1] - EPS:
                blockers.add(f.id)
                break
    return LosResult(visible=not blockers, blockers=tuple(sorted(blockers)))


def _plane_blocks(
    f: _Feat, base: float, cut: float | None, seg: LineString, a: Point, b: Point
) -> bool:
    """斜顶的一块挡不挡 a→b 的视线：线段在这一块平面范围里的某处，高度 >= 底、< 顶面（还要 < 截掉的高度）。
    线段的高度和顶面沿线段都是一次函数，用线性条件求解。"""
    assert f.plane is not None
    c, gx, gy = f.plane
    for piece in _pieces(seg.intersection(f.geom)):
        ts = [seg.project(P2(x, y), normalized=True) for x, y in piece.coords]
        t0, t1 = min(ts), max(ts)
        dz = b.z - a.z
        # 顶面沿线段：p(t) = c + gx·(ax + t·dx) + gy·(ay + t·dy)
        p0 = c + gx * a.x + gy * a.y
        p1 = gx * (b.x - a.x) + gy * (b.y - a.y)
        conds: list[_Cond] = [(a.z, dz, base, True), (a.z - p0, dz - p1, 0.0, False)]
        if cut is not None:
            conds.append((a.z, dz, cut, False))
        if _solve(t0, t1, conds) is not None:
            return True
    return False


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
    """a 看不看得见 b（两人的位置都是脚底）：同一栋楼里只看是不是同一层（高差小于 SAME_FLOOR），不建室内几何；
    否则看两人眼睛（eye）之间的视线（楼里楼外之间隔着墙，看不见）。距离不超过 reach。
    站在楼顶上和别处一样：站在楼边看得到楼下，站在楼顶中间往下看被楼顶挡住。"""
    if a_inside is not None and a_inside == b_inside:
        return abs(a.z - b.z) < SAME_FLOOR and dist3(a, b) <= reach + EPS
    return dist3(a, b) <= reach + EPS and line_of_sight(m, changes, eye(a), eye(b)).visible


# 站在楼顶上算的高差（米）：离楼顶这么近以内
ROOF_TOL = 0.5


def _column(
    idx: _Index, eff: dict[str, float | None], x: float, y: float
) -> list[tuple[float, float, str]]:
    """(x, y) 这一点上方叠着的建筑部件：(底高, 这一点的顶高, 楼)，按顶高从高到低。"""
    return [(c[0], c[1], c[2]) for c in _column_solids(idx, eff, x, y)]


def _column_solids(
    idx: _Index, eff: dict[str, float | None], x: float, y: float
) -> list[tuple[float, float, str, _Feat]]:
    here = P2(x, y)
    out: list[tuple[float, float, str, _Feat]] = []
    for f in idx.solids_near(here):
        if f.kind != "building" or not f.geom.covers(here):
            continue
        top = top_at(f, eff, x, y)
        if top is not None:
            out.append((f.min_h, top, f.id, f))
    return sorted(out, key=lambda c: (-c[1], c[2]))


def _inside_solid(col: Sequence[tuple[float, float, str]], z: float, roof_tol: float) -> str | None:
    """高度 z 在这一列的哪个部件里面（楼底闭；离顶不到 roof_tol 算站在顶上，不算里面）。"""
    for base, top, fid in col:
        if base - EPS <= z < top - roof_tol:
            return fid
    return None


def roof_under(
    m: MapData, changes: Sequence[MapChange], p: Point, inside: str | None = None
) -> str | None:
    """p 站在哪栋楼的楼顶上：平面在某个部件的轮廓里、高度离这个部件的顶不到 ROOF_TOL，而且不在别的部件里面
    （裙楼顶上压着塔楼的那一块是塔楼里面）；不在楼顶是 None。
    inside 给了就只认那一栋（站在楼顶的人也可能记成在这栋楼里）。"""
    col = _column(index(m), effective(changes), p.x, p.y)
    if _inside_solid(col, p.z, ROOF_TOL) is not None:
        return None
    for _, top, fid in col:
        if abs(p.z - top) <= ROOF_TOL and (inside is None or fid == inside):
            return fid
    return None


def surface_below(
    m: MapData, changes: Sequence[MapChange], x: float, y: float
) -> tuple[float, str | None]:
    """(x, y) 正下方落脚的地方：最高的那个部件的顶（被毁的按剩下的高度）和所属的楼；没有楼是地面 (0, None)。"""
    col = _column(index(m), effective(changes), x, y)
    return (col[0][1], col[0][2]) if col else (0.0, None)


def eye(p: Point) -> Point:
    """站在 p 的人的眼睛（看别人、被别人看都按这一点）。"""
    return Point(x=p.x, y=p.y, z=p.z + EYE_HEIGHT)


def perceivable(
    m: MapData, changes: Sequence[MapChange], observer: Body, bodies: Sequence[Body]
) -> list[str]:
    """视觉：距离不超过“观察者的视觉半径 × 对方的匿踪系数”、看得见（sees）、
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
            tops = [pr[1] for sd in idx.solids_of.get(f.id, []) if (pr := prism_of(sd, eff))]
            if not tops:
                continue
            top = max(tops)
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
    c2 = P2(center.x, center.y)
    if f.kind != "building":
        return math.hypot(f.geom.distance(c2), center.z) <= radius + EPS
    return any(
        math.hypot(sd.geom.distance(c2), _interval_dist(center.z, sd.min_h, sd.h)) <= radius + EPS
        for sd in index(m).solids_of.get(feature_id, [])
    )


# ---------------- 飞行用 ----------------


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
    """p 在哪栋楼里（在某个部件里面：平面在轮廓里、高度在底和顶之间，站在顶上不算）；不在楼里是 None。"""
    return _inside_solid(_column(index(m), effective(changes), p.x, p.y), p.z, roof_tol)


def building_spot(
    m: MapData, changes: Sequence[MapChange], feature_id: str, z: float | None, roof: bool = False
) -> Point:
    """楼里高度 z（不给是地面）的一个代表点；roof 是最高那块楼顶上的一点。
    z 正好是某块楼顶在那里的高度时站在那块楼顶上（例如裙楼的楼顶）；否则在高度跨过 z 的部件里面。
    代表点依次试每一块轮廓的中心、轮廓第一个点和其余各点连线的中点，取第一个落在这一块里、
    不在别的部件里面（或顶上不被别的部件压着）的。"""
    idx = index(m)
    eff = effective(changes)
    f = idx.by_id.get(feature_id)
    if f is None:
        raise ValidationFailed("space.no_point_inside", id=feature_id)
    spots: list[tuple[_Feat, float, float, float]] = []  # (块, x, y, 那里的顶高)
    for sd in idx.solids_of.get(feature_id, []):
        assert isinstance(sd.geom, Polygon)
        ring = list(sd.geom.exterior.coords)[:-1]
        cands = [(sum(q[0] for q in ring) / len(ring), sum(q[1] for q in ring) / len(ring))]
        cands += [((ring[0][0] + q[0]) / 2, (ring[0][1] + q[1]) / 2) for q in ring[1:]]
        for x, y in cands:
            top = top_at(sd, eff, x, y)
            if top is not None and sd.geom.covers(P2(x, y)) and f.geom.covers(P2(x, y)):
                spots.append((sd, x, y, top))
    if not spots:
        raise ValidationFailed("space.no_point_inside", id=feature_id)
    if roof:
        best = max(spots, key=lambda q: q[3])
        z = best[3]
    h = 0.0 if z is None else z
    found = False
    for sd, x, y, top in sorted(spots, key=lambda q: abs(q[3] - h) > EPS):
        if not (sd.min_h - EPS <= h <= top + EPS):
            continue
        found = True
        col = _column(idx, eff, x, y)
        ok = (
            _inside_solid(col, h, ROOF_TOL) is None
            if abs(top - h) <= EPS
            else _inside_solid(col, h, 0.0) == feature_id
        )
        if ok:
            return Point(x=x, y=y, z=h)
    if not found:
        raise ValidationFailed("space.height_outside_building", id=feature_id)
    raise ValidationFailed("space.no_point_inside", id=feature_id)


def footing(m: MapData, changes: Sequence[MapChange], p: Point) -> tuple[str, float] | None:
    """站在楼顶上时：哪栋楼、脚下那块顶面的坡度（度）；不在楼顶上是 None。"""
    idx = index(m)
    col = _column_solids(idx, effective(changes), p.x, p.y)
    if _inside_solid([(c[0], c[1], c[2]) for c in col], p.z, ROOF_TOL) is not None:
        return None
    for _, top, fid, sd in col:
        if abs(p.z - top) <= ROOF_TOL:
            return fid, slope_deg(sd)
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


def _blocked_plane(
    a: float,
    b: float,
    base: float,
    pq: tuple[float, float],
    cut: float | None,
    z0: float,
    h: float,
) -> list[tuple[float, float]]:
    """和 _blocked 一样，但这一块的顶是斜的：顶面沿射线是 p + q·s，被毁时还要低于 cut。
    对固定的 t，“挡住”是 s 在 [a, min(b, t)] 里满足几个一次不等式（和 line_of_sight 用同一个判断）；
    这个结论只会在有限几个 t 处改变（某个条件的边界正好落在区间端点上、两个边界相交、区间端点换了），
    把这些 t 排好，相邻两个之间在中点判一次。"""
    p, q = pq
    e = h - z0

    def blocked(t: float) -> bool:
        if t <= a + EPS:
            return False
        k = e / t
        conds: list[_Cond] = [(z0, k, base, True), (z0 - p, k - q, 0.0, False)]
        if cut is not None:
            conds.append((z0, k, cut, False))
        return _solve(a, min(b, t), conds) is not None

    cands = {a, b}
    levels = [base] + ([cut] if cut is not None else [])
    for sc in (a, b):
        for lev in [*levels, p + q * sc]:
            if abs(lev - z0) > EPS and abs(e) > EPS:
                cands.add(e * sc / (lev - z0))
    if abs(q) > EPS:
        for lev in levels:
            ss = (lev - p) / q
            if abs(lev - z0) > EPS and abs(e) > EPS:
                cands.add(e * ss / (lev - z0))
        cands.add((h - p) / q)  # 目标在这一块里面时：目标正好在顶面上
    ts = sorted(t for t in cands if t > EPS)
    if not ts:
        return []
    bounds = [0.0, *ts, ts[-1] * 2 + 1.0]
    out: list[tuple[float, float]] = []
    for t0, t1 in itertools.pairwise(bounds):
        if t1 - t0 <= EPS or not blocked((t0 + t1) / 2):
            continue
        end = math.inf if t1 == bounds[-1] else t1
        if out and abs(out[-1][1] - t0) <= EPS:
            out[-1] = (out[-1][0], end)
        else:
            out.append((t0, end))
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
    离看的位置不超过 radius（球在这一高度截出的圆）。高度是被看的人脚底的高度，视线和 sees 一样连两人的眼睛。
    在楼里（不在楼顶）只看得到这栋楼里同一层（高差小于 SAME_FLOOR）：这一层的楼的轮廓。"""
    if radius <= 0:
        return ()
    eff = effective(changes)
    idx = index(m)
    here = P2(observer.x, observer.y)
    if inside is not None:
        col = _column(idx, eff, observer.x, observer.y)
        if _inside_solid(col, observer.z, ROOF_TOL) == inside:
            # 楼里：这一层（这栋楼在这个高度上的那些部件的轮廓）
            spans = [
                (sd.geom, pr) for sd in idx.solids_of.get(inside, []) if (pr := prism_of(sd, eff))
            ]
            floor = [g for g, pr in spans if pr[0] - EPS <= observer.z < pr[1]]
            lo = max(min(pr[0] for _, pr in spans), observer.z - SAME_FLOOR, 0.0)
            hi = min(max(pr[1] for _, pr in spans), observer.z + SAME_FLOOR)
            area = _area(unary_union(floor).intersection(here.buffer(radius, quad_segs=32)))
            return (ViewSlab(base=lo, top=hi, polygons=area),) if area and hi > lo else ()
    region = here.buffer(radius, quad_segs=32)
    near = [
        (f, (pr[0], pr[1], _cut(f, eff)))
        for f in idx.solids_near(region)
        if (pr := prism_of(f, eff)) is not None
    ]
    tree = STRtree([f.geom for f, _ in near]) if near else None
    slabs = _slabs(observer.z, radius)
    layers = _eye_layers(observer, radius, slabs, near, tree, rays)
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
    at: Point,
    radius: float,
    slabs: Sequence[tuple[float, float]],
    near: Sequence[tuple[_Feat, tuple[float, float, float | None]]],
    tree: STRtree | None,
    rays: int,
) -> list[list[BaseGeometry]]:
    """站在 at 的人看，每一层看得到的范围（几块多边形，还没合并）：视线从他的眼睛连到这一层的人的眼睛。
    每条射线从这个位置起看得到的第一段连成一个星形多边形，后面零散看得到的段是一块块扇形。"""
    here = P2(at.x, at.y)
    step = 2 * math.pi / rays
    # 扇形的边：相邻两个扇形共用同一组数，合并时严丝合缝
    edges = [(math.cos((k - 0.5) * step), math.sin((k - 0.5) * step)) for k in range(rays + 1)]
    # 每条射线穿过的楼：[a, b] 段、底高、顶高（平顶）或顶面沿射线 p + q·s 和截掉的高度（斜顶），各层共用
    crossings: list[
        list[tuple[float, float, float, float, tuple[float, float] | None, float | None]]
    ] = []
    for i in range(rays):
        ang = i * step
        ca, sa = math.cos(ang), math.sin(ang)
        end = (at.x + radius * ca, at.y + radius * sa)
        ray = LineString([(at.x, at.y), end])
        hits: list[tuple[float, float, float, float, tuple[float, float] | None, float | None]] = []
        for j in tree.query(ray) if tree is not None else ():
            f, (base, top, cut) = near[int(j)]
            pq = None
            if f.plane is not None:
                c, gx, gy = f.plane
                pq = (c + gx * at.x + gy * at.y, gx * ca + gy * sa)
            for piece in _pieces(ray.intersection(f.geom)):
                ts = [ray.project(P2(x, y)) for x, y in piece.coords]
                hits.append((min(ts), max(ts), base, top, pq, cut))
        crossings.append(hits)
    out: list[list[BaseGeometry]] = []
    for lo, hi in slabs:
        h = (lo + hi) / 2
        reach = math.sqrt(max(0.0, radius * radius - (h - at.z) ** 2))
        if reach <= EPS:
            out.append([])
            continue
        star: list[tuple[float, float]] = []
        pieces: list[BaseGeometry] = []
        open_all = True  # 这一层哪条射线都没被挡：直接是圆
        for i, hits in enumerate(crossings):
            blocked = sorted(
                iv
                for a, b, base, top, pq, cut in hits
                for iv in (
                    _blocked(a, b, base, top, at.z + EYE_HEIGHT, h + EYE_HEIGHT)
                    if pq is None
                    else _blocked_plane(a, b, base, pq, cut, at.z + EYE_HEIGHT, h + EYE_HEIGHT)
                )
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
            star += [(at.x + r * c0, at.y + r * s0), (at.x + r * c1, at.y + r * s1)]
            for t0, t1 in runs:
                if t0 <= EPS or t1 - t0 <= EPS:
                    continue
                pieces.append(
                    Polygon(
                        [
                            (at.x + t0 * c0, at.y + t0 * s0),
                            (at.x + t1 * c0, at.y + t1 * s0),
                            (at.x + t1 * c1, at.y + t1 * s1),
                            (at.x + t0 * c1, at.y + t0 * s1),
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
