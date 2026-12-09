"""记账员：读一回合的裁定，记进故事账本（发生的事、起因、谁知道、状况）。

读文字、出条目的是叙事内核准备好的一次模型调用（`read.prepare` / `read.accept`）；这里只做两件代码能做的事：
- 把裁定拼成按受众分段的文字（只有某些角色知道 / 所有人都知道 / 只有主持人知道）；
- 模型交回来以后把关：时间由回合定；文字里没提名字的人不算在场、不算得知；谁知道一件事按它的原句出现在哪一段
  由代码定（模型只能再加人）；玩家的角色不会被安排“将要做的事”（玩家自己决定）。
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import cast

from pydantic import JsonValue

from smartkeeper.contracts import Adjudication, LedgerEntry
from smartkeeper.engine import render_ledger_text

PUBLIC = "public"
KP_ONLY = "kp"


@dataclass(frozen=True)
class RoundText:
    text: str
    # 每段的起止位置和受众：PUBLIC、KP_ONLY，或知道这段的实体 id
    spans: tuple[tuple[int, int, str | tuple[str, ...]], ...]


def round_text(
    adj: Adjudication, names: Mapping[str, str], controls: Mapping[str, Sequence[str]]
) -> RoundText:
    """controls：玩家 id → 他控制的实体。"""

    def r(t: str) -> str:
        return render_ledger_text(t, names)

    def who(pid: str) -> tuple[str, ...]:
        return tuple(controls.get(pid, ()))

    def label(ents: tuple[str, ...], verb: str) -> str:
        return f"【只有{'、'.join(names.get(e, e) for e in ents)}{verb}】"

    parts: list[tuple[str | tuple[str, ...], str]] = []
    for o in adj.outcomes:
        ents = who(o.player_id)
        if ents:
            body = "\n".join([r(o.result), *map(r, o.observations)])
            parts.append((ents, f"{label(ents, '知道')}\n{body}"))
    for enc in adj.encounters:
        for pid, seen in enc.observed_by.items():
            ents = who(pid)
            if ents:
                parts.append((ents, f"{label(ents, '看到')}\n{r(seen)}"))
    for i in adj.intel:
        ents = who(i.player)
        if ents and i.text.strip():
            parts.append((ents, f"{label(ents, '得知')}\n{r(i.text)}"))
    if adj.public_events:
        parts.append((PUBLIC, "【所有人都知道】\n" + "\n".join(map(r, adj.public_events))))
    if adj.kp_notes:
        parts.append((KP_ONLY, "【只有主持人知道】\n" + r(adj.kp_notes)))
    text = ""
    spans: list[tuple[int, int, str | tuple[str, ...]]] = []
    for aud, body in parts:
        spans.append((len(text), len(text) + len(body), aud))
        text += body + "\n\n"
    return RoundText(text.strip(), tuple(spans))


def audience(quote: str, rt: RoundText) -> str | set[str] | None:
    """原句出现在哪些段里：有公开的段就是 PUBLIC；否则是这些段的角色（只在主持人段里就是空集）。找不到原句是 None。"""
    at = rt.text.find(quote) if quote else -1
    if at < 0:
        return None
    hits = [aud for s, e, aud in rt.spans if s <= at < e]
    if PUBLIC in hits:
        return PUBLIC
    return {x for aud in hits if isinstance(aud, tuple) for x in aud}


def quotes(answer: str) -> dict[str, str]:
    """模型原始答案里每件事的原句（内核交回的条目里不带原句），按标题对上。"""
    try:
        raw = cast(JsonValue, json.loads(answer))
    except ValueError:
        return {}
    evs = raw.get("events") if isinstance(raw, dict) else None
    out: dict[str, str] = {}
    for e in evs if isinstance(evs, list) else []:
        if not isinstance(e, dict):
            continue
        title, quote = e.get("title"), e.get("quote")
        if isinstance(title, str) and isinstance(quote, str):
            out[title] = quote
    return out


def _ids(v: JsonValue) -> list[str]:
    if isinstance(v, str):
        return [v]
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []


def _js(xs: Iterable[str]) -> JsonValue:
    return list[JsonValue](xs)


def gate(
    entries: Sequence[LedgerEntry],
    rt: RoundText,
    said: Mapping[str, str],
    names: Mapping[str, str],
    players: set[str],
    people: set[str],
    end: int,
) -> list[LedgerEntry]:
    """把关（见模块说明）。said：标题 → 原句；players：玩家控制的实体；people：人（地点不查名字，常常是从上下文推断的）。"""

    def named(i: str) -> bool:
        return i not in people or names.get(i, i) in rt.text

    out: list[LedgerEntry] = []
    for raw in entries:
        e = dict(raw)
        kind = e.get("type")
        if kind == "time":
            continue
        e["at"] = end
        if kind == "event":
            for f in ("actors", "affected"):
                if f in e:
                    e[f] = _js(x for x in _ids(e[f]) if named(x))
            aud = audience(said.get(str(e.get("title")), ""), rt)
            model = e.get("knownTo", PUBLIC)
            if aud is not None and aud != PUBLIC:
                extra = [] if model == PUBLIC else _ids(model)
                e["knownTo"] = _js(sorted(set(aud) | set(_ids(e.get("actors"))) | set(extra)))
            if isinstance(e.get("knownTo"), list):
                e["knownTo"] = _js(x for x in _ids(e["knownTo"]) if named(x) or x in players)
        elif kind == "learn":
            who = [x for x in _ids(e.get("who")) if named(x)]
            if not who:
                continue
            e["who"] = _js(who)
        elif kind in ("consequence", "grudge"):
            doers = _ids(e.get("by")) + _ids(e.get("holder"))
            if set(doers) & players:
                continue
        out.append(e)
    return out
