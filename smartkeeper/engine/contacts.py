"""本轮途中谁在什么时候察觉到了谁：按各人的路线在连续时间上精确算，不取样。

- 轨迹：有进行中行动的按行动的路线（timeline.track_of），没有的原地不动。
- 看得到：空间模块的 seen_spans（距离不超过“观察者的感知半径 × 对方的匿踪系数”，并且有视线或在同一栋楼里）。
- 隐匿：看得到的时间段里，隐匿者没被这个观察者发现过、而且规则书的 stealth 公式算出来还在隐匿，就察觉不到。
  stealth 可以和距离有关、不是方程能解的，所以只在两个时刻判断：刚看得到的那一刻、离得最近的那一刻；
  前者不隐匿就从头算察觉到，否则后者不隐匿就从离得最近的那一刻算起，都隐匿就察觉不到。
- 同一个玩家的角色之间不算（玩家本来就知道自己的角色在哪）；死了的 NPC 不当观察者。
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from smartkeeper.contracts import Activity, Location, Point, Track
from smartkeeper.engine.space import Space
from smartkeeper.engine.timeline import track_of


@dataclass(frozen=True, slots=True)
class Span:
    """observer 从 start 到 end（游戏内秒，可以带小数）察觉得到 target。"""

    observer: str
    target: str
    start: float
    end: float


def tracks(space: Space, acts: Mapping[str, Activity], now: float, end: float) -> dict[str, Track]:
    out: dict[str, Track] = {}
    for eid, body in space.bodies.items():
        here = Location(pos=body.pos, inside=body.inside)
        tr = track_of(acts.get(eid), here, now, end)
        if tr is not None:
            out[eid] = tr
    return out


def _pos(tr: Track, t: float) -> Point:
    ts, ps = tr.times, tr.points
    if t <= ts[0]:
        return ps[0]
    for i in range(len(ts) - 1):
        if t <= ts[i + 1]:
            span = ts[i + 1] - ts[i]
            f = 0.0 if span <= 0 else (t - ts[i]) / span
            a, b = ps[i], ps[i + 1]
            return Point(x=a.x + (b.x - a.x) * f, y=a.y + (b.y - a.y) * f, z=a.z + (b.z - a.z) * f)
    return ps[-1]


def _dist(a: Point, b: Point) -> float:
    return math.dist((a.x, a.y, a.z), (b.x, b.y, b.z))


def closest(a: Track, b: Track, lo: float, hi: float) -> float:
    """lo 到 hi 之间两人离得最近的时刻（每一小段里相对运动是匀速直线，最近点是二次函数的顶点）。"""
    cuts = sorted({lo, hi, *(t for t in (*a.times, *b.times) if lo < t < hi)})
    best_t, best_d = lo, _dist(_pos(a, lo), _pos(b, lo))
    for t0, t1 in itertools.pairwise(cuts):
        p0, q0 = _pos(a, t0), _pos(b, t0)
        p1, q1 = _pos(a, t1), _pos(b, t1)
        d0 = (q0.x - p0.x, q0.y - p0.y, q0.z - p0.z)
        d1 = (q1.x - p1.x, q1.y - p1.y, q1.z - p1.z)
        w = (d1[0] - d0[0], d1[1] - d0[1], d1[2] - d0[2])
        ww = w[0] ** 2 + w[1] ** 2 + w[2] ** 2
        f = (
            0.0
            if ww < 1e-12
            else max(0.0, min(1.0, -(d0[0] * w[0] + d0[1] * w[1] + d0[2] * w[2]) / ww))
        )
        for g in (f, 1.0):
            t = t0 + (t1 - t0) * g
            d = math.dist((0, 0, 0), (d0[0] + w[0] * g, d0[1] + w[1] * g, d0[2] + w[2] * g))
            if d < best_d - 1e-9:
                best_t, best_d = t, d
    return best_t


def perceived_spans(
    space: Space,
    trs: Mapping[str, Track],
    dead: Callable[[str], bool],
    moving: set[str],
) -> list[Span]:
    """所有观察者对所有对象的察觉时间段。两个都不动的一对看本轮开始时（space）就够了，不再算。"""
    out: list[Span] = []
    for o in sorted(trs):
        if dead(o) and o not in space.owner:
            continue
        obs = space.bodies.get(o)
        if obs is None:
            continue
        for x in sorted(trs):
            if x == o:
                continue
            if o in space.owner and space.owner.get(x) == space.owner[o]:
                continue
            tgt = space.bodies.get(x)
            if tgt is None:
                continue
            a, b = trs[o], trs[x]
            lo_t, hi_t = max(a.times[0], b.times[0]), min(a.times[-1], b.times[-1])
            if o not in moving and x not in moving:
                if x in space.perceived_by(o):
                    out.append(Span(o, x, lo_t, hi_t))
                continue
            radius = obs.perception_radius * tgt.concealment
            for lo, hi in space.spatial.seen_spans(space.map, space.changes, a, b, radius):
                start = _unhidden_from(space, o, x, a, b, lo, hi)
                if start is not None:
                    out.append(Span(o, x, start, hi))
    return out


def _unhidden_from(
    space: Space, o: str, x: str, a: Track, b: Track, lo: float, hi: float
) -> float | None:
    if o in space.detected.get(x, set()):
        return lo
    for t in (lo, closest(a, b, lo, hi)):
        if space.hiding_at(x, o, _dist(_pos(a, t), _pos(b, t))) <= 0:
            return t
    return None
