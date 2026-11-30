# pyright: reportUnknownMemberType=false
# （reportlab 的类型标注不全：参数是 Unknown 的方法一律报错，这个文件里关掉这一项）
"""一局的经过导出成 PDF：给人读的“发生了什么”（管理台用，看得到全部玩家）。

内容全部取自事件日志，不调模型：
- 序幕：开场广播、每个玩家的开场私信；
- 每一轮：KP 的公开消息，每个玩家这一轮的行动（最后确认的那份声明、当场生效的开关和小事）和 KP 给他的结果；
- 一张简略的静态地图：各玩家的角色每轮结束时在哪，连成走过的路；起了名字的地点、故事里提到的地物标上名字。

消息里的链接标记（@[代号](ref)、[地点](place:…)）只留文字。界面文字取自前端的翻译表（web/messages.py）。
分两步：collect 把事件整理成要印的内容（纯数据，好测），render 用 reportlab 排版。
"""

from __future__ import annotations

import io
import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Literal, cast
from xml.sax.saxutils import escape

from pydantic import JsonValue

from smartkeeper.contracts import KP, Event, MapData, MapFeature, NotFound, Player, Round, Rules
from smartkeeper.engine import Engine, split_front_matter
from smartkeeper.web import sheetpdf
from smartkeeper.web.sheetpdf import ACCENT, INK, LINE, MUTED, PANEL, Card, register_fonts

# ---------------- 要印的内容 ----------------

BeatKind = Literal["action", "instant", "dice", "result", "pending"]


@dataclass
class Beat:
    kind: BeatKind
    text: str


@dataclass
class Part:
    """一个玩家在一段里的戏份。"""

    player: str
    cast: str  # 他的角色名
    color: int  # 第几个玩家（地图上的颜色）；NPC 是 -1
    beats: list[Beat] = field(default_factory=list[Beat])


@dataclass
class Chapter:
    title: str
    when: str = ""
    public: list[str] = field(default_factory=list[str])  # KP 的公开消息
    parts: list[Part] = field(default_factory=list[Part])


@dataclass
class Trail:
    color: int
    names: str  # 走同一条路的角色（例如骑在一起的）
    points: list[tuple[float, float]]


@dataclass
class Sketch:
    box: tuple[float, float, float, float]  # minx, miny, maxx, maxy（米）
    features: list[MapFeature]
    trails: list[Trail]
    labels: list[tuple[str, float, float]]  # 地点、提到的地物
    attribution: str = ""


@dataclass
class Story:
    title: str
    subtitle: str
    cast: list[tuple[int, str, str]]  # (颜色, 玩家, 角色)
    chapters: list[Chapter]
    sketch: Sketch | None
    cards: list[tuple[str, Card]] = field(default_factory=list[tuple[str, Card]])  # (玩家, 角色卡)


_MENTION = re.compile(r"@\[([^\]]*)\]\(([^)]*)\)")
_LINK = re.compile(r"\[([^\]]*)\]\((?:place|feature):([^)]*)\)")
_TOKEN = re.compile(r"\{\{place:([^}]*)\}\}")
_FEATURE = re.compile(r"\]\(feature:([^)]+)\)")


def plain(text: str) -> str:
    """链接标记只留文字：@[代号](ref) -> 代号，[名字](place:…) -> 名字，{{place:名字}} -> 名字。"""
    text = _MENTION.sub(lambda m: m.group(1), text)
    text = _LINK.sub(lambda m: m.group(1), text)
    return _TOKEN.sub(lambda m: m.group(1), text).strip()


def _obj(v: Any) -> dict[str, Any]:
    return cast(dict[str, Any], v) if isinstance(v, dict) else {}


def _text(e: Event) -> str:
    v = e.payload.get("text")
    return plain(v) if isinstance(v, str) else ""


def _to(e: Event) -> str | None:
    """只给一个玩家看的事件是给谁的。"""
    ps = e.visibility.players
    return ps[0] if e.visibility.kind == "players" and len(ps) == 1 else None


def start_time(scenario_public: str) -> datetime | None:
    """剧本写的开场时刻（start_time）；没写或写坏了是 None。"""
    raw = split_front_matter(scenario_public)[0].get("start_time")
    try:
        return datetime.fromisoformat(str(raw)) if raw else None
    except ValueError:
        return None


def clock(start: datetime | None, words: Mapping[str, str]) -> Callable[[int], str]:
    """游戏内第几秒写成钟点：有开场时刻就是“2月3日 23:08”，没有就是“开局后 1:08:00”。"""

    def at(seconds: int) -> str:
        if start is None:
            h, rest = divmod(max(0, seconds), 3600)
            return words["story.elapsed"].replace("{t}", f"{h}:{rest // 60:02d}:{rest % 60:02d}")
        t = start + timedelta(seconds=seconds)
        return (
            words["story.date"]
            .replace("{m}", str(t.month))
            .replace("{d}", str(t.day))
            .replace("{mon}", t.strftime("%b"))
            .replace("{hm}", t.strftime("%H:%M"))
        )

    return at


def _name(state: Mapping[str, JsonValue], eid: str) -> str:
    ent = _obj(_obj(state.get("entities")).get(eid))
    return str(_obj(ent.get("sheet")).get("name") or "") or eid


def _controls(state: Mapping[str, JsonValue], pid: str) -> list[str]:
    raw = _obj(state.get("controls")).get(pid)
    return [str(x) for x in cast(list[Any], raw)] if isinstance(raw, list) else []


def _num(x: object) -> str:
    return f"{round(x, 2):g}" if isinstance(x, int | float) else "?"


def dice_line(row: Mapping[str, JsonValue], words: Mapping[str, str]) -> str:
    """一次掷骰写成一行（和玩家界面上同样的写法：谁、什么检定、点数、总数、结果、命中没有）。"""
    rolls = row.get("rolls")
    p = {
        "who": str(row.get("who") or ""),
        "what": str(row.get("what") or "") or words["dice.unnamed"],
        "dice": words["dice.sep"].join(_num(x) for x in cast(list[Any], rolls))
        if isinstance(rolls, list)
        else "",
        "total": _num(row.get("total")),
    }

    def fill(key: str, extra: Mapping[str, str] | None = None) -> str:
        out = words[key]
        for k, v in {**p, **(extra or {})}.items():
            out = out.replace("{" + k + "}", v)
        return out

    if row.get("kind") == "effect":
        return fill("dice.damage" if row.get("op") == "damage" else "dice.effect")
    result, success, hit = row.get("result"), row.get("success"), row.get("hit")
    tail = (
        fill("dice.result", {"result": str(result)})
        if result
        else words["dice.success"]
        if success is True
        else words["dice.failure"]
        if success is False
        else ""
    )
    tail += words["dice.hit"] if hit is True else words["dice.miss"] if hit is False else ""
    if row.get("against"):
        tail += fill("dice.against", {"result": str(row.get("against"))})
    kind = row.get("kind")
    key = "dice.defense" if kind == "defense" else "dice.save" if kind == "save" else "dice.check"
    return fill(key, {"tail": tail})


type Rolls = Mapping[int, Sequence[tuple[str | None, Mapping[str, JsonValue]]]]


def collect(
    *,
    events: Sequence[Event],
    rounds: Sequence[Round],
    players: Sequence[Player],
    cast_names: Mapping[str, str],
    at: Callable[[int], str],
    words: Mapping[str, str],
    rolls: Rolls | None = None,
) -> list[Chapter]:
    """按轮整理：序幕（第 0 轮的开场广播、开场私信），然后每一轮的公开消息和每个玩家的戏份。
    events 是全部事件（KP 视角），cast_names：玩家 -> 他的角色名；
    rolls：轮次 -> (玩家 id 或 None 表示 NPC, 一次掷骰)，掷骰放在结果前面。"""
    order = {p.id: i for i, p in enumerate(players)}
    by_round: dict[int, list[Event]] = {}
    for e in events:
        by_round.setdefault(e.round_no, []).append(e)
    known = {r.no: r for r in rounds}
    chapters: list[Chapter] = []
    for no in sorted(set(by_round) | set(known)):
        evs = sorted(by_round.get(no, []), key=lambda x: x.seq)
        r = known.get(no)
        if no == 0:
            ch = Chapter(title=words["story.prologue"], when=at(0))
        else:
            when = ""
            if r is not None:
                end = r.ended_second
                when = at(r.started_second) + (
                    f" – {at(end)}" if end is not None and end != r.started_second else ""
                )
            ch = Chapter(title=words["story.round"].replace("{n}", str(no)), when=when)
        beats: dict[str, list[tuple[int, Beat]]] = {}
        last_action: dict[str, int] = {}
        for e in evs:
            if e.type == "action_declared" and e.actor in order:
                last_action[e.actor] = e.seq
        for e in evs:
            text = _text(e)
            to = _to(e)
            if e.type == "broadcast" and e.actor == KP and text:
                ch.public.append(text)
            elif e.type == "action_declared" and e.actor in order:
                if last_action[e.actor] == e.seq and text:
                    beats.setdefault(e.actor, []).append((e.seq, Beat("action", text)))
            elif e.type in ("feedback", "pm_kp") and to in order and text:
                # 开场私信、每轮的结果；平时和 KP 的聊天不算经过
                if e.type == "pm_kp" and e.payload.get("kind") != "opening":
                    continue
                beats.setdefault(to, []).append((e.seq, Beat("result", text)))
            elif e.type == "instant_result" and to in order:
                action = plain(str(e.payload.get("action") or ""))
                if action:
                    beats.setdefault(to, []).append((e.seq, Beat("action", action)))
                if text:
                    beats.setdefault(to, []).append((e.seq, Beat("result", text)))
            elif e.type == "instant_used" and to in order:
                on = e.payload.get("on")
                key = (
                    "story.toggle_on"
                    if on is True
                    else "story.toggle_off"
                    if on is False
                    else "story.toggle"
                )
                line = (
                    words[key]
                    .replace("{who}", str(e.payload.get("name") or ""))
                    .replace("{entry}", str(e.payload.get("entry") or ""))
                )
                beats.setdefault(to, []).append((e.seq, Beat("instant", line)))
        dice: dict[str | None, list[Beat]] = {}
        for pid, row in (rolls or {}).get(no, ()):
            if pid is None or pid in order:
                dice.setdefault(pid, []).append(Beat("dice", dice_line(row, words)))
        who: set[str] = set(beats) | {x for x in dice if x is not None}
        for pid in sorted(who, key=order.__getitem__):
            got = [b for _, b in sorted(beats.get(pid, []), key=lambda x: x[0])]
            # 掷骰（裁定时掷的）放在这一轮的结果前面
            at_result = next((i for i, b in enumerate(got) if b.kind == "result"), len(got))
            got[at_result:at_result] = dice.get(pid, [])
            if got and got[-1].kind != "result" and (r is None or r.status != "published"):
                got.append(Beat("pending", words["story.pending"]))
            p = players[order[pid]]
            ch.parts.append(
                Part(
                    player=p.display_name, cast=cast_names.get(pid, ""), color=order[pid], beats=got
                )
            )
        if dice.get(None):
            ch.parts.append(Part(player=words["story.npcs"], cast="", color=-1, beats=dice[None]))
        if ch.public or ch.parts:
            chapters.append(ch)
    return chapters


# ---------------- 地图 ----------------


def trails(states: Sequence[Mapping[str, JsonValue]], players: Sequence[Player]) -> list[Trail]:
    """每个玩家的每个角色依次在哪（相邻的同一处只记一次）；走的路一模一样的角色合成一条（例如骑在一起）。"""
    out: list[Trail] = []
    for i, p in enumerate(players):
        eids: list[str] = []
        for s in states:
            eids += [x for x in _controls(s, p.id) if x not in eids]
        paths: dict[tuple[tuple[float, float], ...], list[str]] = {}
        for eid in eids:
            pts: list[tuple[float, float]] = []
            name = ""
            for s in states:
                ent = _obj(_obj(s.get("entities")).get(eid))
                pos = _obj(ent.get("pos"))
                x, y = pos.get("x"), pos.get("y")
                if not isinstance(x, int | float) or not isinstance(y, int | float):
                    continue
                name = _name(s, eid)
                pt = (float(x), float(y))
                if not pts or math.dist(pts[-1], pt) > 0.5:
                    pts.append(pt)
            if pts:
                paths.setdefault(tuple(pts), []).append(name)
        out += [Trail(color=i, names="、".join(ns), points=list(k)) for k, ns in paths.items()]
    return out


def _feature_box(f: MapFeature) -> tuple[float, float, float, float] | None:
    pts = (
        list(f.polygon[0])
        if f.polygon
        else list(f.line)
        if f.line
        else [f.point]
        if f.point
        else []
    )
    if not pts:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def _anchor(f: MapFeature) -> tuple[float, float] | None:
    if f.point is not None:
        return f.point
    ring = f.polygon[0] if f.polygon else f.line
    if not ring:
        return None
    return sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring)


MIN_SIDE = 250.0  # 地图最少画这么大（米）


