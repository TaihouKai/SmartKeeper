"""连续时间：移动耗时、进行中的行动、某一时刻的位置、回合的结束时刻。全是确定性的纯计算。

- 一次移动是一段：从上一个停靠点到下一个。有一头在空中（脚下没东西）、而且会飞：直线飞过去，撞到楼就
  （近似）最短地绕开或翻过去，按 fly_speed。两头都踩在实处（地面、楼里、楼顶）：走路，下楼、沿地面路线
  （直线不穿楼就走直线，否则沿道路网的最短路）、上楼，按 move_speed（会飞的也一样）。
- 一个角色的计划是一串这样的段，每到一个停靠点都可以做别的事（同一个角色的条目按顺序衔接）。
- 路线存成一条折线（Step.path 是中间的拐点），途中任何时刻的位置都按折线的长度均匀插值。
- 速度单位是米/分钟，时间单位是秒，耗时向上取整到整秒。
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import cast

from pydantic import JsonValue

from smartkeeper.contracts import (
    ActionItem,
    Activity,
    Location,
    Point,
    Step,
    Track,
    ValidationFailed,
)
from smartkeeper.engine.space import Space, point_of
from smartkeeper.engine.vehicles import mobility


def _obj(v: JsonValue) -> dict[str, JsonValue]:
    return cast(dict[str, JsonValue], v) if isinstance(v, dict) else {}


def fly_ceiling(space: Space, entity_id: str) -> float:
    """此刻主动飞行能到的最高高度（米，相对地面）：在开交通工具时是那辆的飞行高度，
    否则是推导值 fly_altitude（enable_fly 的条目、技能脚本把它抬高）。0 是不能飞。"""
    ride = mobility(space, entity_id)
    if ride is not None:
        return ride[2]
    try:
        return max(0.0, space.derived(entity_id, "fly_altitude"))
    except ValidationFailed:
        return 0.0


def can_fly(space: Space, entity_id: str) -> bool:
    return fly_ceiling(space, entity_id) > 0


# 规则包没定义时的默认：能走上去的最大坡度（度）、能一步迈上去的坎（米）
WALK_SLOPE = 45.0
STEP_HEIGHT = 0.5


def walk_limits(space: Space, entity_id: str) -> tuple[float, float]:
    """这个角色能走的最大坡度（度）和能迈过的坎（米）：推导值 walk_slope、step_height（规则包定，技能可以改），
    规则包没有就是 45 度、0.5 米。"""
    out: list[float] = []
    for name, default in (("walk_slope", WALK_SLOPE), ("step_height", STEP_HEIGHT)):
        try:
            out.append(space.derived(entity_id, name))
        except ValidationFailed:
            out.append(default)
    return out[0], out[1]


@dataclass(frozen=True, slots=True)
class Route:
    """一次移动的路线：中间的拐点（不含起点和终点）、每个拐点在移动时间里的位置（0～1；空的是一路同一个速度、
    按长度均分）、要几秒、是不是飞。"""

    path: tuple[Point, ...]
    fracs: tuple[float, ...]
    seconds: int
    fly: bool


# 在地面上：离地不到这么多米（米）
GROUND_TOL = 0.5
_WALK, _FLY = "walk", "fly"


def _building_of(space: Space, loc: Location) -> str | None:
    """loc 在哪栋楼里或楼顶上；都不是是 None。"""
    m = space.map
    if loc.inside is not None:
        return loc.inside
    return space.spatial.building_at(m, space.changes, loc.pos) or space.spatial.roof_under(
        m, space.changes, loc.pos
    )


def _indoors(space: Space, loc: Location) -> str | None:
    """loc 在哪栋楼里面（站在楼顶上不算）；不在楼里是 None。"""
    m = space.map
    if space.spatial.roof_under(m, space.changes, loc.pos) is not None:
        return None
    if loc.inside is not None:
        return loc.inside
    return space.spatial.building_at(m, space.changes, loc.pos)


def grounded(space: Space, loc: Location) -> bool:
    """脚下有东西：在楼外的地面上、在楼里、或者站在楼顶上。否则是在空中。"""
    return loc.pos.z <= GROUND_TOL or _building_of(space, loc) is not None


def _by_floor(space: Space, z: float, ceiling: float) -> bool:
    """在楼里高度 z 的那一层能不能直接飞进飞出：规则包允许，而且这一层在地面以上、不高过飞行高度上限。"""
    return space.pack.fly_into_floors and 1e-9 < z <= ceiling + 1e-6


def _walk_points(
    space: Space,
    start: Location,
    to: Location,
    limits: tuple[float, float] = (WALK_SLOPE, STEP_HEIGHT),
    roads: bool = True,
) -> list[Point]:
    """走路的中间拐点（不含两头）。同一栋楼的楼顶上走：贴着顶面走过去（不走太陡的面、不迈太高的坎，limits）；
    走不过去、或者一头在楼里：先在原地上下到那一层，再走过去（从楼里走）。
    别的情况：先在原地下到地面（下楼），沿地面路线（roads：沿路走，否则绕开楼走最短的）走到目的地正下方，再上去（上楼）。"""
    a, b = start.pos, to.pos
    flat = math.hypot(b.x - a.x, b.y - a.y) > 1e-9
    here, there = _building_of(space, start), _building_of(space, to)
    pts: list[Point] = []
    m, ch = space.map, space.changes
    if (
        here is not None
        and here == there
        and flat
        and space.spatial.roof_under(m, ch, a) == here
        and space.spatial.roof_under(m, ch, b) == here
    ):
        over = space.spatial.roof_path(m, ch, here, a, b, *limits)
        if over is not None:
            return over
    if here is not None and here == there:
        if abs(b.z - a.z) > 1e-9 and flat:
            pts.append(Point(x=a.x, y=a.y, z=b.z))
        return pts
    if not flat:
        return pts
    if a.z > 1e-9:
        pts.append(Point(x=a.x, y=a.y, z=0.0))
    ga, gb = Point(x=a.x, y=a.y, z=0.0), Point(x=b.x, y=b.y, z=0.0)
    pts += [Point(x=x, y=y, z=0.0) for x, y in space.spatial.route(space.map, ga, gb, roads)]
    if b.z > 1e-9:
        pts.append(gb)
    return pts


def _fly_points(
    space: Space, start: Location, to: Location, ceiling: float
) -> list[tuple[Point, str]]:
    """飞过去的折线（不含起点，含终点）：两点之间直线飞，撞到楼就（近似）最短地绕开或翻过去
    （空间模块的 flight_path），一路不高过上限。
    在楼里出发：规则包允许直接进出楼层（fly_into_floors）时从这一层走到楼外同一高度起飞，否则下楼走到楼外地面再飞；
    目的地在楼里：同样，飞到楼外那一层的高度走进去，或者落在楼外地面、走进去再上楼。"""
    m = space.map
    out: list[tuple[Point, str]] = []
    cur = start.pos
    start_in = _indoors(space, start)
    if start_in is not None:
        ox, oy = space.spatial.outside_point(m, start_in, cur)
        if _by_floor(space, cur.z, ceiling):
            cur = Point(x=ox, y=oy, z=cur.z)
        else:
            if cur.z > 1e-9:
                out.append((Point(x=cur.x, y=cur.y, z=0.0), _WALK))
            cur = Point(x=ox, y=oy, z=0.0)
        out.append((cur, _WALK))
    if cur.z > ceiling + 1e-6:
        raise ValidationFailed("move.fly_start_too_high", z=round(cur.z), ceiling=round(ceiling))
    land, walk_in = to.pos, list[Point]()
    to_in = _indoors(space, to)
    if to_in is not None:
        ox, oy = space.spatial.outside_point(m, to_in, to.pos)
        if _by_floor(space, to.pos.z, ceiling):
            land = Point(x=ox, y=oy, z=to.pos.z)
        else:
            land = Point(x=ox, y=oy, z=0.0)
            walk_in = [Point(x=to.pos.x, y=to.pos.y, z=0.0)] if to.pos.z > 1e-9 else []
    if land.z > ceiling + 1e-6:
        raise ValidationFailed("move.fly_land_too_high", z=round(land.z), ceiling=round(ceiling))
    mid = space.spatial.flight_path(m, space.changes, cur, land, ceiling)
    if mid is None:
        raise ValidationFailed("move.no_flight_route")
    out += [(p, _FLY) for p in [*mid, land]]
    out += [(p, _WALK) for p in walk_in]
    out.append((to.pos, _WALK))
    return out


def plan_route(
    space: Space, entity_id: str, start: Location, to: Location, roads: bool = True
) -> Route:
    """从 start 到 to 的一段路线。会飞、而且有一头在空中（脚下没东西）就飞（见 _fly_points）；
    两头都踩在实处（地面、楼里、楼顶）就走路（见 _walk_points，roads：沿路走），会飞的也一样。"""
    ceiling = fly_ceiling(space, entity_id)
    ride = mobility(space, entity_id)  # 在开交通工具：按那辆的速度
    walk_speed = ride[0] if ride is not None else space.derived(entity_id, "move_speed")
    fly = ceiling > 0 and not (grounded(space, start) and grounded(space, to))
    if fly:
        legs = _fly_points(space, start, to, ceiling)
        fly_speed = ride[1] if ride is not None else space.derived(entity_id, "fly_speed")
    else:
        limits = walk_limits(space, entity_id)
        legs = [(p, _WALK) for p in _walk_points(space, start, to, limits, roads)]
        legs.append((to.pos, _WALK))
        fly_speed = walk_speed
    # 去掉和前一个点重合的点
    pts: list[Point] = [start.pos]
    modes: list[str] = []
    for p, mode in legs:
        if math.dist((p.x, p.y, p.z), (pts[-1].x, pts[-1].y, pts[-1].z)) <= 1e-9:
            continue
        pts.append(p)
        modes.append(mode)
    times: list[float] = []
    for (a, b), mode in zip(itertools.pairwise(pts), modes, strict=True):
        speed = fly_speed if mode == _FLY else walk_speed
        d = math.dist((a.x, a.y, a.z), (b.x, b.y, b.z))
        if d > 1e-9 and speed <= 0:
            raise ValidationFailed("move.cannot_move", entity=entity_id)
        times.append(d / speed * 60 if d > 1e-9 else 0.0)
    total = sum(times)
    path = tuple(pts[1:-1])
    if total <= 1e-9:
        return Route(path, (), 0, fly)
    fracs: tuple[float, ...] = ()
    if fly:
        acc, out = 0.0, list[float]()
        for t in times[:-1]:
            acc += t
            out.append(acc / total)
        fracs = tuple(out)
    return Route(path, fracs, math.ceil(total - 1e-9), fly)


def travel_seconds(
    space: Space, entity_id: str, start: Location, to: Location, roads: bool = True
) -> tuple[int, bool]:
    """从 start 到 to 要几秒，以及是不是飞过去的。roads：走路时沿路走。"""
    r = plan_route(space, entity_id, start, to, roads)
    return r.seconds, r.fly


def polyline_length(pts: Sequence[Point]) -> float:
    return sum(math.dist((a.x, a.y, a.z), (b.x, b.y, b.z)) for a, b in itertools.pairwise(pts))


def arrange(items: Sequence[ActionItem]) -> list[int]:
    """执行顺序（条目的下标）：出发前做的（before）排最前；边走边做的（during）紧跟在这个角色的
    第一段移动后面（没有移动就按原来的位置）；其余按列出的顺序。"""
    before = [k for k, it in enumerate(items) if it.when == "before"]
    rest = [k for k, it in enumerate(items) if it.when != "before"]
    during = [k for k in rest if items[k].when == "during"]
    order = [k for k in rest if k not in during]
    for k in during:
        actor = items[k].actor
        moves = [i for i, x in enumerate(order) if items[x].actor == actor and items[x].destination]
        if moves:
            # 同一个角色的几条边走边做的，按列出的顺序排在这段移动后面
            at = moves[0] + 1
            while (
                at < len(order)
                and items[order[at]].when == "during"
                and items[order[at]].actor == actor
            ):
                at += 1
            order.insert(at, k)
        else:
            order.append(k)
    return before + order


def _effective_act(
    items: Sequence[ActionItem], order: Sequence[int], moves: Sequence[int]
) -> dict[int, int]:
    """每一条实际另外花的动作时间：边走边做的和前面那段移动重叠，只算超出路程的部分。"""
    out: dict[int, int] = {}
    last_move: dict[str, int] = {}
    for k in order:
        it = items[k]
        if it.destination is not None:
            last_move[it.actor] = moves[k]
        if it.when == "during" and it.actor in last_move:
            out[k] = max(0, it.act_seconds - last_move[it.actor])
            last_move[it.actor] = max(0, last_move[it.actor] - it.act_seconds)
        else:
            out[k] = it.act_seconds
    return out


type _Move = tuple[Point | None, int, bool, tuple[Point, ...], tuple[float, ...]]


def _moves(space: Space, items: Sequence[ActionItem]) -> list[_Move]:
    """每一条的起点、移动耗时、飞不飞、路线的拐点（按条目原来的下标）。按执行顺序（arrange）衔接：
    同一实体的下一条从上一条的终点出发。

    一起走的（同一个 group）一起到：到达时刻 = 组里最晚能出发的人（前面还有别的事要做）+ 最慢的路程；
    先能出发的人走得慢一些，同一时刻到。"""
    order = arrange(items)
    alone_at: dict[int, _Move] = {}
    here: dict[str, Location | None] = {}
    for k in order:
        it = items[k]
        if it.actor not in here:
            ent = _obj(space.entities.get(it.actor))
            pos = point_of(ent.get("pos"))
            inside = ent.get("inside")
            here[it.actor] = (
                Location(pos=pos, inside=inside if isinstance(inside, str) else None)
                if pos
                else None
            )
        start = here[it.actor]
        move, fly, path, fracs = 0, False, tuple[Point, ...](), tuple[float, ...]()
        if it.destination is not None and start is not None:
            r = plan_route(space, it.actor, start, it.destination, it.roads)
            move, fly, path, fracs = r.seconds, r.fly, r.path, r.fracs
        if it.destination is not None:
            here[it.actor] = it.destination
        alone_at[k] = (start.pos if start else None, move, fly, path, fracs)
    alone = [alone_at[k] for k in range(len(items))]
    members: dict[str, list[int]] = {}
    for k in order:
        it = items[k]
        if it.group is not None:
            members.setdefault(it.group, []).append(k)
    ready: dict[str, int] = {}  # 每个人前面的事做完的时刻
    moves = [m for _, m, _, _, _ in alone]
    acts = _effective_act(items, order, moves)
    done: set[str] = set()
    for k in order:
        it = items[k]
        g = it.group
        if g is not None and g not in done:
            done.add(g)
            idx = members[g]
            leave = max(ready.get(items[x].actor, 0) for x in idx)
            slowest = max(alone[x][1] for x in idx)
            for x in idx:
                moves[x] = leave + slowest - ready.get(items[x].actor, 0)
            acts = _effective_act(items, order, moves)
        ready[it.actor] = ready.get(it.actor, 0) + moves[k] + acts[k]
    return [
        (start, moves[k], fly, path, fracs) for k, (start, _, fly, path, fracs) in enumerate(alone)
    ]


def schedule(
    items: Sequence[ActionItem], order: Sequence[int], moves: Sequence[int], acts: Mapping[int, int]
) -> tuple[list[int], dict[int, int]]:
    """排先后：同一个角色按 order 依次做；写了 after 的等那几条做完再开始（可以是别的角色的）。
    返回实际的执行顺序和每一条开始前要在原地等几秒。after 指向自己、越界或者绕成圈的不算。"""
    n = len(items)
    pos = {k: i for i, k in enumerate(order)}
    prev: dict[int, int] = {}
    last: dict[str, int] = {}
    for k in order:
        if items[k].actor in last:
            prev[k] = last[items[k].actor]
        last[items[k].actor] = k
    deps: dict[int, list[int]] = {k: [prev[k]] if k in prev else [] for k in order}
    for k in order:
        for j in items[k].after:
            if 0 <= j < n and j != k and not _reaches(deps, j, k):
                deps[k].append(j)
    # 拓扑排序：能开始的里面按原来的顺序先排
    done: list[int] = []
    left = sorted(order, key=lambda k: pos[k])
    while left:
        k = next((x for x in left if all(d in done for d in deps[x])), left[0])
        done.append(k)
        left.remove(k)
    ready: dict[str, int] = {}
    end: dict[int, int] = {}
    waits: dict[int, int] = {}
    for k in done:
        actor = items[k].actor
        start = max([ready.get(actor, 0), *(end[d] for d in deps[k] if d in end)])
        waits[k] = start - ready.get(actor, 0)
        end[k] = start + moves[k] + acts[k]
        ready[actor] = end[k]
    return done, waits


def _reaches(deps: Mapping[int, list[int]], a: int, b: int) -> bool:
    """a 是不是（直接或间接）要等 b：再让 b 等 a 就绕成圈了。"""
    seen: set[int] = set()
    stack = [a]
    while stack:
        x = stack.pop()
        if x == b:
            return True
        if x in seen:
            continue
        seen.add(x)
        stack += deps.get(x, [])
    return False


def plan_items(space: Space, items: Sequence[ActionItem]) -> list[ActionItem]:
    """给每个带目的地的条目算出移动耗时（一起走的取组里最慢的）。"""
    return [
        it.model_copy(update={"move_seconds": move})
        for it, (_, move, _, _, _) in zip(items, _moves(space, items), strict=True)
    ]


def build_activities(
    space: Space, player: str, now: int, items: Sequence[ActionItem]
) -> dict[str, Activity]:
    """把一份确认过的行动声明变成各实体进行中的行动（按执行顺序；边走边做的只算超出路程的时间）。"""
    steps: dict[str, list[Step]] = {}
    order = arrange(items)
    moved = _moves(space, items)
    acts = _effective_act(items, order, [m for _, m, _, _, _ in moved])
    order, waits = schedule(items, order, [m for _, m, _, _, _ in moved], acts)
    for k in order:
        it = items[k]
        start, move, fly, path, fracs = moved[k]
        assert it.id is not None
        targets = tuple(t.id for t in it.targets if t.kind == "entity" and t.id)
        aim = next((t.point for t in it.targets if t.kind == "point" and t.point), None)
        steps.setdefault(it.actor, []).append(
            Step(
                item=it.id,
                targets=targets,
                aim=aim,
                start=start if it.destination is not None else None,
                to=it.destination,
                path=path if it.destination is not None else (),
                path_t=fracs if it.destination is not None else (),
                wait=waits[k],
                move=move,
                act=acts[k],
                fly=fly,
                entry=it.entry,
                params=dict(it.params),
            )
        )
    return {
        eid: Activity(
            player=player,
            start=now,
            end=now + sum(s.wait + s.move + s.act for s in ss),
            steps=tuple(ss),
        )
        for eid, ss in steps.items()
    }


def charging(act: Activity, t: int) -> tuple[str, int] | None:
    """t 时刻正在施放（蓄力）、已经开始还没放出去的那一步：(技能, 已经蓄了几秒)。没有是 None。"""
    at = act.start
    for st in act.steps:
        t0 = at + st.wait + st.move
        at = t0 + st.act
        if st.entry and t0 < t < at:
            return st.entry, t - t0
    return None


def keep_charge(new: Activity, entry: str, done: int) -> Activity:
    """改主意以后接着蓄同一个技能：新行动的第一步就是用它（不等、不移动）时，已经蓄了的 done 秒算进去，
    这一步和整个行动都短这么多（瞄准点、对象照新的）。别的情况原样返回（换了技能、先走开，就要重新蓄）。"""
    first = new.steps[0] if new.steps else None
    if first is None or first.entry != entry or first.wait or first.move or first.to is not None:
        return new
    cut = min(done, first.act)
    if cut <= 0:
        return new
    steps = (first.model_copy(update={"act": first.act - cut}), *new.steps[1:])
    return new.model_copy(update={"steps": steps, "end": new.end - cut})


def total_seconds(space: Space, items: Sequence[ActionItem]) -> int:
    """整份行动做完要多久（各角色里最长的；边走边做的和移动重叠）。"""
    order = arrange(items)
    moved = _moves(space, items)
    acts = _effective_act(items, order, [m for _, m, _, _, _ in moved])
    order, waits = schedule(items, order, [m for _, m, _, _, _ in moved], acts)
    per: dict[str, int] = {}
    for k in order:
        per[items[k].actor] = per.get(items[k].actor, 0) + waits[k] + moved[k][1] + acts[k]
    return max(per.values(), default=0)


def polyline(step: Step) -> list[Point]:
    """这一步移动经过的折线（起点、拐点、终点）。没有存路线的（旧数据）：飞是直线，走路先竖直再水平。"""
    assert step.start is not None and step.to is not None
    a, b = step.start, step.to.pos
    if step.path:
        return [a, *step.path, b]
    if step.fly or abs(b.z - a.z) <= 1e-9 or math.hypot(b.x - a.x, b.y - a.y) <= 1e-9:
        return [a, b]
    return [a, Point(x=a.x, y=a.y, z=b.z), b]


def _lerp(a: Point, b: Point, f: float) -> Point:
    return Point(x=a.x + (b.x - a.x) * f, y=a.y + (b.y - a.y) * f, z=a.z + (b.z - a.z) * f)


def _starts_vertical(pts: Sequence[Point]) -> bool:
    """折线的第一段是不是原地上下（这时还在原来那栋楼里）。"""
    return len(pts) >= 2 and math.hypot(pts[1].x - pts[0].x, pts[1].y - pts[0].y) <= 1e-9


type Waypoint = tuple[float, Location, bool]


def waypoints(act: Activity, here: Location | None) -> list[Waypoint]:
    """行动途中的拐点：(时刻, 位置, 是不是停着)。相邻两点之间匀速直线，位置的 inside 是从这一点到
    下一点那一段所在的建筑。“停着”的点是原地或刚到达：正好在这一刻，就在那里（还在楼里）。"""
    out: list[Waypoint] = []
    clock = float(act.start)
    loc = here
    if loc is not None:
        out.append((clock, loc, True))
    for s in act.steps:
        clock += s.wait  # 在原地等（位置不变，下一段从这里接着算）
        if s.to is not None and s.start is not None:
            pts = polyline(s)
            lens = [0.0]
            for a, b in itertools.pairwise(pts):
                lens.append(lens[-1] + math.dist((a.x, a.y, a.z), (b.x, b.y, b.z)))
            total = lens[-1]
            fracs = (
                [0.0, *s.path_t]
                if s.path_t and len(s.path_t) == len(pts) - 2
                else [lens[k] / total if total > 0 else 0.0 for k in range(len(pts) - 1)]
            )
            for k, pt in enumerate(pts[:-1]):
                t = clock + s.move * fracs[k]
                # 先在原地上下的那一段还在原来的楼里（走楼梯；飞的时候只有往下走出楼才算）；之后在路上
                keep = (
                    loc is not None
                    and k == 0
                    and _starts_vertical(pts)
                    and (not s.fly or pts[1].z < pts[0].z)
                )
                inside = loc.inside if keep and loc is not None else None
                # 最后一段是原地往上（上楼）：已经在目的地那栋楼里
                last = k == len(pts) - 2 and math.hypot(pts[-1].x - pt.x, pts[-1].y - pt.y) <= 1e-9
                if last and s.to.inside is not None:
                    inside = s.to.inside
                out.append((t, Location(pos=pt, inside=inside), False))
            loc = s.to
            out.append((clock + s.move, s.to, True))
        clock += s.move + s.act
    return out


def _at(wps: Sequence[Waypoint], t: float) -> Location | None:
    if not wps or t < wps[0][0]:
        return None
    for wt, loc, still in reversed(wps):
        if wt == t and still:
            return loc
        if wt < t:
            break
    i = max(k for k, (wt, _, _) in enumerate(wps) if wt <= t)
    t0, loc0, _ = wps[i]
    if i + 1 >= len(wps):
        return loc0
    t1, loc1, _ = wps[i + 1]
    f = 0.0 if t1 <= t0 else (t - t0) / (t1 - t0)
    return Location(pos=_lerp(loc0.pos, loc1.pos, f), inside=loc0.inside)


def location_at(act: Activity, t: float, current: Location | None) -> Location | None:
    """进行中的行动在 t 时刻把实体带到了哪里。没有移动过就返回 current（原位置）。"""
    hit = _at(waypoints(act, current), t)
    return current if hit is None else hit


def track_of(act: Activity | None, here: Location | None, t0: float, t1: float) -> Track | None:
    """t0 到 t1 之间的轨迹，给连续时间的空间判断用（拐点处切开，每一段匀速直线）。没有位置的是 None。"""
    if act is None:
        if here is None:
            return None
        return Track(times=(t0, t1), points=(here.pos, here.pos), inside=(here.inside,))
    wps = waypoints(act, here)
    times = sorted({t0, t1, *(wt for wt, _, _ in wps if t0 < wt < t1)})
    if len(times) == 1:
        times = [times[0], times[0]]
    locs = [location_at(act, t, here) for t in times]
    pts: list[Point] = []
    for x in locs:
        if x is None:
            return None
        pts.append(x.pos)
    inside: list[str | None] = []
    for a, b in itertools.pairwise(times):
        mid = location_at(act, (a + b) / 2, here)
        inside.append(mid.inside if mid is not None else None)
    return Track(times=tuple(times), points=tuple(pts), inside=tuple(inside))


def straight_track(a: Location, b: Location, t0: float, t1: float) -> Track:
    """从 a 直线到 b（KP 另行安排的移动）。"""
    return Track(times=(t0, t1), points=(a.pos, b.pos), inside=(a.inside if a == b else None,))


def travel_left(act: Activity, t: int) -> tuple[float, int] | None:
    """t 时刻离这次行动最后的目的地还有多少米（沿路线）、还要走多少秒；不在路上了（或没有移动）是 None。"""
    clock = act.start
    meters = 0.0
    seconds = 0
    for s in act.steps:
        clock += s.wait
        if s.to is not None and s.start is not None and s.move > 0:
            done = min(1.0, max(0.0, (t - clock) / s.move))
            if done < 1.0:
                meters += polyline_length(polyline(s)) * (1.0 - done)
                seconds += clock + s.move - max(t, clock)
        clock += s.move + s.act
    return (meters, seconds) if seconds > 0 else None


def cut_time(activities: Mapping[str, Activity], now: int, min_round: int) -> int:
    """回合结束时刻：最早结束的行动，至少是 now + min_round。"""
    ends = [a.end for a in activities.values()]
    return max(now + min_round, min(ends) if ends else now)


def activities_of(state_activities: JsonValue) -> dict[str, Activity]:
    return {eid: Activity.model_validate(a) for eid, a in _obj(state_activities).items()}
