"""记账员和后果推演：读一回合的裁定，记进故事账本（发生的事、起因、谁知道、状况），再推出这些事会引出什么。

读文字、出条目、推后果的都是叙事内核准备好的一次模型调用（`read.*`、`foresee.*`），时间由回合定、文字里没写到的人
不收，内核自己管。这里只做代码能做、内核不知道的事：
- 把裁定拼成按受众分段的文字（只有某些角色知道 / 所有人都知道 / 只有主持人知道）；
- 谁知道一件事，按它的原句出现在哪一段由代码定（模型只能再加人）；
- 玩家的角色不会被安排“将要做的事”（玩家自己决定）。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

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


def _ids(v: JsonValue) -> list[str]:
    if isinstance(v, str):
        return [v]
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []


def _js(xs: Iterable[str]) -> JsonValue:
    return list[JsonValue](xs)


def gate(entries: Sequence[LedgerEntry], rt: RoundText, players: set[str]) -> list[LedgerEntry]:
    """记账员读出的条目把关（见模块说明）。players：玩家控制的实体。"""
    out: list[LedgerEntry] = []
    for raw in entries:
        e = dict(raw)
        kind = e.get("type")
        if kind == "event":
            aud = audience(str(e.get("quote") or ""), rt)
            if aud == PUBLIC:
                e["knownTo"] = PUBLIC
            elif aud is not None:
                model = e.get("knownTo", PUBLIC)
                extra = [] if model == PUBLIC else _ids(model)
                e["knownTo"] = _js(sorted(set(aud) | set(_ids(e.get("actors"))) | set(extra)))
        elif _plans_for(e, players):
            continue
        out.append(e)
    return out


def gate_consequences(entries: Sequence[LedgerEntry], players: set[str]) -> list[LedgerEntry]:
    """后果推演的条目把关：要玩家的角色去做的后果去掉，只被去掉的后果用到的新人物也去掉。"""
    kept = [e for e in entries if not _plans_for(e, players)]
    used = {
        x
        for e in kept
        if e.get("type") != "entity"
        for k in ("by", "to", "informs")
        for x in _ids(e.get(k))
    }
    out: list[LedgerEntry] = []
    for e in kept:
        ent = e.get("entity")
        if e.get("type") == "entity" and isinstance(ent, dict) and ent.get("id") not in used:
            continue
        out.append(e)
    return out


def _plans_for(e: LedgerEntry, players: set[str]) -> bool:
    """一条还没了结的“将要做的事”（后果、仇）要玩家的角色去做。"""
    if e.get("type") not in ("consequence", "grudge") or e.get("over"):
        return False
    return bool(set(_ids(e.get("by")) + _ids(e.get("holder"))) & players)
