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
    setting: JsonDict | None = None,
    aspects: Mapping[str, JsonDict] | None = None,
) -> JsonDict:
    """known：现在世界里的人和地点（id → (名字, 种类)）；name_of 给条目里提到、世界里已经没有的 id 找名字（地物等）；
    looks：人的样子（文字只用样子说到某人时，内核靠它认出是谁）；setting：规则包的设定图谱（内核的 `setting`）；
    aspects：人在设定里是什么、有哪些能力（内核的 `aspects`，见 setting_aspects）。"""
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
        if aspects and aspects.get(i):
            ent["aspects"] = aspects[i]
        out.append(ent)
    w: JsonDict = {"language": language, "predicates": PREDICATES, "entities": out}
    if setting:
        w["setting"] = setting
    return w


_BRACKET = re.compile(r"^(.*?)[（(](.*?)[）)]\s*$")


def _key(word: str) -> str:
    return re.sub(r"\s+", "", word).casefold()


def node_finder(nodes: Iterable[Mapping[str, JsonValue]]) -> Callable[[str], str | None]:
    """按名字找设定图谱的节点（不分大小写、不管空格）：全名、括号前后的两半（“Knight（骑士）”的 Knight 和骑士）、
    别名都算。先例不算（它是某次具体的事，不是“属于”的对象）；属于某人的能力也不算。"""
    found: dict[str, str] = {}
    later: dict[str, str] = {}  # 半个名字、别名：全名对不上时才用
    for n in nodes:
        nid, name = n.get("id"), n.get("name")
        if not isinstance(nid, str) or not isinstance(name, str) or n.get("kind") == "precedent":
            continue
        if n.get("owner"):
            continue
        found.setdefault(_key(name), nid)
        m = _BRACKET.match(name)
        words = [m.group(1), m.group(2)] if m else []
        aliases = n.get("aliases")
        words += [a for a in aliases if isinstance(a, str)] if isinstance(aliases, list) else []
        for w in words:
            if w.strip():
                later.setdefault(_key(w), nid)

    def find(word: str) -> str | None:
        k = _key(word)
        return found.get(k) or later.get(k)

    return find


def _gist(text: str) -> str:
    first = re.split(r"(?<=[。！？.!?])", text.strip(), maxsplit=1)[0]
    return first[:200]


def setting_aspects(
    eid: str,
    sheet: Mapping[str, JsonValue],
    entries: Sequence[Mapping[str, JsonValue]],
    find: Callable[[str], str | None],
) -> JsonDict:
    """一个人在设定里是什么（角色卡的 setting）和他的能力（条目：写了别名或设定归属的），写成内核的 aspects。
    entries：这张卡的全部条目（规则书给的固定条目在前）。找不到的节点名字丢掉。"""
    out: JsonDict = {}
    links: list[JsonValue] = []
    for word in _strs(sheet.get("setting")):
        nid = find(word)
        if nid and all(x.get("node") != nid for x in links if isinstance(x, dict)):
            links.append({"node": nid, "label": "是"})
    if links:
        out["setting"] = links
    abilities: list[JsonValue] = []
    for i, e in enumerate(entries):
        name = e.get("name")
        aliases = [a for a in _strs(e.get("aliases")) if a.strip()]
        nodes = sorted({nid for w in _strs(e.get("setting")) if (nid := find(w))})
        if not isinstance(name, str) or not name.strip() or not (aliases or nodes):
            continue
        text = str(e.get("description") or "").strip() or name
        kp = str(e.get("kp_part") or "").strip()
        ab: dict[str, JsonValue] = {
            "id": f"{eid}.a{i + 1}",
            "name": name,
            "gist": _gist(text),
            "text": text + (f"\n由 KP 裁定的部分：{kp}" if kp else ""),
            "parts": [],
            "source_refs": [],
        }
        if aliases:
            ab["aliases"] = list[JsonValue](aliases)
        if nodes:
            ab["links"] = [{"to": n, "label": "属于"} for n in nodes]
        abilities.append(ab)
    if abilities:
        out["abilities"] = abilities
    return out


def _strs(v: JsonValue) -> list[str]:
    if isinstance(v, str):
        return [v]
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []
