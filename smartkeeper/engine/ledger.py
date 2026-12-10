"""故事账本的条目从哪里来、世界定义怎么拼。

账本只从事件日志推出来，不另存：
- `ledger_recorded`（kp_only）：记账员读一回合的裁定后记下的条目，原样保存；
- 旧的裁定里 KP 写的记事条目（`memory_entries`，改用记账员之前的回合才有）：当成“这些人在场的一件事”。

实体不写进条目：世界定义每次按“现在世界状态里的人和地点 + 条目里提到过的 id”拼出来，名字用现在的名字。
内核在读文字时自己新建的实体（id 以 `x.` 开头）带着自己的 `entity` 条目，不进世界定义。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence

from pydantic import JsonValue

from smartkeeper.contracts import Adjudication, Event, JsonDict, LedgerEntry

PREDICATES: list[JsonValue] = [
    {
        "id": "condition",
        "value_type": "string",
        "description": "人、地点或东西现在的状况（受伤、昏迷、被毁、着火、有毒、被封锁……）",
    },
    {"id": "alive", "value_type": "boolean", "description": "人是否还活着"},
]

# 条目里放实体 id 的字段
_ID_LISTS = ("actors", "affected", "places", "who", "by", "to")
_ID_ONE = ("holder", "target", "knower", "subject", "entity")

_TOKEN = re.compile(r"\{\{(?:place:)?([^{}]+)\}\}")


def render(text: str, names: Mapping[str, str]) -> str:
    """KP 的写法换成名字：{{实体 id}} → 名字，{{place:名字}} → 名字。"""
    return _TOKEN.sub(lambda m: names.get(m.group(1), m.group(1)), text)


def referenced_ids(entries: Iterable[LedgerEntry]) -> set[str]:
    out: set[str] = set()

    def ids(v: JsonValue) -> list[str]:
        if isinstance(v, str):
            return [v]
        return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []

    for e in entries:
        if e.get("type") == "entity":
            continue
        for k in _ID_LISTS:
            out.update(ids(e.get(k)))
        for k in _ID_ONE:
            if k != "entity":
                out.update(ids(e.get(k)))
        known = e.get("knownTo")
        if isinstance(known, list):
            out.update(ids(known))
        changes = e.get("changes")
        for c in changes if isinstance(changes, list) else []:
            if isinstance(c, dict):
                out.update(ids(c.get("entity")))
    return out


def own_entities(entries: Iterable[LedgerEntry]) -> set[str]:
    """内核读文字时自己建的实体（带 entity 条目的）。"""
    out: set[str] = set()
    for e in entries:
        ent = e.get("entity")
        if e.get("type") == "entity" and isinstance(ent, dict) and isinstance(ent.get("id"), str):
            out.add(str(ent["id"]))
    return out


def legacy_entries(
    adjudications: Sequence[Event], ends: Mapping[int, int], names: Mapping[str, str]
) -> list[LedgerEntry]:
    """旧局的记事条目：每条当成一件事，标了的人是在场的人（也只有他们知道），标了的地物是地点。"""
    out: list[LedgerEntry] = []
    for ev in adjudications:
        adj = Adjudication.model_validate(ev.payload["adjudication"])
        for i, m in enumerate(adj.memory_entries):
            text = render(m.text, names)
            out.append(
                {
                    "type": "event",
                    "at": ends.get(ev.round_no, 0),
                    "id": f"m{ev.seq}.{i + 1}",
                    "title": text,
                    "actors": list(m.entities),
                    "places": list(m.features),
                    "knownTo": list(m.entities),  # 记事条目没记谁知道：只算在场的人
                }
            )
    return out


def world(
    entries: Sequence[LedgerEntry],
    known: Mapping[str, tuple[str, str]],
    name_of: Callable[[str], tuple[str, str] | None],
    language: str,
    looks: Mapping[str, str] | None = None,
) -> JsonDict:
    """known：现在世界里的人和地点（id → (名字, 种类)）；name_of 给条目里提到、世界里已经没有的 id 找名字（地物等）；
    looks：人的样子（文字只用样子说到某人时，内核靠它认出是谁）。"""
    mine = own_entities(entries)
    ents: dict[str, tuple[str, str]] = dict(known)
    for i in sorted(referenced_ids(entries) - set(ents) - mine):
        ents[i] = name_of(i) or (i, "other")
    out: list[JsonValue] = []
    for i, (n, k) in ents.items():
        if i in mine:
            continue
        ent: dict[str, JsonValue] = {"id": i, "name": n, "kind": k}
        if looks and looks.get(i):
            ent["description"] = looks[i]
        out.append(ent)
    return {"language": language, "predicates": PREDICATES, "entities": out}
