"""给玩家看的数据形状。玩家永远看不到实体 ID：一律换成他自己的代号引用（ref）。坐标附带经纬度。"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, JsonValue

from smartkeeper.contracts import (
    Event,
    FallView,
    IntelFact,
    Intent,
    Location,
    MapData,
    NameBook,
    Point,
    RideView,
    RulePack,
    StatusValue,
    Talk,
)
from smartkeeper.engine import Engine
from smartkeeper.mapdata import to_lonlat


class LonLatPoint(BaseModel):
    x: float
    y: float
    z: float
    lon: float
    lat: float


_TAG = re.compile(r"</?\s*player_text[^>]*>", re.IGNORECASE)


def _untag(text: str) -> str:
    """模型有时把 prompt 里包玩家文字的标签照抄进细节：显示时去掉。"""
    return _TAG.sub("", text).strip()


def lonlat(m: MapData, p: Point) -> LonLatPoint:
    lon, lat = to_lonlat(m.origin.lon, m.origin.lat, p.x, p.y)
    return LonLatPoint(x=p.x, y=p.y, z=p.z, lon=lon, lat=lat)


# ---------------- 事件 ----------------


class EventOut(BaseModel):
    seq: int
    round_no: int
    type: str
    actor: Literal["kp", "me", "player", "engine", "anonymous"] | None
    actor_name: str | None
    payload: dict[str, JsonValue]
    created_at: str
    # 发生在该玩家自己时间里的哪一刻（游戏内秒数，和 /status 的 game_seconds 同一个基准）；开场之前的没有
    game_seconds: int | None = None


def _intent_to_refs(book: NameBook, raw: JsonValue) -> JsonValue:
    intent = Intent.model_validate(raw)
    return RefIntent.from_intent(book, intent).model_dump(mode="json")


def event_for_player(
    engine: Engine,
    player_id: str,
    e: Event,
    names: dict[str, str],
    book: NameBook,
    seconds: dict[int, int] | None = None,
) -> EventOut:
    """一条事件给这个玩家看的样子。names 是玩家显示名，book 是这个玩家眼里的人（engine.names）。"""
    if seconds is None:
        seconds = engine.event_seconds(e.game_id, player_id, [e.seq])
    if e.type.startswith("talk_"):
        # 对话的内容走 /api/talks；这里不能露出对方是玩家还是 KP 扮演的 NPC
        return EventOut(
            seq=e.seq,
            round_no=0,
            type=e.type,
            actor=None,
            actor_name=None,
            payload={"talk": e.payload.get("talk")},
            created_at=e.created_at.isoformat(),
            game_seconds=seconds.get(e.seq),
        )
    payload = dict(e.payload)
    if e.type == "action_declared" and "intent" in payload:
        payload["intent"] = _intent_to_refs(book, payload["intent"])
    if e.type == "character_approved":
        payload.pop("entities", None)
    if e.type == "character_submitted":
        payload = {}
    if e.type == "intel_gained":
        # 实体 id 不给玩家：换成他的代号
        payload = engine.intel_event_view(e.game_id, player_id, payload, book)
    actor: Literal["kp", "me", "player", "engine", "anonymous"] | None
    name: str | None = None
    if e.actor is None:
        actor = "anonymous" if e.type == "broadcast" else None
    elif e.actor == "kp":
        actor = "kp"
    elif e.actor in ("engine", "admin"):
        actor = "engine"
    elif e.actor == player_id:
        actor, name = "me", names.get(player_id)
    else:
        actor, name = "player", names.get(e.actor, "?")
    return EventOut(
        seq=e.seq,
        round_no=0,  # 玩家看不到回合数：不能从回合切得快慢推断别人在做什么
        type=e.type,
        actor=actor,
        actor_name=name,
        payload=payload,
        created_at=e.created_at.isoformat(),
        game_seconds=seconds.get(e.seq),
    )


# ---------------- 行动意图：实体 ID <-> 玩家的 ref ----------------


class RefTarget(BaseModel):
    kind: Literal["entity", "feature", "point"]
    ref: str | None = None
    id: str | None = None
    point: Point | None = None


class RefItem(BaseModel):
    actor: str
    verb: str
    targets: list[RefTarget] = []
    destination: Location | None = None
    detail: str = ""
    act_seconds: int = 0
    move_seconds: int = 0


class RefClaim(BaseModel):
    text: str
    refs: list[str] = []
    features: list[str] = []


class RefIntent(BaseModel):
    """玩家这一侧的意图：实体一律用 ref 表示。确认提交时原样发回。"""

    items: list[RefItem]
    claims: list[RefClaim] = []
    quotes: list[int] = []
    unresolved: list[str] = []

    @staticmethod
    def from_intent(book: NameBook, intent: Intent) -> RefIntent:
        """以前声明的行动：按“他是谁”写（自己的角色、代号）。当时的气息编号早已作废，不拿现在的气息编号去对。"""

        def ref(eid: str) -> str:
            p = book.known_as(eid)
            return p.ref if p is not None else "?"

        items = [
            RefItem(
                actor=ref(it.actor),
                verb=it.verb,
                targets=[
                    RefTarget(kind="entity", ref=ref(t.id))
                    if t.kind == "entity" and t.id
                    else RefTarget(kind=t.kind, id=t.id, point=t.point)
                    for t in it.targets
                ],
                destination=it.destination,
                detail=_untag(it.detail),
                act_seconds=it.act_seconds,
                move_seconds=it.move_seconds,
            )
            for it in intent.items
        ]
        claims = [
            RefClaim(text=c.text, refs=[ref(e) for e in c.entities], features=list(c.features))
            for c in intent.claims
        ]
        return RefIntent(
            items=items,
            claims=claims,
            quotes=list(intent.quotes),
            unresolved=list(intent.unresolved),
        )


class EchoTarget(BaseModel):
    kind: str
    label: str
    ref: str | None = None
    id: str | None = None
    point: LonLatPoint | None = None


class EchoItem(BaseModel):
    actor_label: str
    verb: str
    targets: list[EchoTarget]
    destination: LonLatPoint | None = None
    destination_label: str | None = None
    detail: str
    move_seconds: int
    act_seconds: int
    entry: str | None = None  # 用的是哪个技能（没用技能是 None）
    when: Literal["after", "before", "during"] = "after"  # 出发前做 / 边走边做 / 按顺序
    after: list[int] = []  # 等这几条（items 里的下标）做完再开始


class ActionEcho(BaseModel):
    """“你的行动被理解为：……，预计耗时……”。按玩家自己的代号回显，地点在地图上标出。

    确认时只发回 parse_id：解析结果（包括 KP 估的耗时）留在服务器上，玩家改不了。
    """

    parse_id: str
    text: str
    items: list[EchoItem]
    unresolved: list[str]
    total_seconds: int  # 各实体按顺序做完自己的条目，取最长的那个
    conflict: str = ""  # 补充文字和界面上点的行动矛盾（KP 写的原因）：不能提交
    instant: bool = False  # 确认后当场出结果（几秒以内、只涉及自己、没人察觉）
    # 确认后会被取消的、还没做完的行动：这些自己的角色有进行中的行动，这次又给了他们新的安排
    replaces: list[str] = []


def echo(
    engine: Engine, game_id: str, player_id: str, text: str, intent: Intent, parse_id: str
) -> ActionEcho:
    m = engine.map_data(game_id)
    book = engine.names(game_id, player_id)

    # 地物的叫法：我知道名字的地点（例如教会所在的楼）优先，其次是地图上的名字；都没有是空，界面上写成“地图上的点”
    named = engine.feature_place_names(game_id, player_id)

    def place_label(fid: str) -> str:
        f = m.feature(fid)
        return named.get(fid) or (f.name if f else "")

    busy = engine.activities(game_id)
    items: list[EchoItem] = []
    for it in intent.items:
        targets: list[EchoTarget] = []
        for t in it.targets:
            if t.kind == "entity" and t.id:
                targets.append(
                    EchoTarget(
                        kind="entity",
                        label=book.label(t.id),
                        ref=who.ref if (who := book.now(t.id)) is not None else None,
                    )
                )
            elif t.kind == "feature" and t.id:
                targets.append(EchoTarget(kind="feature", id=t.id, label=place_label(t.id)))
            elif t.point is not None:
                targets.append(EchoTarget(kind="point", label="", point=lonlat(m, t.point)))
        dest = dest_label = None
        if it.destination is not None:
            dest = lonlat(m, it.destination.pos)
            if it.destination.inside:
                dest_label = place_label(it.destination.inside) or None
        items.append(
            EchoItem(
                actor_label=book.label(it.actor),
                verb=it.verb,
                targets=targets,
                destination=dest,
                destination_label=dest_label,
                detail=_untag(it.detail),
                move_seconds=it.move_seconds,
                act_seconds=it.act_seconds,
                entry=it.entry,
                when=it.when,
                after=list(it.after),
            )
        )
    return ActionEcho(
        parse_id=parse_id,
        text=text,
        items=items,
        unresolved=list(intent.unresolved),
        conflict=intent.conflict,
        instant=engine.instant_ok_intent(game_id, player_id, intent),
        total_seconds=engine.intent_seconds(game_id, intent),
        replaces=[
            book.label(e) for e in dict.fromkeys(it.actor for it in intent.items) if e in busy
        ],
    )


# ---------------- 对话 ----------------


class TalkLineOut(BaseModel):
    seq: int
    mine: bool
    text: str


class TalkOut(BaseModel):
    """玩家看到的一场对话。对方一律用代号，不说明对方是玩家还是 NPC。"""

    id: str
    status: Literal["invited", "active", "declined", "ended"]
    incoming: bool  # 是不是别人邀请我
    me_ref: str
    me_name: str
    other_ref: str
    other_label: str
    lines: list[TalkLineOut]


def talk_for_player(engine: Engine, game_id: str, player_id: str, t: Talk) -> TalkOut:
    incoming = t.b_player == player_id
    mine, other = (t.b_entity, t.a_entity) if incoming else (t.a_entity, t.b_entity)
    # 对话是“和谁说话”：按他是谁（代号）称呼
    book = engine.names(game_id, player_id)
    me, them = book.known_as(mine), book.known_as(other)
    return TalkOut(
        id=t.id,
        status=t.status,
        incoming=incoming,
        me_ref=me.ref if me else "?",
        me_name=engine.entity_name(game_id, mine),
        other_ref=them.ref if them else "?",
        other_label=them.label if them else "?",
        lines=[TalkLineOut(seq=m.seq, mine=m.speaker == mine, text=m.text) for m in t.messages],
    )


# ---------------- 场景 ----------------


class PresenceOut(BaseModel):
    ref: str
    label: str
    note: str
    pos: LonLatPoint
    inside: str | None
    # 只感到气息（没看见）：ref 和 label 是每轮换一套的匿名编号
    sensed: bool = False
    dead: bool = False  # 看见的是尸体


class PlacementOut(BaseModel):
    ref: str
    label: str  # 自己放的才有名字
    pos: LonLatPoint
    radius: float
    mine: bool
    building: str | None = None  # 整栋建筑的设置物（自己放的才有）：范围就是这栋楼，不是球


class OwnOut(BaseModel):
    ref: str
    name: str
    pos: LonLatPoint | None
    inside: str | None
    presence: list[PresenceOut]
    placements: list[PlacementOut] = []
    # 正在移动时还要走的路线（从现在的位置到这次行动最后的目的地，沿路的拐点）；不在移动是空的
    route: list[LonLatPoint] = []
    # 此刻的感知半径（米）：视觉、气息；没有这个通道是 0
    sight_radius: float = 0
    presence_radius: float = 0
    fly_ceiling: float = 0  # 能飞到离地多高（米）；不能飞是 0
    vehicle: RideView | None = None  # 此刻在开什么（骑着坐骑也算）
    riding: str | None = None  # 坐在谁开的交通工具上（驾驶者的引用）
    ride_offer: str | None = None  # 谁请他上车、等他点同意
    boardable: list[str] = []  # 在开的时候：身边能带上车的人
    drivable: list[str] = []  # 身边能开的、自己的车（id）
    falling: FallView | None = None  # 正在坠落（从多高、写下的应对）
    status: list[StatusValue] = []  # 状态栏（生命值、魔力值之类）


class VehicleOut(BaseModel):
    """自己的一辆车：停在哪、谁在开。"""

    id: str
    kind: str
    label: str
    pos: LonLatPoint
    inside: str | None
    driver: str | None


class SeenOut(BaseModel):
    ref: str
    label: str
    note: str
    intel: list[IntelFact] = []  # 我知道的关于他的事
    dead: bool = False  # 我知道他已经死了：“见过的人”里不列，但还能 @


class ChangeOut(BaseModel):
    feature: str
    status: Literal["destroyed"]
    above_z: float | None


class PlaceOut(BaseModel):
    """这个玩家知道名字的地点（名字和位置的对应对谁都一样）。feature 是所在的地物（例如这栋楼），没有是 None。"""

    id: str
    name: str
    pos: LonLatPoint
    inside: str | None
    feature: str | None
    radius: float | None = None  # 一片范围（米）：地图上画圈


class SceneOut(BaseModel):
    entities: list[OwnOut]
    map_changes: list[ChangeOut]
    seen: list[SeenOut]
    places: list[PlaceOut] = []
    vehicles: list[VehicleOut] = []


def scene(engine: Engine, game_id: str, player_id: str) -> SceneOut:
    s = engine.scene(game_id, player_id)
    m = engine.map_data(game_id)
    book = engine.names(game_id, player_id)
    routes = {book.ref(eid): pts for eid, pts in engine.routes(game_id, player_id).items()}
    return SceneOut(
        entities=[
            OwnOut(
                ref=e.ref,
                name=e.name,
                pos=lonlat(m, e.pos) if e.pos else None,
                inside=e.inside,
                sight_radius=e.sight_radius,
                presence_radius=e.presence_radius,
                fly_ceiling=e.fly_ceiling,
                vehicle=e.vehicle,
                riding=e.riding,
                ride_offer=e.ride_offer,
                boardable=list(e.boardable),
                drivable=list(e.drivable),
                falling=e.falling,
                status=list(e.status),
                presence=[
                    PresenceOut(
                        ref=p.ref,
                        label=p.label,
                        note=p.note,
                        pos=lonlat(m, p.pos),
                        inside=p.inside,
                        sensed=p.sensed,
                        dead=p.dead,
                    )
                    for p in e.presence
                ],
                placements=[
                    PlacementOut(
                        ref=x.ref,
                        label=x.label,
                        pos=lonlat(m, x.pos),
                        radius=x.radius,
                        mine=x.mine,
                        building=x.building,
                    )
                    for x in e.placements
                ],
                route=[lonlat(m, q) for q in routes.get(e.ref, [])],
            )
            for e in s.entities
        ],
        map_changes=[
            ChangeOut(feature=c.feature, status=c.status, above_z=c.above_z) for c in s.map_changes
        ],
        seen=[
            SeenOut(ref=x.ref, label=x.label, note=x.note, intel=list(x.intel), dead=x.dead)
            for x in s.seen
        ],
        places=[
            PlaceOut(
                id=pid,
                name=p.name,
                pos=lonlat(m, p.pos),
                inside=p.inside,
                feature=p.feature,
                radius=p.radius,
            )
            for pid, p in sorted(engine.known_places(game_id, player_id).items())
        ],
        vehicles=[
            VehicleOut(
                id=v.id,
                kind=v.kind,
                label=v.label,
                pos=lonlat(m, v.pos),
                inside=v.inside,
                driver=v.driver,
            )
            for v in s.vehicles
        ],
    )


class LoreOut(BaseModel):
    """规则书页面上能查的资料库条目（关着的不给）。"""

    title: str
    keys: list[str]
    content: str


def public_lore(pack: RulePack) -> list[LoreOut]:
    return [
        LoreOut(title=x.title, keys=list(x.keys), content=x.content)
        for x in pack.lore
        if not x.disabled
    ]


def lore_count(pack: RulePack) -> int:
    return sum(1 for x in pack.lore if not x.disabled)


class SettingPartOut(BaseModel):
    part: str
    text: str


class SettingNodeOut(BaseModel):
    """设定图谱的一个节点（规则书页面上翻阅）。premise：只在什么条件下成立（处处成立的是空）。"""

    id: str
    kind: str
    name: str
    aliases: list[str] = []
    gist: str = ""
    text: str = ""
    premise: str = ""
    parts: list[SettingPartOut] = []


class SettingLinkOut(BaseModel):
    source: str
    target: str
    label: str = ""


class SettingOut(BaseModel):
    """规则书页面上能翻的设定图谱：总说明、节点和连线。没有设定图谱的是空的。"""

    basis: str = ""
    nodes: list[SettingNodeOut] = []
    links: list[SettingLinkOut] = []


def _str(v: object) -> str:
    return v if isinstance(v, str) else ""


def public_setting(pack: RulePack) -> SettingOut:
    g = pack.setting
    if g is None:
        return SettingOut()
    nodes = [
        SettingNodeOut(
            id=_str(n.get("id")),
            kind=_str(n.get("kind")),
            name=_str(n.get("name")),
            aliases=[a for a in a_list if isinstance(a, str)]
            if isinstance(a_list := n.get("aliases"), list)
            else [],
            gist=_str(n.get("gist")),
            text=_str(n.get("text")),
            premise=_str(n.get("premise")),
            parts=[
                SettingPartOut(part=_str(x.get("part")), text=_str(x.get("text")))
                for x in p_list
                if isinstance(x, dict)
            ]
            if isinstance(p_list := n.get("parts"), list)
            else [],
        )
        for n in g.nodes
    ]
    ids = {n.id for n in nodes}
    links = [
        SettingLinkOut(source=a, target=b, label=_str(x.get("label")))
        for x in g.links
        if (a := _str(x.get("from"))) in ids and (b := _str(x.get("to"))) in ids
    ]
    return SettingOut(basis=g.basis, nodes=nodes, links=links)


def setting_count(pack: RulePack) -> int:
    return len(pack.setting.nodes) if pack.setting else 0
