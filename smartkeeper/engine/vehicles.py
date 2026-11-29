"""交通工具：谁在开什么、能带几个人、开起来多快；乘客跟着驾驶者走。

种类写在规则包里（VehicleDef），公式在驾驶者身上算。一辆具体的车在世界状态 /vehicles 里（主人、位置、谁在开）；
角色自带的坐骑（intrinsic 在他身上成立，例如骑着天马）没有实例。/rides 是乘客 -> 驾驶者，
/ride_offers 是等盟友点同意的上车邀请。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import cast

from pydantic import JsonValue
from pydantic import ValidationError as PydanticError

from smartkeeper.contracts import PatchOp, State, ValidationFailed, Vehicle, VehicleDef
from smartkeeper.engine.space import Space, peers_of, point_of

# 上车、坐进驾驶座要离得多近（米）
BOARD_RANGE = 5.0
DRIVE_RANGE = 10.0
# 离地多高算在空中（米）
AIR_TOL = 0.5


@dataclass(frozen=True, slots=True)
class Driving:
    vdef: VehicleDef
    vid: str | None  # 自带的坐骑是 None


def _obj(v: JsonValue) -> dict[str, JsonValue]:
    return cast(dict[str, JsonValue], v) if isinstance(v, dict) else {}


def vehicles_of(state: State) -> dict[str, Vehicle]:
    out: dict[str, Vehicle] = {}
    for vid, raw in _obj(state.get("vehicles")).items():
        try:
            out[vid] = Vehicle.model_validate(raw)
        except PydanticError:
            continue
    return out


def table(state: State, key: str) -> dict[str, str]:
    """rides / ride_offers：乘客 -> 驾驶者。"""
    return {p: d for p, d in _obj(state.get(key)).items() if isinstance(d, str)}


def kind_of(space: Space, kind: str) -> VehicleDef | None:
    return next((v for v in space.pack.vehicles if v.kind == kind), None)


def value(space: Space, eid: str, formula: str, default: float = 0.0) -> float:
    """在这个角色身上算一条公式；算不出来（例如模板里没有这个名字）按 default。"""
    if not formula.strip():
        return default
    ent = _obj(space.entities.get(eid))
    try:
        return space.rules.formula_value(
            space.pack,
            str(ent.get("template", "")),
            ent.get("sheet"),
            formula,
            peers_of(space.state, eid),
        )
    except ValidationFailed:
        return default


def driving(space: Space, eid: str) -> Driving | None:
    """eid 此刻在开什么：坐在某辆车的驾驶座上，或者骑着自带的坐骑；都不是是 None。"""
    for vid, v in sorted(vehicles_of(space.state).items()):
        if v.driver == eid:
            vdef = kind_of(space, v.kind)
            return Driving(vdef, vid) if vdef is not None else None
    for vdef in space.pack.vehicles:
        if vdef.intrinsic.strip() and value(space, eid, vdef.intrinsic) != 0:
            return Driving(vdef, None)
    return None


def seats(space: Space, eid: str, d: Driving) -> int:
    return max(0, int(value(space, eid, d.vdef.seats)))


def passengers(state: State, driver: str) -> list[str]:
    return sorted(p for p, d in table(state, "rides").items() if d == driver)


def can_drive(space: Space, eid: str, vdef: VehicleDef) -> bool:
    return not vdef.drive.strip() or value(space, eid, vdef.drive) != 0


def mobility(space: Space, eid: str) -> tuple[float, float, float] | None:
    """在开交通工具时的 (地上速度, 飞行速度, 飞行高度上限)；不在开是 None（按自己的推导值）。"""
    d = driving(space, eid)
    if d is None:
        return None
    speed = value(space, eid, d.vdef.speed)
    fly = max(0.0, value(space, eid, d.vdef.fly_altitude))
    fly_speed = value(space, eid, d.vdef.fly_speed) if d.vdef.fly_speed.strip() else speed
    return speed, fly_speed, fly


def _place(space: Space, eid: str) -> tuple[tuple[float, float, float] | None, str | None]:
    ent = _obj(space.entities.get(eid))
    p = point_of(ent.get("pos"))
    inside = ent.get("inside")
    return ((p.x, p.y, p.z) if p else None), (inside if isinstance(inside, str) else None)


def near(space: Space, a: str, b: str, reach: float) -> bool:
    """两人在同一个地方附近：都有位置、在同一栋楼里（或都在楼外）、相距不超过 reach 米。"""
    (pa, ia), (pb, ib) = _place(space, a), _place(space, b)
    return pa is not None and pb is not None and ia == ib and math.dist(pa, pb) <= reach


def airborne(space: Space, eid: str) -> bool:
    (p, inside) = _place(space, eid)
    return p is not None and inside is None and p[2] > AIR_TOL


def sync_ops(space: Space) -> list[PatchOp]:
    """让世界状态前后一致：驾驶者已经不在开（下了坐骑、离开了驾驶座）的，乘客下来（留在原地）；
    乘客的位置跟着驾驶者；有人开的车的位置跟着驾驶者。"""
    ops: list[PatchOp] = []
    rides = table(space.state, "rides")
    for p, d in sorted(rides.items()):
        if p not in space.entities or d not in space.entities or driving(space, d) is None:
            ops.append(PatchOp(op="remove", path=f"/rides/{p}"))
            continue
        ops += _follow(space, p, d)
    for vid, v in sorted(vehicles_of(space.state).items()):
        if v.driver is None:
            continue
        ent = _obj(space.entities.get(v.driver))
        pos = ent.get("pos")
        if pos is not None and point_of(pos) != v.pos:
            ops.append(PatchOp(op="add", path=f"/vehicles/{vid}/pos", value=pos))
            ops.append(PatchOp(op="add", path=f"/vehicles/{vid}/inside", value=ent.get("inside")))
    for p, d in sorted(table(space.state, "ride_offers").items()):
        if p in rides or driving(space, d) is None:
            ops.append(PatchOp(op="remove", path=f"/ride_offers/{p}"))
    return ops


def _follow(space: Space, p: str, d: str) -> list[PatchOp]:
    """乘客 p 挪到驾驶者 d 那里。"""
    dent, pent = _obj(space.entities.get(d)), _obj(space.entities.get(p))
    if dent.get("pos") is None:
        return []
    out: list[PatchOp] = []
    if pent.get("pos") != dent.get("pos"):
        out.append(PatchOp(op="replace", path=f"/entities/{p}/pos", value=dent.get("pos")))
    if pent.get("inside") != dent.get("inside"):
        out.append(PatchOp(op="replace", path=f"/entities/{p}/inside", value=dent.get("inside")))
    return out


def ensure_tables(state: State) -> list[PatchOp]:
    """老的状态里没有 vehicles / rides / ride_offers：先补上空的，后面的修改才有地方写。"""
    return [
        PatchOp(op="add", path=f"/{k}", value={})
        for k in ("vehicles", "rides", "ride_offers")
        if not isinstance(state.get(k), dict)
    ]
