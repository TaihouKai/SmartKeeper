"""engine 测试的装配：各模块的真实实现加内存 SQLite。"""

from __future__ import annotations

from dataclasses import dataclass, field

import sqlalchemy as sa
from pydantic import JsonValue

from smartkeeper.chronicle import KernelChronicle
from smartkeeper.contracts import (
    ActionItem,
    Adjudication,
    GameConfig,
    Intent,
    Opening,
    Outcome,
    RulePack,
    Sheet,
    SheetSubmission,
)
from smartkeeper.dice import DiceRoller, SeededRandomSource
from smartkeeper.engine import Engine
from smartkeeper.eventlog import SqlEventLog
from smartkeeper.handles import SqlHandleStore
from smartkeeper.rounds import RoundStateMachine
from smartkeeper.rules import RulesService, SqlRulePackStore
from smartkeeper.spatial import ShapelySpatial
from smartkeeper.world import WorldService
from tests.fixtures import load_pack
from tests.fixtures.maps import roofs_map, small_map

# 叙事内核是纯的：整个测试进程共用一个（每个要起一个 V8）
CHRONICLE = KernelChronicle()

SCENARIO_PUBLIC = """---
start_time: "2030-01-01T20:00"
---
A quiet town. Something is wrong.
"""

SCENARIO_KP = """---
npcs:
  - id: npc_1
    template: {npc_template}
    sheet: {npc_sheet}
    location: {{pos: {{x: -50, y: 150, z: 0}}}}
{npc_extra}{extra}---
The baker did it.
"""


class MemoryMapStore:
    def __init__(self) -> None:
        self.maps = {"small": small_map(), "roofs": roofs_map()}

    def load(self, map_id: str):
        from smartkeeper.contracts import NotFound

        if map_id not in self.maps:
            raise NotFound("map.not_found", id=map_id)
        return self.maps[map_id]

    def list_ids(self) -> list[str]:
        return sorted(self.maps)

    def save(self, map_id: str, text: str):
        raise NotImplementedError


def make_db() -> sa.Engine:
    """临时文件上的 SQLite（WAL）。不用共享单连接的内存库：多线程写反馈草稿时会互相回滚。"""
    import tempfile

    from sqlalchemy import event

    fd, path = tempfile.mkstemp(suffix=".db", prefix="sk-test-")
    import os

    os.close(fd)
    db = sa.create_engine(
        f"sqlite:///{path}", connect_args={"check_same_thread": False, "timeout": 30}
    )

    @event.listens_for(db, "connect")
    def _pragmas(conn, _rec):  # type: ignore[no-untyped-def]
        cur = conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.close()

    return db


def make_engine(seed: int = 1, db: sa.Engine | None = None) -> tuple[Engine, SqlRulePackStore]:
    db = db or make_db()
    dice = DiceRoller(SeededRandomSource(seed))
    rules = RulesService()
    packs = SqlRulePackStore(db, rules)
    engine = Engine(
        db=db,
        events=SqlEventLog(db),
        packs=packs,
        rules=rules,
        world=WorldService(rules),
        rounds=RoundStateMachine(),
        dice=dice,
        maps=MemoryMapStore(),
        spatial=ShapelySpatial(),
        handles=SqlHandleStore(db),
        chronicle=CHRONICLE,
    )
    return engine, packs


def sheets_for(pack: RulePack, i: int) -> list[SheetSubmission]:
    """按规则包的 player_entities 为第 i 个玩家造角色卡：每个模板取最少数量，内容取自例题。"""
    out: list[SheetSubmission] = []
    for pe in pack.player_entities:
        sample = next(s for s in pack.samples if s.template == pe.template)
        for k in range(max(pe.min, 1)):
            raw = dict(sample.sheet)
            raw["name"] = f"P{i}-{pe.template}-{k}"
            out.append(SheetSubmission(template=pe.template, sheet=Sheet.model_validate(raw)))
    return out


