"""一局的经过导出 PDF：按轮排出每个玩家的行动和 KP 的结果（链接标记只留文字），附一张简略地图。"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from pydantic import JsonValue

from smartkeeper.contracts import (
    KP,
    Event,
    EventType,
    MapData,
    MapFeature,
    MapOrigin,
    Player,
    Round,
    Visibility,
)
from smartkeeper.web import storypdf
from smartkeeper.web.messages import load_messages
from tests.web.conftest import Site, setup_game
from tests.web.test_api import start

WORDS = storypdf.words_for(load_messages(), "zh")
P1 = Player(id="p1", game_id="g", display_name="Ann")
P2 = Player(id="p2", game_id="g", display_name="Bob")


class Log:
    def __init__(self) -> None:
        self.events: list[Event] = []

    def add(
        self,
        round_no: int,
        type: EventType,
        actor: str | None,
        vis: Visibility,
        **payload: JsonValue,
    ) -> None:
        self.events.append(
            Event(
                id=len(self.events) + 1,
                game_id="g",
                round_no=round_no,
                seq=len(self.events) + 1,
                type=type,
                actor=actor,
                visibility=vis,
                payload=dict(payload),
                created_at=datetime.now(UTC),
            )
        )


def beats(ch: storypdf.Chapter) -> list[tuple[str, str, str]]:
    return [(p.player, b.kind, b.text) for p in ch.parts for b in p.beats]


def test_chapters_hold_each_players_actions_and_outcomes() -> None:
    log = Log()
    log.add(0, "broadcast", KP, Visibility.public(), text="Night falls.", kind="opening")
    log.add(0, "pm_kp", KP, Visibility.to("p1"), text="You wake up.", kind="opening")
    log.add(1, "action_declared", "p1", Visibility.to("p1"), text="first idea")
    log.add(1, "instant_used", "engine", Visibility.to("p1"), name="Ann", entry="cloak", on=True)
    log.add(1, "action_declared", "p1", Visibility.to("p1"), text="walk to [Church](place:pl_1)")
    log.add(1, "pm_kp", "p2", Visibility.to("p2"), text="what are the rules?", kind="chat")
    log.add(1, "broadcast", "p2", Visibility.public(), text="hello all")
    log.add(1, "action_declared", "p2", Visibility.to("p2"), text="greet @[the priest](h1)")
    log.add(1, "feedback", KP, Visibility.to("p1"), text="You reach {{place:Church}}.")
    log.add(1, "feedback", KP, Visibility.to("p2"), text="@[The priest](h1) nods.")
    log.add(1, "broadcast", KP, Visibility.public(), text="Bells ring at [Church](place:pl_1).")
    log.add(2, "action_declared", "p2", Visibility.to("p2"), text="leave")
    rounds = [
        Round(game_id="g", no=1, status="published", started_second=0, ended_second=60),
        Round(game_id="g", no=2, status="collecting", started_second=60),
    ]
    at = storypdf.clock(datetime(2031, 2, 3, 23, 0), WORDS)
    check: dict[str, JsonValue] = {"who": "Ann", "what": "Spot", "kind": "check", "rolls": [4]}
    check |= {"total": 9, "result": "失败", "success": False}
    dmg: dict[str, JsonValue] = {"who": "Ogre", "what": "Club", "kind": "effect", "op": "damage"}
    dmg |= {"rolls": [3, 5], "total": 8.5}
    pro, one, two = storypdf.collect(
        events=log.events,
        rounds=rounds,
        players=[P1, P2],
        cast_names={"p1": "Ann", "p2": "Bob"},
        at=at,
        words=WORDS,
        rolls={1: [("p1", check), (None, dmg)]},
    )
    assert pro.public == ["Night falls."]
    assert beats(pro) == [("Ann", "result", "You wake up.")]
    assert one.title == "第 1 轮" and one.when == "2月3日 23:00 – 2月3日 23:01"
    # 只算最后确认的那份声明；和 KP 的闲聊、玩家自己的广播不算经过；链接只留文字
    assert beats(one) == [
        ("Ann", "instant", "Ann：cloak（开）"),
        ("Ann", "action", "walk to Church"),
        ("Ann", "dice", "Ann·Spot：掷出 4，共 9，失败"),  # 掷骰在结果前面
        ("Ann", "result", "You reach Church."),
        ("Bob", "action", "greet the priest"),
        ("Bob", "result", "The priest nods."),
        ("NPC", "dice", "Ogre·Club的伤害：掷出 3、5，共 8.5"),
    ]
    assert one.parts[-1].color == -1
    assert one.public == ["Bells ring at Church."]
    # 还没裁定的一轮
    assert beats(two) == [("Bob", "action", "leave"), ("Bob", "pending", WORDS["story.pending"])]


def test_clock_without_a_start_time_counts_from_the_opening() -> None:
    assert storypdf.clock(None, WORDS)(3725) == "开局后 1:02:05"
    assert storypdf.start_time('---\nstart_time: "2031-02-03T23:00"\n---\n# T') == datetime(
        2031, 2, 3, 23, 0
    )


def test_sketch_frames_the_paths_and_merges_characters_riding_together() -> None:
    def state(x: float) -> dict[str, Any]:
        ents = {
            e: {"pos": {"x": x, "y": 0.0, "z": 0.0}, "sheet": {"name": e.upper()}}
            for e in ("a", "b")
        }
        return {"controls": {"p1": ["a", "b"]}, "entities": ents}

    paths = storypdf.trails([state(0), state(0), state(100)], [P1])
    assert len(paths) == 1  # 两个角色走的同一条路
    assert paths[0].names == "A、B" and paths[0].points == [(0.0, 0.0), (100.0, 0.0)]
    far = MapFeature(id="far", kind="building", polygon=(((900, 900), (910, 900), (910, 910)),))
    near = MapFeature(id="near", kind="landmark", name="Tower", point=(50, 10))
    m = MapData(
        id="m",
        name="m",
        origin=MapOrigin(lon=0, lat=0),
        bounds=(-1000, -1000, 1000, 1000),
        features=(far, near),
    )
    sk = storypdf.sketch(m, paths, [("Church", 20, 5), ("Elsewhere", 800, 800)], ["near"])
    assert sk is not None
    x0, y0, x1, y1 = sk.box
    assert x0 < 0 and x1 > 100 and y1 - y0 >= storypdf.MIN_SIDE
    assert [f.id for f in sk.features] == ["near"]
    assert [n for n, _, _ in sk.labels] == ["Church", "Tower"]


def test_admin_exports_the_story_of_a_played_game(site: Site) -> None:
    game_id, players = setup_game(site, 2)
    start(site, game_id)
    for c in players:
        echo = c.post("/api/action/parse", json={"text": "我四处看看"}).json()
        assert c.post("/api/action", json={"parse_id": echo["parse_id"]}).status_code == 200
    e = site.services.engine
    story = storypdf.build(e, site.services.rules, game_id, WORDS, date(2026, 1, 1))
    assert [c[1] for c in story.cast] == ["P0", "P1"]
    # 角色卡和玩家自己导出的一样
    assert [(p, c.name) for p, c in story.cards] == [("P0", "Hero 0"), ("P1", "Hero 1")]
    one = next(c for c in story.chapters if c.title == "第 1 轮")
    kinds = beats(one)
    assert ("P0", "action", "我四处看看") in kinds
    assert {p for p, k, _ in kinds if k == "result"} == {"P0", "P1"}
    assert story.sketch is not None and story.sketch.trails
    r = site.admin.get(f"/api/admin/games/{game_id}/story", params={"lang": "en"})
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/pdf"
    assert r.content.startswith(b"%PDF")
    assert b"/Outlines" in r.content  # 书签（目录）
    assert players[0].get(f"/api/admin/games/{game_id}/story").status_code == 403
