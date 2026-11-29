"""存档（像虚拟机快照）：存下一局此刻的全部内容，加载到同规则、同剧本的另一局，或新建的一局。"""

from __future__ import annotations

import json

import pytest

from smartkeeper.contracts import (
    KP,
    ActionItem,
    ChatMessage,
    GameConfig,
    IllegalState,
    Intent,
    MemoryEntry,
    ValidationFailed,
)
from smartkeeper.engine.saves import remap_players
from tests.engine.harness import SCENARIO_PUBLIC, Table, setup_table


def new_game(t: Table, name: str = "copy", scenario: str | None = None, pack_id: str = "") -> str:
    g0 = t.engine.game(t.game_id)
    return t.engine.create_game(
        GameConfig(
            name=name,
            rulepack_id=pack_id or t.pack_id,
            rulepack_version=1,
            map_id=g0.map_id,
            scenario_public=SCENARIO_PUBLIC,
            scenario_kp=g0.scenario_kp,
            scenario=scenario,
        )
    ).id


def played(seed: int = 1) -> Table:
    """玩完一轮，第二轮里玩家 0 已经交了行动（一轮进行到一半）。"""
    t = setup_table("single", 2, seed=seed)
    t.declare_all()
    t.play_round()
    ent = t.entities(t.players[0])[0]
    t.engine.declare_action(
        t.players[0], "I wait.", Intent(items=(ActionItem(actor=ent, verb="wait", act_seconds=60),))
    )
    return t


def test_player_ids_are_replaced_even_inside_action_ids_and_nothing_else() -> None:
    m = {"p2f65eb46": "p00000001"}
    text = '{"actor": "p2f65eb46", "id": "act_2_p2f65eb46_1", "x": "xp2f65eb46", "y": "p2f65eb467"}'
    assert remap_players(text, m) == (
        '{"actor": "p00000001", "id": "act_2_p00000001_1", "x": "xp2f65eb46", "y": "p2f65eb467"}'
    )


def test_a_save_loaded_into_a_new_game_continues_from_the_same_moment_with_new_seats() -> None:
    t = played()
    e = t.engine
    chat = [
        ChatMessage(
            id=1,
            game_id=t.game_id,
            sender=t.players[0],
            recipient=t.players[1],
            text="hi",
            created_at="2030-01-01T00:00:00+00:00",
        )
    ]
    e._memory.add(  # pyright: ignore[reportPrivateUsage]
        [
            MemoryEntry(
                game_id=t.game_id,
                round_no=1,
                entities=("npc_1",),
                features=(),
                text="note",
                source_seq=3,
            )
        ]
    )
    info = e.save_game(t.game_id, "  round two   start ", chat)
    assert info.name == "round two start"
    assert info.status == "running" and info.current_round == 2
    assert sorted(p.display_name for p in info.players) == ["player 0", "player 1"]

    g2 = new_game(t)
    out = e.load_save(g2, info.id, {})
    # 世界状态（玩家 id 换成新座位以后）、回合、进行到一半的这一轮都一样
    # 存档里的玩家 i 叫 "player i"：按名字找到接手他的新座位
    by_name = {s.display_name: s for s in out.seats}
    seats = [by_name[f"player {i}"] for i in range(len(t.players))]
    seat_of = {old: seat.player_id for old, seat in zip(t.players, seats, strict=True)}
    before = json.dumps(e._state(t.game_id), sort_keys=True)  # pyright: ignore[reportPrivateUsage]
    after = json.dumps(e._state(g2), sort_keys=True)  # pyright: ignore[reportPrivateUsage]
    assert json.loads(remap_players(before, seat_of)) == json.loads(after)
    assert out.game.status == "running" and out.game.current_round == 2
    assert e.round(g2).status == e.round(t.game_id).status
    assert len(e.view_for(g2, KP)) == len(e.view_for(t.game_id, KP))
    # 座位全是新的，给了一次性 token；按顺序接手原来两个玩家的角色、看到的事件、外号
    assert len(out.seats) == 2
    for old, seat in zip(t.players, seats, strict=True):
        assert seat.player_id != old
        p = e.player_by_token(seat.token)
        assert p is not None and p.game_id == g2
        assert len(e.controlled(g2, seat.player_id)) == len(e.controlled(t.game_id, old))
        assert len(e.view_for(g2, seat.player_id)) == len(e.view_for(t.game_id, old))
        assert [h.label for h in e._handles.list(seat.player_id)] == [  # pyright: ignore[reportPrivateUsage]
            h.label
            for h in e._handles.list(old)  # pyright: ignore[reportPrivateUsage]
        ]
    # 第二轮里玩家 0 已经交的行动还在（换成了新座位）
    assert seats[0].player_id in e.declarations(g2)
    # 闲聊换成了新座位，记事也带过去了
    assert [(c.sender, c.recipient, c.text) for c in out.chat] == [
        (seats[0].player_id, seats[1].player_id, "hi")
    ]
    assert [m.text for m in e._memory.all(g2)] == ["note"]  # pyright: ignore[reportPrivateUsage]
    # 原来那一局不受影响
    assert e.round(t.game_id).status == "collecting"
    assert e.player_by_token(t.tokens[t.players[0]]) is not None