@dataclass
class Table:
    engine: Engine
    packs: SqlRulePackStore
    pack: RulePack
    pack_id: str
    game_id: str
    players: list[str]
    tokens: dict[str, str] = field(default_factory=dict[str, str])

    def entities(self, pid: str) -> list[str]:
        return self.engine.controlled(self.game_id, pid)

    def declare_all(self, players: list[str] | None = None, seconds: int = 1800) -> None:
        """每人声明一个耗时 seconds 秒的原地行动。"""
        for pid in players if players is not None else self.players:
            ent = self.entities(pid)[0]
            intent = Intent(items=(ActionItem(actor=ent, verb="look around", act_seconds=seconds),))
            self.engine.declare_action(pid, "I look around.", intent)

    def simple_adjudication(self, only: list[str] | None = None, **extra: object) -> Adjudication:
        """给每个玩家（或 only 里的玩家）一条结果，resolves 是他进行中的行动的全部条目。"""
        acts = self.engine.activities(self.game_id)
        outcomes: list[Outcome] = []
        for pid in only if only is not None else self.players:
            ents = self.entities(pid)
            if not ents:
                continue
            resolves = tuple(s.item for e in ents if e in acts for s in acts[e].steps)
            outcomes.append(Outcome(player_id=pid, resolves=resolves, result="nothing happens"))
        body: dict[str, object] = {"outcomes": outcomes, **extra}
        return Adjudication.model_validate(body)

    def play_round(self, adj: Adjudication | None = None, forced: bool = False) -> None:
        e = self.engine
        e.close_round(self.game_id, forced=forced)
        adj = adj or self.simple_adjudication()
        e.apply_adjudication(self.game_id, adj)
        for o in adj.outcomes:
            e.set_feedback_draft(self.game_id, o.player_id, f"feedback for {o.player_id}")
        if adj.public_events:
            e.set_broadcast_draft(self.game_id, "public news")
        e.publish_round(self.game_id)


def setup_table(
    pack_name: str,
    n_players: int,
    seed: int = 1,
    map_id: str | None = "small",
    pack: RulePack | None = None,
    kp_extra: str = "",
    npc_extra: str = "",
    broadcast: str = "It begins.",
    start: bool = True,
) -> Table:
    """建局、每个玩家交卡并通过审核；start 时再开场（每人一个开场私信，站在 y = -40 的一排）。"""
    engine, packs = make_engine(seed)
    pack = pack or load_pack(pack_name)
    pack_id = packs.create_pack(pack.world.name)
    packs.save_version(pack_id, pack)
    npc_tpl = pack.templates[-1].name
    npc_sample = next(s for s in pack.samples if s.template == npc_tpl)
    import json

    npc_sheet: JsonValue = dict(npc_sample.sheet)
    scenario_kp = SCENARIO_KP.format(
        npc_template=npc_tpl, npc_sheet=json.dumps(npc_sheet), extra=kp_extra, npc_extra=npc_extra
    )
    game = engine.create_game(
        GameConfig(
            name="t",
            rulepack_id=pack_id,
            rulepack_version=1,
            map_id=map_id,
            scenario_public=SCENARIO_PUBLIC,
            scenario_kp=scenario_kp,
        )
    )
    players: list[str] = []
    tokens: dict[str, str] = {}
    for i in range(n_players):
        p, token = engine.add_player(game.id, f"player {i}")
        players.append(p.id)
        tokens[p.id] = token
        engine.submit_character(p.id, sheets_for(pack, i))
        engine.approve_character(p.id)
    t = Table(engine, packs, pack, pack_id, game.id, players, tokens)
    if start:
        open_game(t, broadcast)
    return t


def open_game(t: Table, broadcast: str = "It begins.") -> None:
    """开场：每人一个开场私信，所有角色站在 y = -40 的一排。"""
    players = t.players
    positions = {
        e: {"pos": {"x": float(i * 2 - 50), "y": -40.0, "z": 0.0}}
        for i, pid in enumerate(players)
        for e in t.entities(pid)
    }
    opening = Opening.model_validate(
        {
            "broadcast": broadcast,
            "messages": {pid: f"secret for {pid}" for pid in players},
            "positions": positions,
        }
    )
    t.engine.start_game(t.game_id, opening)