def sketch(
    m: MapData,
    paths: Sequence[Trail],
    places: Sequence[tuple[str, float, float]],
    mentioned: Sequence[str],
) -> Sketch | None:
    """画哪一块：角色走过的地方四周留些空（最少 MIN_SIDE 见方），不超出地图；没人走过就画整张地图。"""
    pts = [p for t in paths for p in t.points]
    mx0, my0, mx1, my1 = m.bounds
    if not pts and not m.features:
        return None
    if pts:
        x0, y0 = min(p[0] for p in pts), min(p[1] for p in pts)
        x1, y1 = max(p[0] for p in pts), max(p[1] for p in pts)
        pad = max(60.0, 0.25 * max(x1 - x0, y1 - y0))
        x0, y0, x1, y1 = x0 - pad, y0 - pad, x1 + pad, y1 + pad
        for lo, hi, axis in ((x0, x1, 0), (y0, y1, 1)):
            if hi - lo < MIN_SIDE:
                c = (lo + hi) / 2
                lo, hi = c - MIN_SIDE / 2, c + MIN_SIDE / 2
            if axis == 0:
                x0, x1 = lo, hi
            else:
                y0, y1 = lo, hi
        if m.features:  # 不超出地图（地图比要画的还小时整张都画）
            x0, x1 = _clamp(x0, x1, mx0, mx1)
            y0, y1 = _clamp(y0, y1, my0, my1)
    else:
        x0, y0, x1, y1 = mx0, my0, mx1, my1
    box = (x0, y0, x1, y1)

    def inside(b: tuple[float, float, float, float]) -> bool:
        return b[0] <= x1 and b[2] >= x0 and b[1] <= y1 and b[3] >= y0

    feats = [f for f in m.features if (fb := _feature_box(f)) is not None and inside(fb)]
    labels = [(n, x, y) for n, x, y in places if x0 <= x <= x1 and y0 <= y <= y1]
    taken = {n for n, _, _ in labels}
    for fid in mentioned:
        f = m.feature(fid)
        a = _anchor(f) if f is not None else None
        if f is None or a is None or not f.name or f.name in taken:
            continue
        if x0 <= a[0] <= x1 and y0 <= a[1] <= y1:
            labels.append((f.name, a[0], a[1]))
            taken.add(f.name)
    return Sketch(
        box=box, features=feats, trails=list(paths), labels=labels, attribution=m.attribution
    )


def _clamp(lo: float, hi: float, mlo: float, mhi: float) -> tuple[float, float]:
    if hi - lo >= mhi - mlo:
        return mlo, mhi
    if lo < mlo:
        return mlo, mlo + (hi - lo)
    if hi > mhi:
        return mhi - (hi - lo), mhi
    return lo, hi


# ---------------- 从引擎取数据 ----------------


def words_for(messages: Mapping[str, Mapping[str, str]], lang: str) -> dict[str, str]:
    table = messages.get(lang) or messages.get("zh") or {}
    keys = [k for k in (messages.get("zh") or {}) if k.startswith(("story.", "dice."))]
    # 角色卡那部分要的字（pdf.*、技能效果的 ex.*）
    return sheetpdf.words_for(messages, lang) | {k: table.get(k, k) for k in keys}


def _title(scenario_public: str) -> str:
    body = split_front_matter(scenario_public)[1]
    return next((ln[2:].strip() for ln in body.splitlines() if ln.startswith("# ")), "")


