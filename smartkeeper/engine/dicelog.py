"""给玩家看的掷骰：本轮他自己的角色掷的骰。

技能的检定和效果骰、KP 要的检定、挨打时的应对和豁免都算。发布时从这次裁定用到的事件里取：
重跑之前掷的作废；技能使用要在裁定的 uses 里列了（真的发生了）才算。记成 rolls_shown 事件，只给那个玩家看。
引擎替他暗掷的（发现隐匿的人、途中补掷的侦查）不给：会暴露附近藏着人。对方掷了多少也不给，
只给对方应对的结果等级（他看得到对方躲开、挡住了；不然“极难成功却没命中”看不懂）。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import cast

from pydantic import JsonValue

from smartkeeper.contracts import Event

# 引擎暗掷的（dice_roll 的 reason）：不给玩家看
HIDDEN_REASONS = frozenset({"search", "route_search", "identity_draw"})

type Item = dict[str, JsonValue]


def _obj(v: object) -> dict[str, JsonValue]:
    return v if isinstance(v, dict) else {}  # type: ignore[return-value]


def _check(who: str, what: str, kind: str, raw: object) -> Item | None:
    """检定结果（CheckResult 的 JSON）写成一行。"""
    c = _obj(raw)
    roll = _obj(c.get("roll"))
    rolls, total, level = roll.get("rolls"), roll.get("total"), c.get("level")
    if not isinstance(rolls, list) or not rolls or not isinstance(total, int | float):
        return None
    return {
        "who": who,
        "what": what,
        "kind": kind,
        "rolls": rolls,
        "total": total,
        "result": str(c.get("level_name") or ""),
        "success": level >= 1 if isinstance(level, int | float) else None,
    }


def _effects(who: str, what: str, actions: object) -> list[Item]:
    """技能效果里掷的骰（例如伤害）：给自己掷出的数（伤害是减免之前的）。"""
    out: list[Item] = []
    steps = cast(list[object], actions) if isinstance(actions, list) else []
    for a in steps:
        x = _obj(a)
        rolls = x.get("rolls")
        if not isinstance(rolls, list) or not rolls:
            continue
        raw, amount = x.get("raw"), x.get("amount")
        value = raw if isinstance(raw, int | float) else amount
        if not isinstance(value, int | float):
            continue
        out.append(
            {
                "who": who,
                "what": what,
                "kind": "effect",
                "op": str(x.get("op") or ""),
                "rolls": rolls,
                "total": value,
            }
        )
    return out


def own_rolls(
    attempt: Sequence[Event],
    listed: set[int],
    mine: Mapping[str, str],
    label: Callable[[str], str],
) -> list[Item]:
    """attempt：这次裁定用到的事件（current_attempt）；listed：裁定的 uses 里列了的技能使用 seq；
    mine：这个玩家的角色 id -> 名字；label：检定名 -> 显示的名字。按发生的顺序返回。"""
    answers = {
        e.payload.get("use_seq"): e.payload for e in attempt if e.type == "reaction_resolved"
    }
    out: list[Item] = []
    for e in attempt:
        p = e.payload
        if e.type == "entry_used" and e.seq in listed:
            answer = _obj(answers.get(e.seq))
            source, target = str(p.get("source")), p.get("target")
            entry = str(p.get("entry") or "")
            if source in mine and p.get("area_of") is None:
                # 范围技能只掷一次：跟着第一条记
                item = _check(mine[source], entry, "check", answer.get("check") or p.get("check"))
                if item is not None:
                    if isinstance(target, str) and target != source:
                        hit = answer.get("hit", p.get("hit"))
                        item["hit"] = hit if isinstance(hit, bool) else None
                        against = _obj(answer.get("defense")).get("level_name")
                        if against:
                            item["against"] = str(against)
                    out.append(item)
                out += _effects(mine[source], entry, answer.get("actions") or p.get("actions"))
            if isinstance(target, str) and target in mine and target != source:
                # 挨打的一方：应对和豁免（用检定的名字，不说对方用的是什么技能）
                for kind, raw in (
                    ("defense", answer.get("defense")),
                    ("save", answer.get("save") or p.get("save")),
                ):
                    c = _obj(raw)
                    item = _check(mine[target], label(str(c.get("check") or "")), kind, c)
                    if item is not None:
                        out.append(item)
        elif e.type == "dice_roll" and str(p.get("entity")) in mine:
            if str(p.get("reason")) in HIDDEN_REASONS:
                continue
            who = mine[str(p.get("entity"))]
            rolls, total = p.get("rolls"), p.get("total")
            if not isinstance(rolls, list) or not rolls or not isinstance(total, int | float):
                continue
            if "check" in p:
                check = str(p.get("check") or "")
                level = p.get("level")
                out.append(
                    {
                        "who": who,
                        "what": "" if check == "adhoc" else label(check),
                        "kind": "check",
                        "rolls": rolls,
                        "total": total,
                        "result": str(p.get("level_name") or ""),
                        "success": level >= 1 if isinstance(level, int | float) else None,
                    }
                )
            else:
                # KP 掷的角色卡上的掷骰公式（例如技能的伤害）
                what = str(p.get("entry") or p.get("field") or "")
                out.append(
                    {
                        "who": who,
                        "what": what,
                        "kind": "effect",
                        "op": "",
                        "rolls": rolls,
                        "total": total,
                    }
                )
    return out
