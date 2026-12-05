"""本轮途中谁在什么时候察觉到了谁：按各人的路线在连续时间上精确算，不取样。分视觉、气息两个通道。

- 轨迹：有进行中行动的按行动的路线（timeline.track_of），没有的原地不动。
- 视觉：空间模块的 seen_spans（距离不超过“视觉半径 × 对方的匿踪系数”，有视线，同一栋楼里要同一层）；
  观察者视觉半径 <= 0、对方匿踪系数 <= 0 或隐形时这个通道不成立。隐匿不影响视觉。
- 气息：空间模块的 near_spans（距离不超过“气息半径 × 对方的气息系数”，不看墙）；任何一个因子 <= 0 不成立。
  对方在隐匿（规则书的 stealth）、而这个观察者还没发现他时，察觉不到；stealth 可以和距离有关、解不出来，
  所以只在两个时刻判断：刚进范围的那一刻、离得最近的那一刻，前者不隐匿就从头算，后者不隐匿就从最近那一刻算。
- 途中补掷侦查（search_chances）：两人里有人在动、目标在隐匿、观察者还没发现他时，取本轮气息范围里的全局最近点；
  目标本轮中途才进范围，或者最近点比本轮开始时更近，才补掷一次（原地挪一步换不来额外的掷骰；轨迹分几段都一样）。
  成功了就从最近点那一刻起察觉得到（found），不追溯到进范围的时刻。
- 同一个玩家的角色之间不算（玩家本来就知道自己的角色在哪）；死了的 NPC 不当观察者。
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass

from smartkeeper.contracts import Activity, Location, Point, Track
from smartkeeper.engine.space import Space
from smartkeeper.engine.timeline import track_of

SIGHT = "sight"
PRESENCE = "presence"


@dataclass(frozen=True, slots=True)
class Span:
    """observer 从 start 到 end（游戏内秒，可以带小数）通过 channel 察觉得到 target。"""

    observer: str
    target: str
    start: float
    end: float
    channel: str


@dataclass(frozen=True, slots=True)
class ChargeSeen:
    """observer 在 at 时刻（游戏内秒）察觉到 source 正在为行动里的那一步（item，技能 entry）蓄力：
    那一刻 observer 感知得到 source（channel 是感知通道），而 source 正在施放、还没放出去。"""

    observer: str
    source: str
    item: str
    entry: str
    at: float
    channel: str


@dataclass(frozen=True, slots=True)
class SearchChance:
    """途中补掷侦查的机会：在 at 时刻（本轮气息范围里离得最近的那一刻）、相距 distance 米、难度 need。"""

    observer: str
    target: str
    at: float
    distance: float
    need: float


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


def distance_at(a: Track, b: Track, t: float) -> float:
    return _dist(_pos(a, t), _pos(b, t))


def closest(a: Track, b: Track, lo: float, hi: float) -> float:
    """lo 到 hi 之间两人离得最近的时刻（每一小段里相对运动是匀速直线，最近点是二次函数的顶点）。"""
    cuts = sorted({lo, hi, *(t for t in (*a.times, *b.times) if lo < t < hi)})
    best_t, best_d = lo, distance_at(a, b, lo)
    for t0, t1 in itertools.pairwise(cuts):
        p0, q0 = _pos(a, t0), _pos(b, t0)
        p1, q1 = _pos(a, t1), _pos(b, t1)
        d0 = (q0.x - p0.x, q0.y - p0.y, q0.z - p0.z)
        d1 = (q1.x - p1.x, q1.y - p1.y, q1.z - p1.z)
        w = (d1[0] - d0[0], d1[1] - d0[1], d1[2] - d0[2])
        ww = w[0] ** 2 + w[1] ** 2 + w[2] ** 2
        g = (
            0.0
            if ww < 1e-12
            else max(0.0, min(1.0, -(d0[0] * w[0] + d0[1] * w[1] + d0[2] * w[2]) / ww))
        )
        for h in (g, 1.0):
            t = t0 + (t1 - t0) * h
            d = math.dist((0, 0, 0), (d0[0] + w[0] * h, d0[1] + w[1] * h, d0[2] + w[2] * h))
            if d < best_d - 1e-9:
                best_t, best_d = t, d
    return best_t


def _pairs(
    space: Space, trs: Mapping[str, Track], dead: Callable[[str], bool]
) -> Iterator[tuple[str, str]]:
    for o in sorted(trs):
        if (dead(o) and o not in space.owner) or space.bodies.get(o) is None:
            continue
        for x in sorted(trs):
            if x == o or space.bodies.get(x) is None:
                continue
            if o in space.owner and space.owner.get(x) == space.owner[o]:
                continue
            yield o, x


def _presence_radius(space: Space, o: str, x: str) -> float:
    obs, tgt = space.bodies[o], space.bodies[x]
    if obs.presence_radius <= 0 or tgt.presence <= 0:
        return 0.0
    return obs.presence_radius * tgt.presence


def _sight_radius(space: Space, o: str, x: str) -> float:
    obs, tgt = space.bodies[o], space.bodies[x]
    if obs.sight_radius <= 0 or tgt.concealment <= 0 or tgt.invisible:
        return 0.0
    return obs.sight_radius * tgt.concealment


def perceived_spans(
    space: Space,
    trs: Mapping[str, Track],
    dead: Callable[[str], bool],
    moving: set[str],
    found: Mapping[tuple[str, str], float] | None = None,
) -> list[Span]:
    """所有观察者对所有对象、每个通道的察觉时间段。两个都不动的一对看本轮开始时（space）就够了。
    found：途中补掷侦查成功的（观察者, 目标）-> 发现的时刻，气息从那一刻起算。"""
    found = found or {}
    out: list[Span] = []
    for o, x in _pairs(space, trs, dead):
        a, b = trs[o], trs[x]
        lo_t, hi_t = max(a.times[0], b.times[0]), min(a.times[-1], b.times[-1])
        static = o not in moving and x not in moving
        r = _sight_radius(space, o, x)
        if r > 0:
            if static:
                if x in space.sees(o):
                    out.append(Span(o, x, lo_t, hi_t, SIGHT))
            else:
                for lo, hi in space.spatial.seen_spans(space.map, space.changes, a, b, r):
                    out.append(Span(o, x, lo, hi, SIGHT))
        r = _presence_radius(space, o, x)
        if r <= 0:
            continue
        if static:
            if x in space.senses(o):
                out.append(Span(o, x, lo_t, hi_t, PRESENCE))
            continue
        t_found = found.get((o, x))
        for lo, hi in space.spatial.near_spans(a, b, r):
            start = _unhidden_from(space, o, x, a, b, lo, hi)
            if t_found is not None and lo - 1e-6 <= t_found <= hi + 1e-6:
                start = t_found if start is None else min(start, t_found)
            if start is not None:
                out.append(Span(o, x, start, hi, PRESENCE))
    return out


def _unhidden_from(
    space: Space, o: str, x: str, a: Track, b: Track, lo: float, hi: float
) -> float | None:
    if o in space.detected.get(x, set()):
        return lo
    for t in (lo, closest(a, b, lo, hi)):
        if space.hiding_at(x, o, distance_at(a, b, t)) <= 0:
            return t
    return None


def search_chances(
    space: Space,
    trs: Mapping[str, Track],
    dead: Callable[[str], bool],
    moving: set[str],
    now: float,
) -> list[SearchChance]:
    """途中补掷侦查的机会，按时刻先后排。每对（观察者, 目标）每轮最多一次。"""
    out: list[SearchChance] = []
    for o, x in _pairs(space, trs, dead):
        if (o not in moving and x not in moving) or o in space.detected.get(x, set()):
            continue  # 都没动（每轮开始时掷过了）或者已经发现了
        r = _presence_radius(space, o, x)
        if r <= 0:
            continue
        a, b = trs[o], trs[x]
        spans = space.spatial.near_spans(a, b, r)
        if not spans:
            continue
        # 本轮气息范围里的全局最近点（不是每段各取一个）
        best_t, best_d = spans[0][0], math.inf
        for lo, hi in spans:
            t = closest(a, b, lo, hi)
            d = distance_at(a, b, t)
            if d < best_d - 1e-9:
                best_t, best_d = t, d
        need = space.hiding_at(x, o, best_d)
        if need <= 0:
            continue  # 那一刻没在隐匿：不用掷，perceived_spans 已经算进去了
        if spans[0][0] <= now + 1e-6 and best_d >= distance_at(a, b, now) - 1e-6:
            continue  # 开始时就在范围里、本轮没有更近：开始时那次掷骰就是全部
        out.append(SearchChance(o, x, best_t, best_d, need))
    out.sort(key=lambda c: (c.at, c.observer, c.target))
    return out
