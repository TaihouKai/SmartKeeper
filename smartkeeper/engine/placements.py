"""设置物（陷阱、结界等）：谁发现得了、本轮谁触发了。全是确定性的计算。

- 发现：设置者总能看到自己放的；别人按“感知半径 × 设置物的感知系数”，和实体之间的感知同一套算法（含视线）。
- 触发：本轮有人从范围外走进范围内（圆形按三维距离，整栋建筑的按进没进建筑）就算触发一次；设置者和设置者的玩家控制的实体不触发。
  按进入的先后排序，剩余次数用完后面的就不算了。本轮新放下的设置物从下一轮起才会被触发。
  设了 present 的（例如警戒结界）：布下时就在范围里的活人也算，在布下之后那一轮的开头（布下的时刻）触发一次。
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import cast

from pydantic import JsonValue

from smartkeeper.contracts import (
    DEAD_TAG,
    USE_SEP,
    Activity,
    Body,
    Location,
    Placement,
    Point,
    Track,
)
from smartkeeper.engine.space import Space
from smartkeeper.engine.timeline import straight_track, track_of


def _obj(v: JsonValue) -> dict[str, JsonValue]:
    return cast(dict[str, JsonValue], v) if isinstance(v, dict) else {}


def placements_of(raw: JsonValue) -> dict[str, Placement]:
    return {pid: Placement.model_validate(p) for pid, p in _obj(raw).items()}


def _alive(space: Space, eid: str) -> bool:
    statuses = _obj(_obj(space.entities.get(eid)).get("sheet")).get("statuses")
    listed = cast(list[JsonValue], statuses) if isinstance(statuses, list) else []
    return DEAD_TAG not in {str(_obj(x).get("tag")) for x in listed}


def _dist(a: Point, b: Point) -> float:
    return math.sqrt((a.x - b.x) ** 2 + (a.y - b.y) ** 2 + (a.z - b.z) ** 2)


def contains(space: Space, p: Placement, pt: Point) -> bool:
    """这个点在不在设置物的范围里：整栋建筑的看在不在建筑里，其余的看离中心的三维距离。"""
    if p.building is not None:
        return space.spatial.inside_feature(space.map, p.building, pt)
    return _dist(pt, p.pos) <= p.radius


def inside_tags(space: Space) -> dict[str, set[str]]:
    """每个实体此刻站在自己放的哪些设置物里：实体 -> {in:<条目名>}（公式里 inside("条目名")）。"""
    places = placements_of(space.state.get("placements"))
    out: dict[str, set[str]] = {}
    for p in places.values():
        body = space.bodies.get(p.owner)
        if body is not None and contains(space, p, body.pos):
            # 用途放的设置物（条目名/用途名）也算在条目名下：inside("条目名")
            head = p.entry.split(USE_SEP, 1)[0]
            out.setdefault(p.owner, set()).update({f"in:{p.entry}", f"in:{head}"})
    return out


def perceived_placements(space: Space, entity_id: str) -> list[str]:
    """这个实体此刻能察觉到的设置物。"""
    places = placements_of(space.state.get("placements"))
    obs = space.bodies.get(entity_id)
    # 设置者、以及触发过它的实体，总能看到它（感知系数为 0 的也一样）
    mine = sorted(
        pid for pid, p in places.items() if p.owner == entity_id or entity_id in p.known_by
    )
    if obs is None:
        return mine
    others = [
        Body(
            id=pid,
            pos=p.pos,
            inside=p.inside,
            sight_radius=0.0,
            concealment=p.perceive_multiplier,
        )
        for pid, p in sorted(places.items())
        if p.owner != entity_id and entity_id not in p.known_by and p.perceive_multiplier > 0
    ]
    seen = space.spatial.perceivable(space.map, space.changes, obs, others) if others else []
    return sorted(set(mine) | set(seen))


def triggers(
    space: Space,
    acts: Mapping[str, Activity],
    moved_to: Mapping[str, Point],
    now: int,
    end: int,
) -> dict[str, list[str]]:
    """本轮被触发的设置物 -> 按进入先后排列的触发者（已按剩余次数截断）。

    移动路线：有进行中的行动的按行动的路线；KP 另行安排了位置的（moved_to）按直线从起点到终点。
    进入的时刻按轨迹精确算（空间模块的 enters），不取样：走得再快也不会穿过去不算。
    """
    places = placements_of(space.state.get("placements"))
    if not places or end <= now:
        return {}
    # 每个在动的实体本轮的轨迹（不动的不会“进入”什么）
    paths: dict[str, Track] = {}
    for eid, body in space.bodies.items():
        here = Location(pos=body.pos, inside=body.inside)
        if eid in moved_to:
            paths[eid] = straight_track(here, Location(pos=moved_to[eid]), now, end)
        elif eid in acts:
            tr = track_of(acts[eid], here, now, end)
            if tr is not None:
                paths[eid] = tr
    out: dict[str, list[str]] = {}
    for pid, p in sorted(places.items()):
        owner_player = space.owner.get(p.owner)
        hits: list[tuple[float, str]] = []
        for eid, tr in sorted(paths.items()):
            if eid == p.owner or (
                owner_player is not None and space.owner.get(eid) == owner_player
            ):
                continue
            # 沿轨迹第一次从外面进入范围的时刻（精确求解；本轮开始时已经在范围里的不算“进入”）
            entered = space.spatial.enters(space.map, tr, p.pos, p.radius, p.building)
            if entered is not None:
                hits.append((entered, eid))
        if p.present and p.created_at == now:
            # 布下的时刻（就是这一轮的开头）已经在范围里的活人：这时触发
            moving = {eid for _, eid in hits}
            for eid, body in sorted(space.bodies.items()):
                if eid in moving or eid == p.owner or not _alive(space, eid):
                    continue
                if owner_player is not None and space.owner.get(eid) == owner_player:
                    continue
                if contains(space, p, body.pos):
                    hits.append((float(now), eid))
        hits.sort()
        names = [eid for _, eid in hits]
        if p.charges is not None:
            names = names[: p.charges]
        if names:
            out[pid] = names
    return out
