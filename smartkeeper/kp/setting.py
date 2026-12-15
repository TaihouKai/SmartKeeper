"""设定图谱：把叙事内核按文字取到的设定（`query.inPlay`）写成给裁定看的一节，回合结束时算下一回合还算数的节点。

取哪些节点、为什么在场、延续几回合，都由内核按文字决定；这里只管写成文字和接上前后回合。
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass

from pydantic import JsonValue

# 一段文字按意思读到的设定（内核 touch 的结果）：(touched [{node, words}], unmeant [节点])
type Touch = tuple[list[JsonValue], list[str]]


@dataclass(frozen=True)
class Said:
    """一段要按意思读设定的文字。owners：文字可能写到其所有物的人（在场的人）；fights：最多把故事里几场交手（先例）
    列为候选（玩家写的给几场，裁定、剧本、角色卡不给）。"""

    text: str
    owners: tuple[str, ...] = ()
    fights: int = 0


def touch_key(text: str) -> str:
    """记 touch 结果用的键：文字的摘要（同一段文字只读一次）。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


def merge_touches(
    reads: Sequence[Touch | None], named: Callable[[], Sequence[Collection[str]]]
) -> tuple[list[JsonValue], list[str]]:
    """几段文字各自按意思读到的合起来，给内核 inPlay 的 touched 和 unmeant。touched 按节点去重（先到的为准）。
    “名字在这里是别的意思”只对那一段文字成立：一个节点只有在提到它名字的每一段里都是别的意思、也没有哪一段按意思
    牵涉到它时，才算没提到。named：每段文字按名字认出的节点（只在有 unmeant 时才问）。"""
    touched: list[JsonValue] = []
    seen: set[str] = set()
    for r in reads:
        for t in r[0] if r else []:
            node = str(t.get("node")) if isinstance(t, dict) else ""
            if node and node not in seen:
                seen.add(node)
                touched.append(t)
    cand = list(dict.fromkeys(u for r in reads if r for u in r[1] if u not in seen))
    if not cand:
        return touched, []
    by_text = named()
    unmeant = [
        u
        for u in cand
        if all(u in (r[1] if r else ()) for r, n in zip(reads, by_text, strict=True) if u in n)
    ]
    return touched, unmeant


_KIND = {
    "concept": "概念",
    "rule": "规律",
    "ability": "能力",
    "precedent": "先例",
    "danger": "危险",
}


def _dicts(v: JsonValue) -> list[dict[str, JsonValue]]:
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def _why(tie: Mapping[str, JsonValue], names: Mapping[str, str], who: Callable[[str], str]) -> str:
    how = tie.get("how")
    if how == "named":
        return f"文字提到「{tie.get('words')}」"
    if how == "meant":
        return f"文字说的「{tie.get('words')}」就是这个（没写名字）"
    if how == "carried":
        return "前几回合提到过，还在场"
    if how == "is":
        return f"{who(str(tie.get('who')))}{tie.get('label') or '是'}这个"
    if how == "link":
        src = names.get(str(tie.get("from")), str(tie.get("from")))
        label = tie.get("label") or "相关"
        # 连线的标签有动词也有名词（受制于、要害），用箭头写，不拼句子
        return f"「{src}」—{label}→这条" if not tie.get("inward") else f"这条—{label}→「{src}」"
    return ""


def reading_text(
    reading: Mapping[str, JsonValue], who: Callable[[str], str], given: Collection[str] = ()
) -> str:
    """裁定看的设定：每个节点的名字、种类、为什么在场，全文（远一些的只有一句要点）。given：上文已经给过全文的
    节点，这里只写名字和为什么在场。"""
    nodes = _dicts(reading.get("nodes"))
    names = {str(n.get("id")): str(n.get("name")) for n in nodes}
    out: list[str] = []
    for n in nodes:
        if str(n.get("id")) in given:
            tie = n.get("tie")
            why = _why(tie, names, who) if isinstance(tie, dict) else ""
            out.append(f"### {n.get('name')}（{why}；全文见上面）")
            continue
        kind = _KIND.get(str(n.get("kind")), str(n.get("kind")))
        owner = n.get("owner")
        mine = f"，{who(str(owner))}的" if isinstance(owner, str) else ""
        tie = n.get("tie")
        why = _why(tie, names, who) if isinstance(tie, dict) else ""
        out.append(f"### {n.get('name')}（{kind}{mine}；{why}）")
        premise = n.get("premise")
        if isinstance(premise, str) and premise.strip():
            # 只在某些条件下成立的设定：条件跟着节点走，整条还是只有要点都给
            out.append(f"前提：{premise.strip()}")
        text = n.get("text") if n.get("full") and n.get("text") else n.get("gist")
        out.append(str(text or "").strip())
        for p in _dicts(n.get("parts")):
            out.append(f"- {p.get('part')}：{p.get('text')}")
    return "\n".join(out).strip()


def alike_text(reaches: Sequence[JsonValue], names: Mapping[str, str]) -> str:
    """别人的同类交手：内核 reach（alike）给的先例里，这里没有一个人在场的那些，每条写名字、同类在哪、全文。
    几组交手找到同一条只写一次。"""
    out: list[str] = []
    seen: set[str] = set()
    for got in reaches:
        nodes = _dicts(got.get("nodes")) if isinstance(got, dict) else []
        for n in nodes:
            shared = n.get("alike")
            nid = str(n.get("id"))
            if not isinstance(shared, list) or nid in seen:
                continue
            seen.add(nid)
            like = "、".join(names.get(str(x), str(x)) for x in shared)
            out.append(f"### {n.get('name')}（同类之处：{like}）")
            text = n.get("text") if n.get("full") and n.get("text") else n.get("gist")
            out.append(str(text or "").strip())
    return "\n".join(out).strip()


def given(reading: Mapping[str, JsonValue]) -> list[JsonValue]:
    """记下来的“给了哪些节点”：id、名字、为什么在场。"""
    return [
        {"id": n.get("id"), "name": n.get("name"), "tie": n.get("tie")}
        for n in _dicts(reading.get("nodes"))
    ]


def after_args(
    reading: Mapping[str, JsonValue], reply_named: Sequence[str], turns: int
) -> dict[str, JsonValue]:
    """内核 inPlayAfter 的参数：这回合文字提到的节点留下；延续来的、裁定又提到了的重新算起（again）；裁定提到、
    这回合没给的（raised）下一回合在场。"""
    named = [str(n.get("node")) for n in _dicts(reading.get("named"))]
    carried = _dicts(reading.get("carried"))
    was = {str(c.get("node")) for c in carried}
    shown = {str(n.get("id")) for n in _dicts(reading.get("nodes"))}
    reply = list(dict.fromkeys(reply_named))
    return {
        "named": list[JsonValue](named),
        "carried": list[JsonValue](carried),
        "again": [x for x in reply if x in was],
        "raised": [x for x in reply if x not in shown and x not in named],
        "turns": turns,
    }
