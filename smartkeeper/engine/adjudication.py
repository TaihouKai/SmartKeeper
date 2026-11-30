"""裁定 JSON 在应用前的校验（不涉及空间的部分）。任何一项不通过，整份裁定被拒绝。"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence, Set

from smartkeeper.contracts import (
    Adjudication,
    Frozen,
    PatchOp,
    Problem,
    PublicIntelIn,
)

# 交通工具和上下车由玩家在界面上操作、引擎跟随，找到的车走 items
ENGINE_ONLY_PATHS = (
    "/game_seconds",
    "/map",
    "/activities",
    "/placements",
    "/vehicles",
    "/rides",
    "/ride_offers",
    "/falling",
)
_ITEMS_PATH = re.compile(r"^/entities/([^/]+)/sheet/items(/|$)")
_POS_PATH = re.compile(r"^/entities/[^/]+/(pos|inside)(/|$)")
_ENTITY_PATH = re.compile(r"^/entities/([^/]+)$")
_ANY_ENTITY_PATH = re.compile(r"^/entities/([^/]+)")


def touched_entities(ops: Sequence[PatchOp]) -> set[str]:
    """state_patch 改到的实体。"""
    out: set[str] = set()
    for op in ops:
        for path in [op.path] + ([op.from_] if op.from_ else []):
            m = _ANY_ENTITY_PATH.match(path)
            if m:
                out.add(m.group(1))
    return out


def check_patch_paths(
    ops: Sequence[PatchOp], existing: set[str], players_own: Set[str] = frozenset()
) -> list[Problem]:
    """KP 的 state_patch 不能写时间和地图，也不能绕过 movements 改位置，
    也不能直接改玩家角色的物品栏（得到要对应他的行动、失去要写原因，走 items / items_lost）。"""
    problems: list[Problem] = []
    for i, op in enumerate(ops):
        paths = [op.path] + ([op.from_] if op.from_ else [])
        for path in paths:
            if any(path == p or path.startswith(p + "/") for p in ENGINE_ONLY_PATHS):
                problems.append(
                    Problem(
                        code="adj.patch_engine_only",
                        path=f"state_patch[{i}]",
                        params={"path": path},
                    )
                )
            im = _ITEMS_PATH.match(path)
            if im and im.group(1) in players_own:
                problems.append(
                    Problem(code="adj.patch_items", path=f"state_patch[{i}]", params={"path": path})
                )
            if _POS_PATH.match(path):
                problems.append(
                    Problem(
                        code="adj.patch_position", path=f"state_patch[{i}]", params={"path": path}
                    )
                )
            m = _ENTITY_PATH.match(path)
            if m and m.group(1) in existing and op.op in ("replace", "add", "move", "copy"):
                # 整个替换已有实体等于绕过位置规则和模板历史，不允许
                problems.append(
                    Problem(
                        code="adj.patch_replace_entity",
                        path=f"state_patch[{i}]",
                        params={"path": path},
                    )
                )
    return problems


class ItemInfo(Frozen):
    player: str
    actor: str
    targets: frozenset[str]


def check_sources(
    adj: Adjudication,
    *,
    required: set[str],
    allowed: set[str],
    items: Mapping[str, ItemInfo],
    controls: Mapping[str, set[str]],
    entities: set[str],
) -> list[Problem]:
    """行动来源：outcome 与 resolves、movements 的 because。

    - required 里的玩家（行动做完了或没有行动）必须有 outcome；allowed 里的其他玩家（受到影响的）可以有。
      每个玩家至多一条。resolves 只能列他进行中的行动里的条目。
    - movement 的 because 必须是进行中的行动里的条目，或 npc:<不受玩家控制的实体>。
    - 玩家控制的实体因别的玩家的条目移动（被推开），那个条目必须以该实体为目标；
      否则就是借别人的条目自主移动，拒绝。
    """
    problems: list[Problem] = []
    seen: dict[str, int] = {}
    for i, o in enumerate(adj.outcomes):
        seen[o.player_id] = seen.get(o.player_id, 0) + 1
        if o.player_id not in allowed:
            problems.append(
                Problem(
                    code="adj.outcome_unknown_player",
                    path=f"outcomes[{i}]",
                    params={"player": o.player_id},
                )
            )
            continue
        for rid in o.resolves:
            info = items.get(rid)
            if info is None or info.player != o.player_id:
                problems.append(
                    Problem(
                        code="adj.resolves_foreign_item",
                        path=f"outcomes[{i}]",
                        params={"item": rid},
                    )
                )
    for pid in sorted(required | set(seen)):
        if seen.get(pid, 0) != 1:
            problems.append(
                Problem(
                    code="adj.outcome_count",
                    path="outcomes",
                    params={"player": pid, "count": seen.get(pid, 0)},
                )
            )
    owner = {e: pid for pid, ents in controls.items() for e in ents}
    for i, mv in enumerate(adj.movements):
        path = f"movements[{i}]"
        if mv.entity not in entities:
            problems.append(Problem(code="adj.unknown_entity", path=path, params={"id": mv.entity}))
            continue
        if mv.because.startswith("npc:"):
            npc = mv.because[4:]
            if npc not in entities or npc in owner:
                problems.append(Problem(code="adj.because_not_npc", path=path, params={"id": npc}))
            continue
        info = items.get(mv.because)
        if info is None:
            problems.append(
                Problem(code="adj.because_unknown_item", path=path, params={"item": mv.because})
            )
            continue
        mover = owner.get(mv.entity)
        if mover is not None and mover != info.player and mv.entity not in info.targets:
            problems.append(
                Problem(
                    code="adj.because_foreign_item",
                    path=path,
                    params={"item": mv.because, "entity": mv.entity},
                )
            )
    return problems


def check_memory_entities(adj: Adjudication, entities: set[str]) -> list[Problem]:
    problems: list[Problem] = []
    for i, m in enumerate(adj.memory_entries):
        for e in m.entities:
            if e not in entities:
                problems.append(
                    Problem(
                        code="adj.memory_unknown_entity",
                        path=f"memory_entries[{i}]",
                        params={"id": e},
                    )
                )
        if not m.text.strip():
            problems.append(Problem(code="adj.memory_empty", path=f"memory_entries[{i}]"))
    return problems


def check_tells(adj: Adjudication, *, players: set[str], entities: set[str]) -> list[Problem]:
    """转告：告诉的一方是玩家或实体，听的是玩家，说的是存在的实体。"""
    problems: list[Problem] = []
    for i, x in enumerate(adj.tells):
        path = f"tells[{i}]"
        if x.player not in players:
            problems.append(
                Problem(code="adj.tell_unknown_player", path=path, params={"player": x.player})
            )
        if x.source not in players and x.source not in entities:
            problems.append(
                Problem(code="adj.tell_unknown_source", path=path, params={"id": x.source})
            )
        if x.about not in entities:
            problems.append(
                Problem(code="adj.tell_unknown_entity", path=path, params={"id": x.about})
            )
    return problems


def check_public_intel(
    items: Sequence[PublicIntelIn],
    *,
    entities: set[str],
    fields_of: Callable[[str], set[str]],
    path: str = "public_intel",
) -> list[Problem]:
    """公开的情报：关于存在的实体，要有线索或字段，字段要在对方卡上（不要求谁见过）。"""
    problems: list[Problem] = []
    for i, x in enumerate(items):
        at = f"{path}[{i}]"
        if x.about not in entities:
            problems.append(
                Problem(code="adj.intel_unknown_entity", path=at, params={"id": x.about})
            )
            continue
        if not x.text.strip() and not x.fields:
            problems.append(Problem(code="adj.intel_empty", path=at))
        known = fields_of(x.about)
        problems += [
            Problem(code="adj.intel_unknown_field", path=at, params={"name": name})
            for name in x.fields
            if name not in known
        ]
    return problems


def check_intel(
    adj: Adjudication,
    *,
    players: set[str],
    entities: set[str],
    controls: Mapping[str, set[str]],
    met: Callable[[str, str], bool],
    fields_of: Callable[[str], set[str]],
) -> list[Problem]:
    """情报：给的是这一局的玩家、关于存在的、不是他自己的、他见过的实体；要有线索或字段，字段要在对方卡上。"""
    problems: list[Problem] = []
    for i, x in enumerate(adj.intel):
        path = f"intel[{i}]"
        if x.player not in players:
            problems.append(
                Problem(code="adj.intel_unknown_player", path=path, params={"player": x.player})
            )
            continue
        if x.about not in entities:
            problems.append(
                Problem(code="adj.intel_unknown_entity", path=path, params={"id": x.about})
            )
            continue
        if x.about in controls.get(x.player, set()):
            problems.append(Problem(code="adj.intel_own_entity", path=path, params={"id": x.about}))
            continue
        if not met(x.player, x.about):
            problems.append(
                Problem(
                    code="adj.intel_not_met", path=path, params={"player": x.player, "id": x.about}
                )
            )
        if not x.text.strip() and not x.fields:
            problems.append(Problem(code="adj.intel_empty", path=path))
        known = fields_of(x.about)
        for name in x.fields:
            if name not in known:
                problems.append(
                    Problem(code="adj.intel_unknown_field", path=path, params={"name": name})
                )
    return problems
