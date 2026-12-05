"""蓄力与特殊应对：察觉到别人在蓄力时回合切在那一刻、察觉到的玩家下一轮一定能先应对；改主意接着蓄同一个技能
不重新蓄；没写 reactions 的技能用规则包默认的应对，带那个标签的技能能拿来应对。"""

from __future__ import annotations

from typing import Any, cast

from smartkeeper.contracts import (
    Activity,
    ComposedAction,
    GroupPreset,
    Location,
    PatchOp,
    Point,
    RulePack,
    ShapeDef,
    Step,
    TargetRef,
)
from smartkeeper.engine.timeline import charging, keep_charge
from tests.engine.harness import Table, setup_table
from tests.engine.test_aim import EYES, Y
from tests.engine.test_timeline import publish, wait
from tests.engine.test_uses import begin
from tests.fixtures import load_pack


def charge_pack() -> RulePack:
    """charged：蓄力 5 秒、从自己朝瞄的方向 100 米长、4 米宽的光束；plain：同样的光束、写明不能应对；
    vanish：带 special 标签、只能拿来应对。规则包默认的应对是 special。"""
    pack = load_pack("single")
    tpl = pack.templates[0]
    g = tpl.groups[0]
    beam = "shape = capsule(length=100, width=4)"
    presets = (
        GroupPreset(
            name="charged",
            fields={"level": 1},
            config=f"cast_time = seconds(5)\n{beam}",
            script="target.damage(1)",
        ),
        GroupPreset(
            name="plain",
            fields={"level": 1},
            config=f"reactions = []\n{beam}",
            script="target.damage(1)",
        ),
        GroupPreset(name="area", fields={"level": 1}, config=beam, script="target.damage(1)"),
        GroupPreset(
            name="vanish",
            fields={"level": 1},
            config='tags = ["special"]\nreaction_only = True\ntarget = "self"',
            script="self.hp += 0",
        ),
    )
    g2 = g.model_copy(
        update={
            "presets": (*g.presets, *presets),
            "shapes": ShapeDef(allowed=("capsule",)),
            "timing": True,
            "reactions": True,
        }
    )
    tpl2 = tpl.model_copy(update={"groups": (g2, *tpl.groups[1:])})
    return pack.model_copy(
        update={"templates": (tpl2, *pack.templates[1:]), "default_reactions": ("special",)}
    )


def table(eyes: bool = True, far: bool = False) -> tuple[Table, str, str]:
    """a 在 (0, Y)，b 在它正东 50 米（far 时 3 公里外，谁也察觉不到谁）；eyes 让两人看得更远。"""
    t = setup_table("single", 2, pack=charge_pack())
    a, b = (t.entities(p)[0] for p in t.players)
    t.engine.admin_patch(
        t.game_id,
        [
            PatchOp(op="replace", path=f"/entities/{a}/pos", value={"x": 0, "y": Y, "z": 0}),
            PatchOp(
                op="replace",
                path=f"/entities/{b}/pos",
                value={"x": 3000 if far else 50, "y": Y, "z": 0},
            ),
            PatchOp(op="replace", path="/entities/npc_1/pos", value={"x": 0, "y": Y - 500, "z": 0}),
            *(
                PatchOp(op="add", path=f"/entities/{x}/sheet/statuses", value=EYES)
                for x in ((a, b) if eyes else ())
            ),
        ],
    )
    t.engine.refresh_handles(t.game_id)
    return t, a, b


EAST = TargetRef(kind="point", point=Point(x=100, y=Y, z=0))


def test_an_area_skill_without_reactions_takes_the_rulebook_default() -> None:
    """没写 reactions：对方可以用带 special 标签的技能应对；写了 reactions = [] 就不能。"""
    t, a, _ = table()
    begin(t)
    e, g, p1 = t.engine, t.game_id, t.players[1]
    e.use_entry(g, a, "area", None, {}, "x", aim=EAST.point)
    asked = e.reaction_prompts(g, p1)
    assert [[s.entry for s in x.skills] for x in asked] == [["vanish"]]
    t2, a2, _ = table()
    begin(t2)
    t2.engine.use_entry(t2.game_id, a2, "plain", None, {}, "x", aim=EAST.point)
    assert t2.engine.reaction_prompts(t2.game_id, t2.players[1]) == []


