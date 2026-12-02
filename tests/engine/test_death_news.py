"""死讯：“见过的人”里不再列出已经死了的人，但只对知道他死了的玩家——
目击了（死后看见尸体、被转告）、控制死者的、动手的；不在场的玩家照旧看到他，名单不泄露死讯。"""

from __future__ import annotations

from smartkeeper.contracts import DEAD_TAG, PatchOp
from smartkeeper.engine import sightings
from tests.engine.harness import Table, setup_table
from tests.engine.test_timeline import publish, wait
from tests.engine.test_vehicles import place


def seen(t: Table, pid: str) -> set[str]:
    """“见过的人”里列出来的（知道死了的不列，但数据里还在，标着 dead）。"""
    e = t.engine
    book = e.names(t.game_id, pid)
    return {book.entity(s.ref) for s in e.scene(t.game_id, pid).seen if not s.dead}


def test_only_players_who_know_of_a_death_stop_listing_the_dead() -> None:
    t = setup_table("single", 3)
    e, g = t.engine, t.game_id
    p0, _, p2 = t.players
    a, b, c = (t.entities(p)[0] for p in t.players)
    place(t, a, -60, -40)
    place(t, b, -61, -40)
    place(t, c, -62, -40)
    assert b in seen(t, p0) and b in seen(t, p2)
    place(t, c, 190, 190)  # 走远了，没看见他死
    for p in t.players:
        wait(t, p, 10)
    e.close_round(g)
    kill = PatchOp(op="add", path=f"/entities/{b}/sheet/statuses/-", value={"tag": DEAD_TAG})
    publish(t, list(t.players), state_patch=[kill])
    assert b not in seen(t, p0)  # 就在旁边：看见了
    assert any(x.dead for x in e.scene(g, p0).seen)  # 还能 @ 他
    assert b in seen(t, p2)  # 不知道他死了


def test_the_killer_and_the_dead_ones_player_always_know() -> None:
    state = {"controls": {"p0": ["a"], "p1": ["b"]}, "entities": {"a": {}, "b": {}, "n": {}}}
    ops = sightings.death_ops(state, ["b", "n"], {"b": "n", "n": "a"}, 600)
    assert [(op.path, op.value) for op in ops] == [
        ("/entities/b/death", {"at": 600, "known": ["p1"]}),  # NPC 动的手：只有死者的玩家
        ("/entities/n/death", {"at": 600, "known": ["p0"]}),
    ]
    ents = {"n": {"death": {"at": 600, "known": ["p0"]}, "seen_at": {"p1": 600, "p2": 0}}}
    after = {"controls": state["controls"], "entities": ents}
    assert sightings.knows_death(after, "p0", "n")
    assert sightings.knows_death(after, "p1", "n")  # 死后看见了尸体
    assert not sightings.knows_death(after, "p2", "n")


def test_a_visible_body_is_shown_as_dead_and_cannot_be_talked_to() -> None:
    import pytest

    from smartkeeper.contracts import ValidationFailed

    t = setup_table("single", 2)
    e, g = t.engine, t.game_id
    p0, p1 = t.players
    a, b = t.entities(p0)[0], t.entities(p1)[0]
    place(t, a, -60, -40)
    place(t, b, -61, -40)
    assert b in seen(t, p0)
    e.admin_patch(
        g, [PatchOp(op="add", path=f"/entities/{b}/sheet/statuses/-", value={"tag": DEAD_TAG})]
    )
    near = e.scene(g, p0).entities[0].presence
    assert [(e.names(t.game_id, p0).entity(x.ref), x.dead) for x in near] == [(b, True)]
    assert b not in seen(t, p0)  # 就在眼前：不用等下一轮也知道他死了
    with pytest.raises(ValidationFailed) as err:
        e.start_talk(p0, a, b)
    assert err.value.code == "talk.dead"