def build(e: Engine, rules: Rules, game_id: str, words: Mapping[str, str], today: date) -> Story:
    g = e.game(game_id)
    players = e.players(game_id)
    events = e.view_for(game_id, KP)
    rounds = e.rounds(game_id) if g.current_round else []
    now = e.world_state(game_id)
    cast_names = {p.id: "、".join(_name(now, x) for x in _controls(now, p.id)) for p in players}
    at = clock(start_time(g.scenario_public), words)
    rolls = {r.no: e.round_rolls(game_id, r.no) for r in rounds if r.status == "published"}
    chapters = collect(
        events=events,
        rounds=rounds,
        players=players,
        cast_names=cast_names,
        at=at,
        words=words,
        rolls=rolls,
    )
    # 角色卡：和玩家自己导出的一样（他提交的那套卡，数值按现在的钟点算）
    pack = e.rulepack(game_id)
    cards: list[tuple[str, Card]] = []
    for p in players:
        if not cast_names[p.id]:
            continue
        try:
            subs = e.submitted_character(p.id)
        except NotFound:
            continue
        sheets = [(x.template, x.sheet.model_dump(mode="json", by_alias=True)) for x in subs]
        built = sheetpdf.build_cards(rules, pack, sheets, e.sheet_clock(game_id), words)
        cards += [(p.display_name, c) for c in built]
    # 地图：开场后、每轮发布后、现在的位置
    states: list[Mapping[str, JsonValue]] = []
    opened = next((x.seq for x in events if x.type == "round_opened"), None)
    if opened is not None:
        states.append(e.rebuild_state(game_id, opened))
    states += [e.world_state(game_id, r.no) for r in rounds if r.snapshot is not None]
    states.append(now)
    paths = trails(states, players) if opened is not None else []
    named = _obj(now.get("places"))
    places = [
        (str(_obj(v).get("name") or ""), float(pos["x"]), float(pos["y"]))
        for v in named.values()
        if isinstance((pos := _obj(_obj(v).get("pos"))).get("x"), int | float)
        and isinstance(pos.get("y"), int | float)
        and _obj(v).get("name")
    ]
    mentioned: list[str] = []
    for x in events:
        t = x.payload.get("text")
        if isinstance(t, str):
            mentioned += [f for f in _FEATURE.findall(t) if f not in mentioned]
    sk = sketch(e.map_data(game_id), paths, places, mentioned)
    upto = (
        words["story.ended"]
        if g.status == "ended"
        else words["story.upto"].replace("{n}", str(g.current_round))
        if g.current_round
        else words["story.not_started"]
    )
    subtitle = " · ".join(
        x
        for x in (
            _title(g.scenario_public),
            pack.world.name,
            upto,
            words["story.exported"].replace("{d}", today.isoformat()),
        )
        if x
    )
    return Story(
        title=g.name,
        subtitle=subtitle,
        # 没有角色的玩家（作废的邀请、没建完卡的）不列
        cast=[
            (i, p.display_name, cast_names[p.id]) for i, p in enumerate(players) if cast_names[p.id]
        ],
        chapters=chapters,
        sketch=sk,
        cards=cards,
    )


def export(
    e: Engine,
    rules: Rules,
    game_id: str,
    messages: Mapping[str, Mapping[str, str]],
    lang: str,
) -> bytes:
    words = words_for(messages, lang)
    return render(build(e, rules, game_id, words, date.today()), words)


# ---------------- 排版 ----------------

# 每个玩家一种颜色（地图上的路、登场人物前的色块）
PALETTE = (
    "#1f5fbf",
    "#c0392b",
    "#2e8b57",
    "#8e44ad",
    "#d35400",
    "#16a085",
    "#b7950b",
    "#5d6d7e",
)
MAP_BG = "#f6f4ef"
BUILDING = "#dcd6ca"
BUILDING_EDGE = "#c9c2b4"
ROAD = "#ffffff"
ROAD_EDGE = "#cfc8ba"
PARK = "#d6e6c8"
WATER = "#c8dcef"


def color_of(i: int) -> str:
    return PALETTE[i % len(PALETTE)]


def _p(text: str) -> str:
    return escape(text).replace("\n", "<br/>")


def _nice(meters: float) -> float:
    """比例尺的长度：不超过 meters 的 1、2、5 × 10^n。"""
    if meters <= 0:
        return 1.0
    base = 10 ** math.floor(math.log10(meters))
    return max(s * base for s in (1, 2, 5) if s * base <= meters)


