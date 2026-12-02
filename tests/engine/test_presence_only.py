"""只感到气息、没看见的人：每轮换一套的匿名编号，不起代号、不给外观、不连已知情报；看见了才照常。"""

from __future__ import annotations

from typing import Any, cast

from smartkeeper.contracts import EntityTemplate, PatchOp, RulePack
from tests.engine.harness import Table, setup_table
from tests.engine.test_stealth import presence_only, with_template
from tests.engine.test_timeline import publish, wait
from tests.fixtures import load_pack


def blind_pack() -> RulePack:
    """人人看不见（视觉半径 0），100 米内感得到彼此的气息。"""
    pack = load_pack("single")
    tpl: EntityTemplate = presence_only(pack.templates[0])
    return with_template(pack, tpl)


def presence(t: Table, pid: str) -> list[dict[str, Any]]:
    scene = t.engine.scene(t.game_id, pid)
    return [p.model_dump(mode="json") for e in scene.entities for p in e.presence]


def test_presence_only_gets_an_anonymous_ref_that_changes_every_round() -> None:
    t = setup_table("single", 2, pack=blind_pack())
    e, g = t.engine, t.game_id
    p0, p1 = t.players
    theirs = t.entities(p1)[0]
    first = [x for x in presence(t, p0) if x["sensed"]]
    assert first and all(x["ref"].startswith("~") and x["note"] == "" for x in first)
    mine = next(x for x in first if e.names(t.game_id, p0).entity(x["ref"]) == theirs)
    # 不起代号：只感到气息的人不进他的代号表
    e.refresh_handles(g)
    assert theirs not in {h.entity_id for h in e.handles(p0)}
    # 澄清对话的状态切片里也没有外观和已知情报
    sl = cast(dict[str, Any], e.state_slice(g, p0))
    sensed = [x for ent in sl["entities"] for x in ent["perceived"] if x["handle"] == mine["label"]]
    assert sensed and sensed[0]["known"] == [] and "气息" in sensed[0]["appearance"]
    # 下一轮换一套编号：不能拿编号把不同轮的气息对上号
    wait(t, p0, 10)
    wait(t, p1, 10)
    e.close_round(g)
    publish(t, only=t.players)
    again = next(
        x
        for x in presence(t, p0)
        if x["sensed"] and e.names(t.game_id, p0).entity(x["ref"]) == theirs
    )
    assert again["ref"] != mine["ref"]


def test_seeing_someone_gives_a_nickname_again() -> None:
    """看得见了就照常起代号；以前看见过、现在只感到气息的，在场列表里照样匿名。"""
    t = setup_table("single", 2, pack=blind_pack())
    e, g = t.engine, t.game_id
    p0, p1 = t.players
    a, theirs = t.entities(p0)[0], t.entities(p1)[0]
    # 让 p0 看得见：给他的角色加一条视觉半径的修正
    e.admin_patch(
        g,
        [
            PatchOp(
                op="add",
                path=f"/entities/{a}/sheet/statuses",
                value=[{"tag": "eyes", "modifier": {"target": "sight_radius", "formula": "100"}}],
            )
        ],
    )
    e.refresh_handles(g)
    h = next(h for h in e.handles(p0) if h.entity_id == theirs)
    assert [x for x in presence(t, p0) if x["ref"] == h.ref and not x["sensed"]]
    # 又看不见了：代号还在（历史情报不删），但在场列表里只给匿名编号
    e.admin_patch(g, [PatchOp(op="replace", path=f"/entities/{a}/sheet/statuses", value=[])])
    now = presence(t, p0)
    assert theirs in {h.entity_id for h in e.handles(p0)}
    assert not [x for x in now if x["ref"] == h.ref]
    assert [x for x in now if x["sensed"] and e.names(t.game_id, p0).entity(x["ref"]) == theirs]
    # 名字表里也一样：此刻叫“气息XX”（确认框、报错、KP 的上下文都用它），代号只在“他是谁”的场合用；两个引用都认
    book = e.names(g, p0)
    who = book.now(theirs)
    assert who is not None and who.kind == "sensed" and book.label(theirs) == who.label
    known = book.known_as(theirs)
    assert known is not None and known.ref == h.ref
    assert book.entity(who.ref) == book.entity(h.ref) == theirs


def test_you_can_act_on_someone_you_only_sense() -> None:
    """只感到气息的人也能当行动的对象（例如对着气息施法）；他在这个玩家眼里叫“气息XX”，实体编号不露出来。"""
    from smartkeeper.contracts import ActionItem, Intent, TargetRef

    t = setup_table("single", 2, pack=blind_pack())
    e, g = t.engine, t.game_id
    p0, p1 = t.players
    a, theirs = t.entities(p0)[0], t.entities(p1)[0]
    item = ActionItem(actor=a, verb="hex", targets=(TargetRef(kind="entity", id=theirs),))
    e.declare_action(p0, "hex", Intent(items=(item,)))  # 以前：action.unknown_target
    book = e.names(g, p0)
    who = book.now(theirs)
    assert who is not None and who.kind == "sensed" and who.ref.startswith("~")
    assert theirs not in who.label
    assert book.label(a) == e.entity_name(g, a)
