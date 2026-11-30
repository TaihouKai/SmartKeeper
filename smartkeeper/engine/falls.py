"""在空中失去飞行：坠落。

楼外离地（z 高过 AIR_TOL）的实体，自己飞不到这么高（推导值 fly_altitude、或在开的交通工具的飞行高度），
坐在别人车上时驾驶者也飞不到这么高，就在坠落：下了坐骑、从车上跳下来、飞机被击落（KP 的 wrecks）、
飞行的状态到期……都走这一条，不分原因。世界状态 /falling 记着谁在坠落（从什么时候、多高、玩家写的应对）。

坠落的人留在原地，等下一次裁定：他的玩家可以写一段应对（“让我的同伴抱住我落地”），别的玩家也可以在
行动里救他；KP 必须在下一次裁定里处理每一个坠落（landings 让引擎把他放到正下方的地面或楼顶，伤害由 KP
按规则和应对决定；或者被接住、重新骑上能飞的坐骑）。没处理的整份裁定拒收。
"""

from __future__ import annotations

from typing import cast

from pydantic import JsonValue

from smartkeeper.contracts import PatchOp, State
from smartkeeper.engine import vehicles
from smartkeeper.engine.space import Space
from smartkeeper.engine.timeline import fly_ceiling


def _obj(v: JsonValue) -> dict[str, JsonValue]:
    return cast(dict[str, JsonValue], v) if isinstance(v, dict) else {}


def falling(state: State) -> dict[str, dict[str, JsonValue]]:
    return {k: _obj(v) for k, v in _obj(state.get("falling")).items()}


def unable(space: Space, eid: str) -> bool:
    """在空中却停不住：楼外离地，自己（坐别人的车时是驾驶者）飞不到这么高。"""
    if not vehicles.airborne(space, eid):
        return False
    z = float(cast(float, _obj(_obj(space.entities.get(eid)).get("pos")).get("z") or 0))
    holder = vehicles.table(space.state, "rides").get(eid, eid)
    return fly_ceiling(space, holder) + 1e-6 < z - vehicles.AIR_TOL


def sync_ops(space: Space, now: int) -> tuple[list[PatchOp], list[str]]:
    """让 /falling 和此刻的情况一致：新停不住的加进去（他自己正在做的事到此为止），落了地、被接住的去掉。
    返回修改和新开始坠落的实体。"""
    ops: list[PatchOp] = []
    new: list[str] = []
    now_falling = falling(space.state)
    if "falling" not in space.state:
        ops.append(PatchOp(op="add", path="/falling", value={}))
    for eid in sorted(now_falling):
        if eid not in space.entities or not unable(space, eid):
            ops.append(PatchOp(op="remove", path=f"/falling/{eid}"))
    acts = _obj(space.state.get("activities"))
    for eid in sorted(space.entities):
        if eid in now_falling or not unable(space, eid):
            continue
        z = float(cast(float, _obj(_obj(space.entities.get(eid)).get("pos")).get("z") or 0))
        value: dict[str, JsonValue] = {"since": now, "height": round(z, 1), "response": ""}
        ops.append(PatchOp(op="add", path=f"/falling/{eid}", value=value))
        if eid in acts:
            ops.append(PatchOp(op="remove", path=f"/activities/{eid}"))
        new.append(eid)
    if len(ops) == 1 and ops[0].path == "/falling":
        return [], []  # 只是补一张空表：没有必要
    return ops, new