def render(story: Story, words: Mapping[str, str]) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.platypus import (
        CondPageBreak,
        Flowable,
        KeepTogether,
        PageBreak,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )
    from reportlab.platypus.tableofcontents import TableOfContents

    regular, bold = register_fonts()

    def style(name: str, **kw: Any) -> ParagraphStyle:
        base: dict[str, Any] = {
            "fontName": regular,
            "fontSize": 10,
            "leading": 15.5,
            "textColor": colors.HexColor(INK),
            "wordWrap": "CJK",
        }
        return ParagraphStyle(name, **(base | kw))

    title_s = style("title", fontName=bold, fontSize=22, leading=28)
    part_s = style(
        "part", fontName=bold, fontSize=18, leading=24, textColor=colors.HexColor(ACCENT)
    )
    sub_s = style("sub", fontSize=9, textColor=colors.HexColor(MUTED), spaceAfter=10)
    h2 = style("h2", fontName=bold, fontSize=13, leading=17, textColor=colors.HexColor(ACCENT))
    when_s = style("when", fontSize=8.5, leading=11, textColor=colors.HexColor(MUTED))
    who_s = style("who", fontName=bold, fontSize=10.5, leading=15, spaceBefore=4)
    public_s = style("public", fontSize=10, leading=15.5)
    action_s = style(
        "action", fontSize=9, leading=13.5, textColor=colors.HexColor(MUTED), leftIndent=10
    )
    instant_s = style(
        "instant", fontSize=8.5, leading=12, textColor=colors.HexColor(MUTED), leftIndent=10
    )
    result_s = style("result", leftIndent=10, spaceAfter=2)
    small = style("small", fontSize=8, leading=11, textColor=colors.HexColor(MUTED))
    legend_s = style("legend", fontSize=9, leading=13)

    page_w, page_h = A4
    margin = 16 * mm
    width = page_w - 2 * margin

    # 目录：记下的标题排完时记下页码（要排两遍才知道页码，见 multiBuild），同时加 PDF 书签
    marks: dict[int, tuple[int, str, str]] = {}  # id(标题) -> (层级, 文字, 书签名)

    def mark(f: Flowable, level: int, text: str) -> Flowable:
        marks[id(f)] = (level, text, f"sk{len(marks)}")
        return f

    def part(text: str) -> list[Flowable]:
        """一大节：另起一页，大标题。"""
        rule = Table([[""]], colWidths=[width], rowHeights=[3])
        rule.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 1.6, colors.HexColor(ACCENT))]))
        return [PageBreak(), mark(Paragraph(_p(text), part_s), 0, text), rule, Spacer(1, 8)]

    def heading(text: str, when: str = "", level: int | None = None) -> list[Flowable]:
        rule = Table([[""]], colWidths=[width], rowHeights=[2])
        rule.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.8, colors.HexColor(ACCENT))]))
        head: Flowable = Paragraph(_p(text), h2)
        if when:
            row = Table(
                [[head, Paragraph(_p(when), ParagraphStyle("w", parent=when_s, alignment=2))]],
                colWidths=[width * 0.5, width * 0.5],
            )
            row.setStyle(
                TableStyle(
                    [
                        ("VALIGN", (0, 0), (-1, -1), "BOTTOM"),
                        ("LEFTPADDING", (0, 0), (-1, -1), 0),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
                    ]
                )
            )
            head = row
        if level is not None:
            mark(head, level, text)
        return [CondPageBreak(40 * mm), Spacer(1, 10), head, rule, Spacer(1, 6)]

    def swatch(i: int) -> str:
        return f'<font color="{color_of(i) if i >= 0 else MUTED}">■</font> '

    class MapSketch(Flowable):
        """静态地图：地物铺底，各玩家的路、起点（空心）、现在的位置（实心，标名字），地点的名字。"""

        def __init__(self, sk: Sketch, w: float, max_h: float) -> None:
            super().__init__()
            x0, y0, x1, y1 = sk.box
            bw, bh = x1 - x0, y1 - y0
            h = w * bh / bw
            if h > max_h:  # 太高：按高度缩，左右放宽，比例不变
                h = max_h
                extra = bh * w / h - bw
                x0, x1 = x0 - extra / 2, x1 + extra / 2
            self.sk, self.box = sk, (x0, y0, x1, y1)
            self.w: float = w
            self.h: float = h
            self.width, self.height = w, h
            self.scale = w / (x1 - x0)

        def wrap(self, aW: float, aH: float) -> tuple[float, float]:
            return self.w, self.h

        def xy(self, x: float, y: float) -> tuple[float, float]:
            return (x - self.box[0]) * self.scale, (y - self.box[1]) * self.scale

        def label(self, c: Canvas, text: str, x: float, y: float, size: float, ink: str) -> None:
            """带白边的字：压在地物和路上也看得清。"""
            c.setStrokeColor(colors.white)
            c.setLineWidth(2.2)
            t = c.beginText(x, y)
            t.setFont(bold, size)
            t.setTextRenderMode(1)  # 先描一圈白边
            t.textOut(text)
            t.setTextRenderMode(0)  # 再填字（文字模式会一直留着，要切回来）
            t.setTextOrigin(x, y)
            t.setFillColor(colors.HexColor(ink))
            t.textOut(text)
            c.drawText(t)

        def draw(self) -> None:
            c = self.canv
            w, h = self.w, self.h
            c.saveState()
            frame = c.beginPath()
            frame.rect(0, 0, w, h)
            c.clipPath(frame, stroke=0, fill=0)
            c.setFillColor(colors.HexColor(MAP_BG))
            c.rect(0, 0, w, h, stroke=0, fill=1)
            road_w = max(1.2, min(4.0, 8 * self.scale))
            for kind in ("park", "water", "road", "building"):
                for f in self.sk.features:
                    if f.kind != kind:
                        continue
                    if f.polygon:
                        path = c.beginPath()
                        for ring in f.polygon:
                            pts = [self.xy(*p) for p in ring]
                            path.moveTo(*pts[0])
                            for p in pts[1:]:
                                path.lineTo(*p)
                            path.close()
                        fill = {"park": PARK, "water": WATER}.get(kind, BUILDING)
                        c.setFillColor(colors.HexColor(fill))
                        c.setStrokeColor(
                            colors.HexColor(BUILDING_EDGE if kind == "building" else fill)
                        )
                        c.setLineWidth(0.3)
                        c.drawPath(path, stroke=1, fill=1, fillMode=0)
                    elif f.line and kind == "road":
                        pts = [self.xy(*p) for p in f.line]
                        for ink, lw in ((ROAD_EDGE, road_w + 0.8), (ROAD, road_w)):
                            path = c.beginPath()
                            path.moveTo(*pts[0])
                            for p in pts[1:]:
                                path.lineTo(*p)
                            c.setStrokeColor(colors.HexColor(ink))
                            c.setLineWidth(lw)
                            c.setLineCap(1)
                            c.setLineJoin(1)
                            c.drawPath(path, stroke=1, fill=0)
            # 角色现在的位置旁边写着他们的名字：离得近的地名改写在点的下方，免得叠在一起
            here = [self.xy(*t.points[-1]) for t in self.sk.trails]
            for name, x, y in self.sk.labels:
                px, py = self.xy(x, y)
                c.setFillColor(colors.HexColor(MUTED))
                c.circle(px, py, 1.8, stroke=0, fill=1)
                if any(abs(hx - px) < 30 and abs(hy - py) < 14 for hx, hy in here):
                    tw = c.stringWidth(name, bold, 7)
                    self.label(c, name, px - tw / 2, py - 11, 7, MUTED)
                else:
                    self.label(c, name, px + 3, py + 2, 7, MUTED)
            ends: dict[tuple[int, int], list[Trail]] = {}
            for t in self.sk.trails:
                ink = colors.HexColor(color_of(t.color))
                pts = [self.xy(*p) for p in t.points]
                if len(pts) > 1:
                    path = c.beginPath()
                    path.moveTo(*pts[0])
                    for p in pts[1:]:
                        path.lineTo(*p)
                    c.setStrokeColor(ink)
                    c.setLineWidth(2)
                    c.setLineCap(1)
                    c.setLineJoin(1)
                    c.setDash(4, 2)
                    c.drawPath(path, stroke=1, fill=0)
                    c.setDash()
                    c.setFillColor(colors.white)
                    c.setLineWidth(1.4)
                    c.circle(*pts[0], 3, stroke=1, fill=1)
                end = pts[-1]
                ends.setdefault((round(end[0] / 6), round(end[1] / 6)), []).append(t)
                c.setFillColor(ink)
                c.setStrokeColor(colors.white)
                c.setLineWidth(1)
                c.circle(*end, 3.6, stroke=1, fill=1)
            for group in ends.values():
                t = group[0]
                px, py = self.xy(*t.points[-1])
                self.label(
                    c, "、".join(x.names for x in group), px + 5, py - 3, 8, color_of(t.color)
                )
            # 比例尺、指北
            meters = _nice((self.box[2] - self.box[0]) / 5)
            bar = meters * self.scale
            c.setStrokeColor(colors.HexColor(INK))
            c.setLineWidth(1.2)
            c.line(8, 10, 8 + bar, 10)
            c.line(8, 7, 8, 13)
            c.line(8 + bar, 7, 8 + bar, 13)
            self.label(c, words["story.meters"].replace("{m}", f"{meters:g}"), 8, 15, 7, INK)
            path = c.beginPath()
            path.moveTo(w - 14, h - 22)
            path.lineTo(w - 10, h - 10)
            path.lineTo(w - 6, h - 22)
            path.close()
            c.setFillColor(colors.HexColor(INK))
            c.drawPath(path, stroke=0, fill=1)
            self.label(c, "N", w - 13, h - 32, 7, INK)
            c.restoreState()
            c.setStrokeColor(colors.HexColor(LINE))
            c.setLineWidth(0.6)
            c.rect(0, 0, w, h, stroke=1, fill=0)

    toc = TableOfContents()
    toc.dotsMinLevel = 0
    toc.levelStyles = [
        style("toc0", fontName=bold, fontSize=11, leading=20, leftIndent=0, firstLineIndent=0),
        style("toc1", fontSize=9.5, leading=15, leftIndent=16, firstLineIndent=0),
    ]
    out: list[Flowable] = [
        Paragraph(_p(story.title), title_s),
        Paragraph(_p(story.subtitle), sub_s),
        Spacer(1, 6),
        Paragraph(_p(words["story.contents"]), h2),
        Spacer(1, 4),
        toc,
    ]
    out += part(words["story.overview"])
    if story.cast:
        out += heading(words["story.cast"], level=1)
        rows = [
            [
                Paragraph(swatch(i) + f"<b>{_p(player)}</b>", legend_s),
                Paragraph(_p(chars), legend_s),
            ]
            for i, player, chars in story.cast
        ]
        t = Table(rows, colWidths=[width * 0.3, width * 0.7])
        t.setStyle(
            TableStyle(
                [
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LINEBELOW", (0, 0), (-1, -1), 0.4, colors.HexColor(LINE)),
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("TOPPADDING", (0, 0), (-1, -1), 3),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ]
            )
        )
        out.append(t)
    if story.sketch is not None:
        out += heading(words["story.map"], level=1)
        out.append(MapSketch(story.sketch, width, page_h * 0.5))
        out.append(Spacer(1, 4))
        out.append(Paragraph(_p(words["story.map_hint"]), small))
        if story.sketch.attribution:
            out.append(Paragraph(_p(story.sketch.attribution), small))
    if story.cards:
        out += part(words["story.cards"])
        for n, (player, card) in enumerate(story.cards):
            flows: list[Flowable] = sheetpdf.card_flowables([card], words, player, width)[0]
            mark(flows[0], 1, f"{card.name}（{player}）")
            if n:
                out.append(PageBreak())
            out += flows
    out += part(words["story.story"])
    if not story.chapters:
        out.append(Paragraph(_p(words["story.empty"]), public_s))
    for ch in story.chapters:
        out += heading(ch.title, ch.when, level=1)
        for text in ch.public:
            box = Table([[Paragraph(_p(text), public_s)]], colWidths=[width])
            box.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(PANEL)),
                        ("LEFTPADDING", (0, 0), (-1, -1), 8),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                        ("TOPPADDING", (0, 0), (-1, -1), 6),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                    ]
                )
            )
            out += [box, Spacer(1, 6)]
        for pt in ch.parts:
            head = swatch(pt.color) + f"<b>{_p(pt.player)}</b>"
            if pt.cast:
                head += f'  <font size="9" color="{MUTED}">{_p(pt.cast)}</font>'
            flow: list[Flowable] = [Paragraph(head, who_s)]
            for b in pt.beats:
                if b.kind in ("action", "dice"):
                    word = words["story.action" if b.kind == "action" else "story.dice"]
                    tag = f'<font color="{ACCENT}">{_p(word)}</font>　'
                    flow.append(Paragraph(tag + _p(b.text), action_s))
                elif b.kind == "instant":
                    flow.append(Paragraph(_p(b.text), instant_s))
                elif b.kind == "pending":
                    flow.append(Paragraph(f"<i>{_p(b.text)}</i>", instant_s))
                else:
                    flow.append(Paragraph(_p(b.text), result_s))
            # 名字和第一段放在一起，别把名字留在上一页的最底下
            out.append(KeepTogether(flow[:2]))
            out += flow[2:]
            out.append(Spacer(1, 4))

    title = story.title

    def footer(canvas: Canvas, doc: Any) -> None:
        canvas.saveState()
        canvas.setFont(regular, 8)
        canvas.setFillColor(colors.HexColor(MUTED))
        text = words["pdf.page"].replace("{n}", str(doc.page))
        canvas.drawCentredString(page_w / 2, 9 * mm, f"{title} · {text}")
        canvas.restoreState()

    class Doc(SimpleDocTemplate):
        def afterFlowable(self, flowable: Flowable) -> None:
            m = marks.get(id(flowable))
            if m is None:
                return
            level, text, key = m
            c = self.canv
            c.bookmarkPage(key)
            c.addOutlineEntry(text, key, level=level, closed=False)
            self.notify("TOCEntry", (level, text, self.page, key))

    buf = io.BytesIO()
    doc = Doc(
        buf,
        pagesize=A4,
        leftMargin=margin,
        rightMargin=margin,
        topMargin=14 * mm,
        bottomMargin=16 * mm,
        title=title,
    )
    doc.multiBuild(out, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()