def test_loading_over_a_game_hands_seats_to_chosen_players_and_saves_the_old_progress_first() -> (
    None
):
    src = played(seed=2)
    e = src.engine
    info = e.save_game(src.game_id, "mid round")
    # 目标局：同一个引擎里另一局，有三个玩家（还在建角）
    g2 = new_game(src)
    a, ta = e.add_player(g2, "alice")
    b, _tb = e.add_player(g2, "bob")
    c, _tc = e.add_player(g2, "carol")
    out = e.load_save(g2, info.id, {src.players[0]: b.id, src.players[1]: None}, backup_chat=[])
    # bob 接手存档里的玩家 0：id 和链接不变；玩家 1 是新座位；alice、carol 没接手任何人，停用
    assert [s.display_name for s in out.seats] == ["player 1"]
    assert e.player_by_token(_tb) is not None
    assert len(e.controlled(g2, b.id)) == len(e.controlled(src.game_id, src.players[0]))
    assert b.id in e.declarations(g2)
    assert e.player_by_token(ta) is None and e.player_by_token(_tc) is None
    assert not e.player(a.id).active
    # 覆盖之前自动存了一份目标局原来的样子（建角阶段、三个玩家）
    auto = [s for s in e.saves() if s.before_load == "mid round"]
    assert len(auto) == 1 and auto[0].source_game_id == g2 and auto[0].status == "characters"
    assert sorted(p.display_name for p in auto[0].players) == ["alice", "bob", "carol"]
    # 再把自动存档加载回去：回到建角阶段，三个人原样（按名字接手）
    back = e.load_save(
        g2,
        auto[0].id,
        {p.id: {"alice": a, "bob": b, "carol": c}[p.display_name].id for p in auto[0].players},
    )
    assert back.game.status == "characters" and back.game.current_round == 0
    assert all(e.player(x.id).active for x in (a, b, c))
    assert e.player_by_token(ta) is not None


def test_only_saves_of_the_same_rules_and_scenario_fit_and_seats_are_checked() -> None:
    t = played(seed=3)
    e = t.engine
    g = e.game(t.game_id)
    e.set_scenario_name(t.game_id, "town")
    info = e.save_game(t.game_id, "s")
    assert info.scenario == "town"
    other_pack = t.packs.create_pack("other")
    t.packs.save_version(other_pack, t.pack)
    with pytest.raises(ValidationFailed) as err:
        e.load_save(new_game(t, pack_id=other_pack), info.id, {})
    assert err.value.code == "save.other_rulepack"
    with pytest.raises(ValidationFailed) as err:
        e.load_save(new_game(t, scenario="elsewhere"), info.id, {})
    assert err.value.code == "save.other_scenario"
    g2 = new_game(t, scenario="town")
    x, _ = e.add_player(g2, "x")
    with pytest.raises(ValidationFailed) as err:
        e.load_save(g2, info.id, {t.players[0]: x.id, t.players[1]: x.id})
    assert err.value.code == "save.seat_twice"
    with pytest.raises(ValidationFailed):
        e.load_save(g2, info.id, {"pdeadbeef": None})
    # 失败的加载什么都没改
    assert e.game(g2).status == "characters" and e.player(x.id).active
    assert g.rulepack_version == 1


def test_no_save_while_the_keeper_is_resolving_and_used_rule_versions_stay() -> None:
    t = played(seed=4)
    e = t.engine
    info = e.save_game(t.game_id, "keep")
    e.close_round(t.game_id, forced=True)  # 玩家 1 还没交：管理员强制结算
    assert e.round(t.game_id).status == "adjudicating"
    with pytest.raises(IllegalState):
        e.save_game(t.game_id, "now")
    with pytest.raises(IllegalState):
        e.load_save(t.game_id, info.id, {})
    # 存档用着的规则版本不能删（删了存档就加载不了）
    e.end_game(t.game_id)
    e.delete_game(t.game_id)
    with pytest.raises(IllegalState) as err:
        e.delete_rulepack_version(t.pack_id, 1)
    assert err.value.code == "rulepack.version_in_saves"
    e.delete_save(info.id)
    assert e.saves() == []
