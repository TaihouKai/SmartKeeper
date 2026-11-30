"""死讯：“见过的人”里不再列出已经死了的人，但只对知道他死了的玩家——
目击了（死后看见尸体、被转告）、控制死者的、动手的；不在场的玩家照旧看到他，名单不泄露死讯。"""

from __future__ import annotations

from smartkeeper.contracts import DEAD_TAG, PatchOp
from smartkeeper.engine import sightings
from tests.engine.harness import Table, setup_table
from tests.engine.test_timeline import publish, wait
from tests.engine.test_vehicles import place


def seen(t: Table, pid: str) -> set[str]:
    e = t.engine
    return {e.entity_for_ref(pid, s.ref) for s in e.scene(t.game_id, pid).seen}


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
