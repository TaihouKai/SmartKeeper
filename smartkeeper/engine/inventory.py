"""物品栏：角色卡上的 items（名字、说明、数量）。

物品只能通过玩家自己的行动得到：裁定里每一样新物品都要写明是回应哪一条行动（本轮这个玩家的行动条目，
而且他的结果里结掉了这一条），对不上的整份裁定拒收——KP 不能自己往人包里塞东西。别人给的（from）
也要对应给的人或收的人这一条行动，给的人身上要真有。找到的是交通工具的，种类从规则包里选，
停在找到的地方（或者找到的人直接开走），不进物品栏。用掉、丢了、被拿走的写明原因从物品栏去掉。
"""

from __future__ import annotations

import secrets
from collections.abc import Mapping
from typing import cast

from pydantic import JsonValue
from pydantic import ValidationError as PydanticError

from smartkeeper.contracts import Adjudication, Item, PatchOp, Problem
from smartkeeper.engine import vehicles
from smartkeeper.engine.adjudication import ItemInfo
from smartkeeper.engine.space import Space


def _obj(v: JsonValue) -> dict[str, JsonValue]:
    return cast(dict[str, JsonValue], v) if isinstance(v, dict) else {}


def items_of(space: Space, eid: str) -> list[Item]:
    raw = _obj(_obj(space.entities.get(eid)).get("sheet")).get("items")
    out: list[Item] = []
    for x in cast(list[JsonValue], raw) if isinstance(raw, list) else []:
        try:
            out.append(Item.model_validate(x))
        except PydanticError:
            continue
    return out


def item_ops(
    space: Space, adj: Adjudication, acts: Mapping[str, ItemInfo]
) -> tuple[list[PatchOp], list[Problem]]:
    """裁定里的 items（得到）和 items_lost（失去）：校验，算出改物品栏、放下交通工具的修改。"""
    problems: list[Problem] = []
    ops: list[PatchOp] = []
    bags: dict[str, list[Item]] = {}
    resolved = {(o.player_id, it) for o in adj.outcomes for it in o.resolves}
    told = {o.player_id for o in adj.outcomes}

    def must_tell(eid: str | None, path: str) -> None:
        """物品栏变了的玩家角色，他的玩家必须收到结果。"""
        pid = space.owner.get(eid) if eid else None
        if pid is not None and pid not in told:
            problems.append(
                Problem(code="adj.item_needs_outcome", path=path, params={"player": pid})
            )

    def bag(eid: str) -> list[Item]:
        if eid not in bags:
            bags[eid] = items_of(space, eid)
        return bags[eid]

    def take(eid: str, name: str, qty: int, path: str) -> bool:
        have = bag(eid)
        hit = next((x for x in have if x.name == name), None)
        if hit is None or hit.qty < qty:
            problems.append(
                Problem(code="adj.item_missing", path=path, params={"entity": eid, "name": name})
            )
            return False
        rest = hit.qty - qty
        bags[eid] = [
            x if x is not hit else x.model_copy(update={"qty": rest})
            for x in have
            if x is not hit or rest > 0
        ]
        return True

    for i, g in enumerate(adj.items):
        path = f"items[{i}]"
        if space.owner.get(g.entity) != g.player:
            problems.append(
                Problem(code="adj.item_not_yours", path=path, params={"entity": g.entity})
            )
            continue
        if not g.name.strip() or g.qty < 1:
            problems.append(Problem(code="adj.item_bad", path=path))
            continue
        info = acts.get(g.item)
        giver = space.owner.get(g.from_entity) if g.from_entity else None
        who = {g.player, *([giver] if giver else [])}
        if info is None or info.player not in who or (info.player, g.item) not in resolved:
            # 每样新物品都要对应一条行动（收的人或给的人本轮的，结果里结掉了）
            problems.append(
                Problem(code="adj.item_without_action", path=path, params={"item": g.item})
            )
            continue
        must_tell(g.entity, path)
        must_tell(g.from_entity, path)
        if g.from_entity is not None and not take(g.from_entity, g.name, g.qty, path):
            continue
        if g.vehicle is not None:
            problems += _vehicle(
                space, g.entity, g.player, g.name, g.vehicle.kind, g.vehicle.drive, path, ops
            )
            continue
        have = bag(g.entity)
        hit = next((x for x in have if x.name == g.name), None)
        if hit is None:
            have.append(Item(name=g.name, description=g.description, qty=g.qty))
        else:
            bags[g.entity] = [
                x
                if x is not hit
                else x.model_copy(
                    update={"qty": x.qty + g.qty, "description": g.description or x.description}
                )
                for x in have
            ]
    for i, lost in enumerate(adj.items_lost):
        path = f"items_lost[{i}]"
        if not lost.reason.strip():
            problems.append(Problem(code="adj.item_loss_reason", path=path))
            continue
        must_tell(lost.entity, path)
        take(lost.entity, lost.name, max(1, lost.qty), path)
    for eid, items in sorted(bags.items()):
        ops.append(
            PatchOp(
                op="add",
                path=f"/entities/{eid}/sheet/items",
                value=[x.model_dump() for x in items],
            )
        )
    return ops, problems


def _vehicle(
    space: Space,
    eid: str,
    player: str,
    label: str,
    kind: str,
    drive: bool,
    path: str,
    ops: list[PatchOp],
) -> list[Problem]:
    """找到一辆交通工具：停在 eid 所在的地方（drive 是他直接坐进驾驶座开着）。"""
    vdef = vehicles.kind_of(space, kind)
    if vdef is None or vdef.intrinsic.strip():
        return [Problem(code="adj.vehicle_kind", path=path, params={"kind": kind})]
    ent = _obj(space.entities.get(eid))
    if ent.get("pos") is None:
        return [Problem(code="adj.vehicle_nowhere", path=path, params={"entity": eid})]
    if drive and (
        not vehicles.can_drive(space, eid, vdef)
        or vehicles.driving(space, eid) is not None
        or eid in vehicles.table(space.state, "rides")
    ):
        return [Problem(code="adj.vehicle_cannot_drive", path=path, params={"kind": kind})]
    if not any(o.path == "/vehicles" for o in ops):
        ops += vehicles.ensure_tables(space.state)
    vid = "v_" + secrets.token_hex(4)
    ops.append(
        PatchOp(
            op="add",
            path=f"/vehicles/{vid}",
            value={
                "kind": kind,
                "label": label,
                "owner": player,
                "pos": ent.get("pos"),
                "inside": ent.get("inside"),
                "driver": eid if drive else None,
            },
        )
    )
    return []
