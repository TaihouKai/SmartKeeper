"""NPC 先想再动：挑出这回合要先想一想的 NPC，按场景分组，把内核想好的盘算写成给裁定看的文字。

想本身是叙事内核准备好的一次模型调用（`deliberate.*`）；每个人只按账本里他自己知道的事去想，由内核保证。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence

from pydantic import JsonValue

_SURFACE = {"say": "会说出口", "show": "露在脸上", "keep": "藏在心里"}
_SURE = {"low": "不太确定", "mid": "有几分把握", "high": "很确定"}


def npc_groups(
    seen: Mapping[str, Sequence[str]], players: set[str], also: Iterable[str] = ()
) -> list[list[str]]:
    """要先想一想的 NPC，按场景分组。

    seen：活着的 NPC → 他此刻察觉得到的实体。要想的：察觉得到玩家角色的，加上 also 里的（玩家行动指向的、
    身上有到时候了的后果要做的；不在 seen 里的不算，死了或者不是 NPC）。彼此察觉得到、或察觉得到同一个
    玩家角色的算一组。"""
    picked = sorted({n for n, s in seen.items() if set(s) & players} | (set(also) & set(seen)))
    parent = {n: n for n in picked}

    def root(n: str) -> str:
        while parent[n] != n:
            parent[n] = parent[parent[n]]
            n = parent[n]
        return n

    for i, a in enumerate(picked):
        for b in picked[i + 1 :]:
            sa, sb = set(seen[a]), set(seen[b])
            if b in sa or a in sb or sa & sb & players:
                parent[root(a)] = root(b)
    groups: dict[str, list[str]] = {}
    for n in picked:
        groups.setdefault(root(n), []).append(n)
    return sorted(groups.values())


def _dicts(v: JsonValue) -> list[dict[str, JsonValue]]:
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def moment_text(
    knowledge: Mapping[str, Mapping[str, JsonValue]], name: Callable[[str], str]
) -> str:
    """他们此刻面对的局面（knowledge：NPC → 引擎算的他自己知道的，见 engine.npc_knowledge）。"""
    out: list[str] = []
    for npc, k in knowledge.items():
        if not out:
            out.append(f"现在：{k.get('now')}")
        here = [x for x in _dicts(k.get("seen")) if x.get("here_now")]
        out.append(f"\n【{name(npc)}】此刻察觉到的人：" + ("" if here else "没有"))
        for x in here:
            dist = f"，约 {x.get('distance_m')} 米" if x.get("distance_m") is not None else ""
            out.append(f"- {x.get('looks') or '（看不清样子）'}{dist}")
        away = [x for x in _dicts(k.get("seen")) if not x.get("here_now")]
        if away:
            out.append(f"{name(npc)}见过、此刻不在跟前的人：")
            out += [
                f"- {x.get('looks') or '（看不清样子）'}（最近一次：{x.get('last_seen')}）"
                for x in away
            ]
        for t in _dicts(k.get("talks")):
            lines = t.get("lines")
            said = (
                "\n".join(f"  {x}" for x in lines if isinstance(x, str))
                if isinstance(lines, list)
                else ""
            )
            out.append(
                f"{name(npc)}之前和这个人说过话（{t.get('with') or '看不清样子'}）：\n{said}"
            )
    return "\n".join(out).strip()


def minds_text(minds: Sequence[JsonValue], name: Callable[[str], str]) -> str:
    """裁定看的 NPC 盘算。"""
    out: list[str] = []
    for m in _dicts(list(minds)):
        who = str(m.get("who"))
        out.append(f"### {name(who)}")
        if m.get("wants"):
            out.append(f"- 要什么：{m.get('wants')}")
        if m.get("move"):
            out.append(f"- 打算怎么做：{m.get('move')}")
        if m.get("next"):
            out.append(f"- 别人有反应时：{m.get('next')}")
        for r in _dicts(m.get("reads")):
            how = _SURFACE.get(str(r.get("surface")), str(r.get("surface")))
            bits = [how]
            if r.get("sure"):
                bits.append(_SURE.get(str(r.get("sure")), str(r.get("sure"))))
            if r.get("basis"):
                bits.append(f"因为{r.get('basis')}")
            if r.get("purpose"):
                bits.append(f"说出来是为了{r.get('purpose')}")
            out.append(f"- 看出：{r.get('what')}（{'；'.join(bits)}）")
    return "\n".join(out)