def test_without_a_matching_skill_nobody_waits() -> None:
    """对方手上没有能用的应对（规则包没有默认）：不等他，当场判定。"""
    t, a, _ = table()
    pack = t.engine.rulepack(t.game_id)
    assert pack.default_reactions == ("special",)
    begin(t)
    e, g = t.engine, t.game_id
    used = e.use_entry(g, a, "plain", None, {}, "x", aim=EAST.point)
    assert cast(dict[str, Any], used.payload)["waiting_for"] is None
    assert cast(dict[str, Any], used.payload)["hit"] is True


def test_seeing_someone_start_charging_cuts_the_round_and_lets_you_get_away() -> None:
    """a 蓄力 5 秒朝东放光束；b 看得见 a：回合切在蓄力开始的那一刻，b 收到通知，下一轮回合一定等 b。
    b 往北跑开，5 秒时已经出了光束：打不到。a 的蓄力照常进行，不再重复通知。"""
    t, a, b = table()
    e, g = t.engine, t.game_id
    p0, p1 = t.players
    e.declare_action(
        p0, "go", e.compose_intent(g, p0, [ComposedAction(actor=a, entry="charged", target=EAST)])
    )
    wait(t, p1, 600)
    e.close_round(g)
    assert e.round_window(g) == (0, 0)
    assert [(x["observer"], x["source"]) for x in e.charges_seen(g)] == [(b, a)]
    assert "charge" in e.outcome_reasons(g)[p1]
    publish(t, only=[p0, p1])
    told = [x for x in e.view_for(g, p1) if x.type == "charge_noticed"]
    assert len(told) == 1 and told[0].payload["observer"] == b
    assert not [x for x in e.view_for(g, p0) if x.type == "charge_noticed"]
    assert e.required_players(g) == [p1]
    away = Location(pos=Point(x=50, y=Y + 100, z=0))
    e.declare_action(
        p1, "run", e.compose_intent(g, p1, [ComposedAction(actor=b, destination=away, roads=False)])
    )
    e.close_round(g)
    assert e.round_window(g) == (0, 5)
    assert e.charges_seen(g) == []
    e.begin_plan(g)
    e.auto_uses(g)
    hit = {cast(dict[str, Any], x)["target"] for x in e.planned_uses(g)}
    assert b not in hit


def test_someone_who_does_not_notice_the_charge_is_not_told() -> None:
    t, a, _ = table(eyes=False, far=True)
    e, g = t.engine, t.game_id
    p0, p1 = t.players
    e.declare_action(
        p0, "go", e.compose_intent(g, p0, [ComposedAction(actor=a, entry="charged", target=EAST)])
    )
    wait(t, p1, 600)
    e.close_round(g)
    assert e.charges_seen(g) == []
    assert e.round_window(g) == (0, 5)


def test_changing_your_mind_keeps_the_charge_for_the_same_skill() -> None:
    """a 蓄力 5 秒；第 2 秒回合结束（b 的行动做完）。a 改主意、还是用同一个技能（换个瞄准点）：
    已经蓄的 2 秒不作废，3 秒后放出去。"""
    t, a, b = table(eyes=False, far=True)
    e, g = t.engine, t.game_id
    p0, p1 = t.players
    e.declare_action(
        p0, "go", e.compose_intent(g, p0, [ComposedAction(actor=a, entry="charged", target=EAST)])
    )
    wait(t, p1, 2)
    e.close_round(g)
    assert e.round_window(g) == (0, 2)
    publish(t, only=[p0, p1])
    north = TargetRef(kind="point", point=Point(x=0, y=Y + 100, z=0))
    e.declare_action(
        p0,
        "again",
        e.compose_intent(g, p0, [ComposedAction(actor=a, entry="charged", target=north)]),
    )
    wait(t, p1, 600)
    e.close_round(g)
    act = e.activities(g)[a]
    assert act.start == 2 and act.end == 5 and act.steps[0].aim == north.point
    del b


def test_charging_and_keep_charge() -> None:
    step = Step(item="i1", entry="x", act=10)
    act = Activity(player="p", start=0, end=10, steps=(step,))
    assert charging(act, 4) == ("x", 4)
    assert charging(act, 0) is None and charging(act, 10) is None
    again = Activity(player="p", start=4, end=14, steps=(Step(item="i2", entry="x", act=10),))
    kept = keep_charge(again, "x", 4)
    assert kept.end == 10 and kept.steps[0].act == 6
    other = Activity(player="p", start=4, end=14, steps=(Step(item="i2", entry="y", act=10),))
    assert keep_charge(other, "x", 4) == other
    moved = Activity(
        player="p", start=4, end=24, steps=(Step(item="i2", entry="x", move=10, act=10),)
    )
    assert keep_charge(moved, "x", 4) == moved
