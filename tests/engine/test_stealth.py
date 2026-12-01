"""隐匿：stealth / search、每轮开始时的侦查、发现了才在在场列表里、攻击暴露给对象、没发现攻击者不能应对。
隐匿只作用于气息通道，所以这里的模板只靠气息察觉（视觉半径 0、气息半径 100 米、人人有气息）。"""

import math
from typing import Any, cast

from smartkeeper.contracts import (
    ActionItem,
    EntityTemplate,
    Intent,
    Location,
    PatchOp,
    Point,
    RulePack,
    UseResult,
)
from tests.engine.harness import Table, setup_table
from tests.engine.test_timeline import apart, magic_pack, publish, wait, walk


def presence_only(tpl: EntityTemplate, **formulas: str) -> EntityTemplate:
    """把模板的感知改成只有气息：看不见（视觉半径 0），100 米内感得到气息；formulas 再覆盖别的推导值。"""
    want = {"sight_radius": "0", "presence_radius": "100", "presence": "1", **formulas}
    derived = tuple(
        d.model_copy(update={"formula": want[d.name]}) if d.name in want else d for d in tpl.derived
    )
    return tpl.model_copy(update={"derived": derived})


def with_template(pack: RulePack, tpl: EntityTemplate) -> RulePack:
    """换掉第一个模板；例题卡按原来的视觉半径写的预期值不再验（卡本身还要用来放 NPC）。"""
    samples = tuple(
        x.model_copy(
            update={"expected": {k: v for k, v in x.expected.items() if k != "sight_radius"}}
        )
        for x in pack.samples
    )
    return pack.model_copy(update={"templates": (tpl, *pack.templates[1:]), "samples": samples})


def stealth_pack(search: str) -> RulePack:
    pack = magic_pack()
    tpl = presence_only(pack.templates[0]).model_copy(
        update={
            # 离得越远越难发现；对别的模板不隐匿
            "stealth": '(90 + distance) if observer.template == "person" else 0',
            "search": search,
        }
    )
    return with_template(pack, tpl)


def perceives(t: Table, observer: str, other: str) -> bool:
    space = t.engine._space(t.game_id)  # pyright: ignore[reportPrivateUsage]
    return other in space.perceived_by(observer)


def detected_by(t: Table, eid: str) -> list[str]:
    return cast(dict[str, Any], t.engine.world_state(t.game_id))["entities"][eid].get(
        "detected_by", []
    )


def test_hidden_until_found_and_attacking_reveals() -> None:
    t = setup_table("single", 2, pack=stealth_pack("1d20"))
    e, g = t.engine, t.game_id
    p0, p1 = t.players
    a, b = t.entities(p0)[0], t.entities(p1)[0]
    rolls = [
        x
        for x in e.view_for(g, "kp")
        if x.type == "dice_roll" and x.payload.get("reason") == "search"
    ]
    # 一开局就替两个人各掷了一次侦查（1d20 够不到 92），谁也没发现谁
    assert {(x.payload["entity"], x.payload["against"]) for x in rolls} == {(a, b), (b, a)}
    assert not perceives(t, b, a) and not perceives(t, a, b)
    wait(t, p0, 10)
    wait(t, p1, 10)
    e.close_round(g)
    e.begin_plan(g)
    bolt = e.use_entry(g, a, "bolt", b, {}, "偷袭")
    assert bolt.payload["unseen"] is True
    publish(t, only=t.players, uses=[UseResult(seq=bolt.seq)])
    # 攻击暴露给对象：b 发现了 a，a 还是没发现 b
    assert detected_by(t, a) == [b]
    assert perceives(t, b, a) and not perceives(t, a, b)


def test_search_that_beats_the_difficulty_finds_at_once() -> None:
    t = setup_table("single", 2, pack=stealth_pack("1000"))
    p0, p1 = t.players
    a, b = t.entities(p0)[0], t.entities(p1)[0]
    assert detected_by(t, a) == [b] and detected_by(t, b) == [a]
    assert perceives(t, a, b) and perceives(t, b, a)


def test_one_players_own_characters_never_hide_from_each_other() -> None:
    pack = magic_pack()
    tpl = presence_only(pack.templates[0]).model_copy(update={"stealth": "999", "search": "1d20"})
    t = setup_table(
        "single",
        2,
        pack=with_template(pack, tpl),
    )
    p0, p1 = t.players
    a, b = t.entities(p0)[0], t.entities(p1)[0]
    assert not perceives(t, a, b)  # 别人的角色照样藏得住
    # 同一个玩家的两个角色（例如主人和他隐身的召唤物）：不管隐匿公式怎么写，彼此都察觉得到
    t.engine.admin_patch(
        t.game_id,
        [
            PatchOp(op="replace", path=f"/controls/{p0}", value=[a, b]),
            PatchOp(op="replace", path=f"/controls/{p1}", value=[]),
        ],
    )
    assert perceives(t, a, b) and perceives(t, b, a)


def route_rolls(t: Table) -> list[dict[str, Any]]:
    return [
        cast(dict[str, Any], x.payload)
        for x in t.engine.view_for(t.game_id, "kp")
        if x.type == "dice_roll" and x.payload.get("reason") == "route_search"
    ]


def test_hiding_only_covers_presence_a_hider_in_plain_sight_is_seen() -> None:
    """气息遮蔽只藏气息：看得见的人照样看得见他（隐匿不影响视觉）。"""
    pack = magic_pack()
    tpl = presence_only(pack.templates[0], sight_radius="100").model_copy(
        update={"stealth": "999", "search": "1d20"}
    )
    t = setup_table("single", 2, pack=with_template(pack, tpl))
    p0, p1 = t.players
    a, b = t.entities(p0)[0], t.entities(p1)[0]
    space = t.engine._space(t.game_id)  # pyright: ignore[reportPrivateUsage]
    assert space.channels(a, b) == ("sight",)  # 看得见，但气息藏住了


def test_route_search_rolls_once_at_the_closest_point_and_finds_from_there() -> None:
    """一开始不在气息范围里，走到隐匿者跟前：途中在离得最近的那一刻补掷一次侦查；成功就从那一刻起感到他的气息，
    回合切在那一刻（向上取整到秒），发布后记进 detected_by。"""
    t = setup_table("single", 2, pack=stealth_pack("1000"))
    e, g = t.engine, t.game_id
    p0, p1 = t.players
    a, b = t.entities(p0)[0], t.entities(p1)[0]
    apart(t)  # (-90, -90) 和 (190, 190)：远远超出 100 米
    # 开局时挨着、已经互相发现、记过目击了：分开以后当作很久以前的事（不受碰面的冷却影响）
    e.admin_patch(
        g,
        [
            PatchOp(op="replace", path=f"/entities/{a}/detected_by", value=[]),
            PatchOp(op="replace", path=f"/entities/{b}/detected_by", value=[]),
            PatchOp(op="add", path=f"/entities/{a}/seen_at", value={}),
            PatchOp(op="add", path=f"/entities/{b}/seen_at", value={}),
        ],
    )
    walk(t, p0, Point(x=190, y=170, z=0))  # 停在 20 米外：最近点就是终点
    wait(t, p1, 3600)
    e.close_round(g)
    mine = [r for r in route_rolls(t) if r["entity"] == a and r["against"] == b]
    assert len(mine) == 1 and mine[0]["level"] == 1
    assert abs(float(mine[0]["distance"]) - 20) < 0.5
    _, end = e.round_window(g)
    assert end == math.ceil(float(mine[0]["at"]) - 1e-6)
    met = [c for c in e.contacts(g) if c["observer"] == a and c["target"] == b]
    assert (
        met
        and met[0]["channel"] == "presence"
        and float(cast(float, met[0]["from"])) >= float(mine[0]["at"]) - 0.01
    )
    publish(t, only=t.players)
    assert a in detected_by(t, b)


def test_route_search_count_does_not_depend_on_how_the_route_is_cut() -> None:
    """同一趟路分成很多段走（一串停靠点，一段一条），每对观察者和目标照样只补掷一次。"""
    t = setup_table("single", 2, pack=stealth_pack("1d20"))  # 1d20 够不到 90+ 的难度：一直没发现
    e, g = t.engine, t.game_id
    p0, p1 = t.players
    a, b = t.entities(p0)[0], t.entities(p1)[0]
    apart(t)
    stops = [Location(pos=Point(x=-90 + 28 * k, y=-90 + 26 * k, z=0)) for k in range(1, 10)]
    stops.append(Location(pos=Point(x=190, y=170, z=0)))
    items = tuple(ActionItem(actor=a, verb="go", destination=s) for s in stops)
    e.declare_action(p0, "go", Intent(items=items))
    wait(t, p1, 3600)
    e.close_round(g)
    pairs = [(r["entity"], r["against"]) for r in route_rolls(t)]
    assert pairs.count((a, b)) == 1 and pairs.count((b, a)) == 1
    assert all(r["level"] == 0 for r in route_rolls(t))


def test_no_extra_roll_for_shuffling_in_place() -> None:
    """开始时就在气息范围里（开始时掷过），这一轮没有走得更近：途中不补掷。"""
    t = setup_table("single", 2, pack=stealth_pack("1d20"))
    e, g = t.engine, t.game_id
    p0, p1 = t.players
    a = t.entities(p0)[0]
    start = cast(dict[str, Any], e.world_state(g))["entities"][a]["pos"]
    walk(t, p0, Point(x=start["x"] - 1, y=start["y"], z=0))  # 往外挪一米
    wait(t, p1, 3600)
    e.close_round(g)
    assert [r for r in route_rolls(t) if r["entity"] == a] == []
