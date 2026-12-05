"""范围技能按范围放：瞄地图上的一点（不用选人），范围从使用者朝那一点展开；长条两头是平的、长度是总长；
瞄准时的预览（轮廓、范围里会受影响的人）和结算时是同一个算法。"""

from __future__ import annotations

from typing import Any, cast

import pytest

from smartkeeper.contracts import (
    ComposedAction,
    GroupPreset,
    JsonValue,
    Location,
    ParamDef,
    PatchOp,
    Point,
    RulePack,
    ShapeDef,
    TargetRef,
    ValidationFailed,
)
from smartkeeper.rules import RulesService
from tests.engine.harness import Table, setup_table
from tests.engine.test_uses import begin
from tests.fixtures import load_pack


def beam_pack(affects: str = "", kp_param: bool = False) -> RulePack:
    """beam：从自己朝瞄的方向、长 100 米、宽 20 米的长条；zap：单体。
    kp_param：beam 带一个由 KP 按局面定的参数（这种技能引擎不自动用，留给 KP 规划时声明）。"""
    pack = load_pack("single")
    tpl = pack.templates[0]
    g = tpl.groups[0]
    extra = f'\naffects = "{affects}"' if affects else ""
    presets = (
        GroupPreset(
            name="beam",
            fields={"level": 1},
            config=f"shape = capsule(length=100, width=20){extra}",
            script="target.damage(1 + this.foe)" if kp_param else "target.damage(1)",
            params=(
                (ParamDef(name="foe", label="宿敌", choices=("否=0", "是=1"), by_kp=True),)
                if kp_param
                else ()
            ),
        ),
        GroupPreset(name="zap", fields={"level": 1}, script="target.damage(1)"),
        # drop：在自己 150 米内选一点，以它为中心、边长 20 米的立方体（从天而降的一击）
        GroupPreset(
            name="drop",
            fields={"level": 1},
            config="range = 150\nshape = cube(size=20)",
            script="target.damage(1)",
        ),
    )
    g2 = g.model_copy(
        update={
            "presets": (*g.presets, *presets),
            "shapes": ShapeDef(allowed=("sphere", "capsule", "cube")),
        }
    )
    tpl2 = tpl.model_copy(update={"groups": (g2, *tpl.groups[1:])})
    return pack.model_copy(update={"templates": (tpl2, *pack.templates[1:])})


Y = -40.0
EYES: JsonValue = [{"tag": "eyes", "modifier": {"target": "sight_radius", "formula": "200"}}]


def table(affects: str = "", eyes: bool = False, kp_param: bool = False) -> tuple[Table, str, str]:
    pack = beam_pack(affects, kp_param)
    assert RulesService().validate_pack(pack) == []
    t = setup_table("single", 2, pack=pack)
    a, b = (t.entities(p)[0] for p in t.players)
    # 都在楼的南边空地上：a 在 (0, Y)；b 在它正东 50 米；npc_1 在它正南 50 米
    t.engine.admin_patch(
        t.game_id,
        [
            PatchOp(op="replace", path=f"/entities/{a}/pos", value={"x": 0, "y": Y, "z": 0}),
            PatchOp(op="replace", path=f"/entities/{b}/pos", value={"x": 50, "y": Y, "z": 0}),
            PatchOp(op="replace", path="/entities/npc_1/pos", value={"x": 0, "y": Y - 50, "z": 0}),
            # 测试规则包里的人默认谁也看不见谁：要预览标出人，先让两个玩家的角色看得见
            *(
                PatchOp(op="add", path=f"/entities/{x}/sheet/statuses", value=EYES)
                for x in ((a, b) if eyes else ())
            ),
        ],
    )
    t.engine.refresh_handles(t.game_id)
    return t, a, b


def hit_by(t: Table, first: Any) -> set[str]:
    others = [
        cast(dict[str, Any], x)["target"]
        for x in t.engine.planned_uses(t.game_id)
        if cast(dict[str, Any], x)["area_of"] == first.seq
    ]
    return {x for x in [first.payload["target"], *others] if x}


def test_aiming_at_a_point_turns_the_strip_that_way() -> None:
    t, a, b = table()
    begin(t)
    e, g = t.engine, t.game_id
    east = e.use_entry(g, a, "beam", None, {}, "x", aim=Point(x=100, y=Y, z=0))
    assert hit_by(t, east) == {b}
    south = e.use_entry(g, a, "beam", None, {}, "x", aim=Point(x=0, y=Y - 100, z=0))
    assert hit_by(t, south) == {"npc_1"}
    # 单体技能不瞄点：还是要选人
    with pytest.raises(ValidationFailed) as ex:
        e.use_entry(g, a, "zap", None, {}, "x", aim=Point(x=100, y=Y, z=0))
    assert ex.value.code == "use.needs_target"


def test_the_strip_has_flat_ends_and_its_length_is_the_whole_length() -> None:
    """长 100 米、宽 20 米：正前方 105 米的人不在里面（以前两头是半圆，会多出 10 米）。"""
    t, a, b = table()
    t.engine.admin_patch(
        t.game_id,
        [PatchOp(op="replace", path=f"/entities/{b}/pos", value={"x": 105, "y": Y, "z": 0})],
    )
    begin(t)
    u = t.engine.use_entry(t.game_id, a, "beam", None, {}, "x", aim=Point(x=10, y=Y, z=0))
    assert hit_by(t, u) == set()


def test_a_planned_area_skill_keeps_the_point_and_uses_it_when_resolved() -> None:
    t, a, b = table()
    e, g = t.engine, t.game_id
    p0 = t.players[0]
    east = TargetRef(kind="point", point=Point(x=100, y=Y, z=0))
    with pytest.raises(ValidationFailed) as ex:
        e.compose_intent(g, p0, [ComposedAction(actor=a, entry="zap", target=east)])
    assert ex.value.code == "use.not_area"
    intent = e.compose_intent(g, p0, [ComposedAction(actor=a, entry="beam", target=east)])
    e.declare_action(p0, "beam", intent)
    from tests.engine.test_timeline import wait

    wait(t, t.players[1], 10)
    e.close_round(g)
    step = e.activities(g)[a].steps[0]
    assert step.aim == Point(x=100, y=Y, z=0) and step.targets == ()
    e.begin_plan(g)
    assert e.auto_uses(g) == []
    used = [cast(dict[str, Any], x) for x in e.planned_uses(g)]
    assert {x["target"] for x in used} == {b}


def test_a_planned_area_skill_with_a_kp_parameter_still_goes_where_it_was_aimed() -> None:
    """有 KP 定的参数的范围技能：引擎不自动用；KP 规划时声明了，就按玩家瞄的点放（KP 不用再给对象），
    KP 只补他定的参数。以前 KP 声明的没有瞄准点，被当成“没选对象”丢掉，技能等于没放。"""
    t, a, b = table(kp_param=True)
    e, g = t.engine, t.game_id
    p0 = t.players[0]
    east = TargetRef(kind="point", point=Point(x=100, y=Y, z=0))
    intent = e.compose_intent(g, p0, [ComposedAction(actor=a, entry="beam", target=east)])
    e.declare_action(p0, "beam", intent)
    from tests.engine.test_timeline import wait

    wait(t, t.players[1], 10)
    e.close_round(g)
    e.begin_plan(g)
    assert e.auto_uses(g) == []
    assert e.planned_uses(g) == []  # 留给 KP
    assert e.use_declared(g, a, "beam", {"foe": 1}, "KP")
    used = [cast(dict[str, Any], x) for x in e.planned_uses(g)]
    assert {x["target"] for x in used} == {b}
    assert all(cast(dict[str, Any], x["params"])["foe"] == 1 for x in used)
    # 第二次声明（或者不是玩家点的技能）不算这一步
    assert not e.use_declared(g, a, "beam", {}, "KP")


def test_the_preview_draws_the_strip_and_marks_who_is_in_it() -> None:
    t, a, b = table(affects="enemies", eyes=True)
    e, g = t.engine, t.game_id
    p0 = t.players[0]
    out = e.aim_preview(g, p0, a, "beam", Point(x=100, y=Y, z=0))
    # 两头的圆：在 x=0 和 x=100 两个竖直平面上（两头是平的），半径 10 米（宽 20 米）
    assert len(out.rings) == 2
    assert [{round(q.x) for q in r} for r in out.rings] == [{0}, {100}]
    for r in out.rings:
        assert min(q.y for q in r) == pytest.approx(Y - 10) and max(
            q.y for q in r
        ) == pytest.approx(Y + 10)
        assert min(q.z for q in r) == pytest.approx(-10) and max(q.z for q in r) == pytest.approx(
            10
        )
    # 看得见 b（在长条里）和 npc_1（在南边，不在里面）；只标 b
    assert set(out.hits) == {b}
    # 看不见的人不标：b 进了楼（a 在楼外看不见他），范围照样罩住他（长条不受墙挡），但不告诉 p0
    e.admin_patch(
        g,
        [
            PatchOp(op="replace", path=f"/entities/{b}/pos", value={"x": 50, "y": 10, "z": 0}),
            PatchOp(op="replace", path=f"/entities/{b}/inside", value="bldg_low"),
        ],
    )
    through = e.aim_preview(g, p0, a, "beam", Point(x=50, y=10, z=0))
    assert through.hits == ()
    space = e._space(g)  # pyright: ignore[reportPrivateUsage]
    shape = e._cfg(  # pyright: ignore[reportPrivateUsage]
        {"config": "shape = capsule(length=100, width=20)"}
    ).shape
    assert shape is not None
    _, inside = e._in_shape(space, a, space.bodies[a].pos, Point(x=50, y=10, z=0), shape)  # pyright: ignore[reportPrivateUsage]
    assert b in inside
    # 从计划里的停靠点出手：范围从那里展开
    moved = e.aim_preview(g, p0, a, "beam", Point(x=100, y=Y, z=0), start=Point(x=-20, y=Y, z=0))
    assert [{round(q.x) for q in r} for r in moved.rings] == [{-20}, {80}]
    with pytest.raises(ValidationFailed):
        e.aim_preview(g, p0, a, "zap", Point(x=100, y=Y, z=0))


def test_the_preview_leaves_out_your_own_side_when_it_only_hits_enemies() -> None:
    t, a, b = table(affects="enemies", eyes=True)
    e, g = t.engine, t.game_id
    p0, p1 = t.players
    assert b in e.aim_preview(g, p0, a, "beam", Point(x=100, y=Y, z=0)).hits
    # 结盟以后 b 是友军：只打敌人的范围不标他
    to_b, to_a = e.names(g, p0).known_as(b), e.names(g, p1).known_as(a)
    assert to_b is not None and to_a is not None
    e.propose_alliance(g, p0, to_b.ref)
    e.propose_alliance(g, p1, to_a.ref)
    after = e.aim_preview(g, p0, a, "beam", Point(x=100, y=Y, z=0))
    assert b not in after.hits


def test_a_cube_lands_where_you_aim_and_reaches_behind_you() -> None:
    """立方体以瞄准点为中心：瞄 b 就只罩住 b（不是从自己展开）；罩住自己身边时，身后的人也打得到。"""
    t, a, b = table()
    begin(t)
    e, g = t.engine, t.game_id
    on_b = e.use_entry(g, a, "drop", None, {}, "x", aim=Point(x=50, y=Y, z=0))
    assert hit_by(t, on_b) == {b}
    # 边长 20：瞄准点离 b 11 米时，b 在立方体外
    beside = e.use_entry(g, a, "drop", None, {}, "x", aim=Point(x=50, y=Y + 11, z=0))
    assert hit_by(t, beside) == set()
    t.engine.admin_patch(
        g, [PatchOp(op="replace", path="/entities/npc_1/pos", value={"x": -8, "y": Y, "z": 0})]
    )
    # 朝东瞄 2 米外：npc_1 在使用者身后（西边 8 米），一样在立方体里；使用者自己不算
    around = e.use_entry(g, a, "drop", None, {}, "x", aim=Point(x=2, y=Y, z=0))
    assert hit_by(t, around) == {"npc_1"}


def test_a_cube_is_level_faces_you_and_stays_within_range() -> None:
    t, a, _ = table()
    e, g, p0 = t.engine, t.game_id, t.players[0]
    out = e.aim_preview(g, p0, a, "drop", Point(x=100, y=Y, z=0))
    assert out.in_range
    pts = [p for ring in out.rings for p in ring]
    # 以 (100, Y, 0) 为中心、边长 20，一面朝着西边的使用者：x、y 各 ±10，上下各 10
    assert min(p.x for p in pts) == pytest.approx(90) and max(p.x for p in pts) == pytest.approx(
        110
    )
    assert min(p.y for p in pts) == pytest.approx(Y - 10) and max(
        p.y for p in pts
    ) == pytest.approx(Y + 10)
    assert min(p.z for p in pts) == pytest.approx(-10) and max(p.z for p in pts) == pytest.approx(
        10
    )
    assert not e.aim_preview(g, p0, a, "drop", Point(x=200, y=Y, z=0)).in_range
    begin(t)
    with pytest.raises(ValidationFailed) as ex:
        e.use_entry(g, a, "drop", None, {}, "x", aim=Point(x=200, y=Y, z=0))
    assert ex.value.code == "use.out_of_range"


def _fire(t: Table, first: list[ComposedAction], second: list[ComposedAction]) -> set[str]:
    """两个玩家各自交上行动，结算这一轮，返回 a 的光束打到的人。"""
    e, g = t.engine, t.game_id
    for pid, acts in zip(t.players, (first, second), strict=True):
        e.declare_action(pid, "go", e.compose_intent(g, pid, acts))
    e.close_round(g)
    e.begin_plan(g)
    e.auto_uses(g)
    used = [cast(dict[str, Any], x) for x in e.planned_uses(g)]
    return {str(x["target"]) for x in used if x.get("target")}


def test_a_skill_goes_off_from_where_you_stopped() -> None:
    """先往北走 100 米再朝东放光束：从走到的地方放，打不到原地东边的 b。
    以前结算用的是本轮开始时的位置，光束从原地放出去，打中了 b。"""
    from tests.engine.test_timeline import wait

    t, a, _ = table()
    north = Location(pos=Point(x=0, y=Y + 100, z=0))
    east = TargetRef(kind="point", point=Point(x=1000, y=Y + 100, z=0))
    mine = [
        ComposedAction(actor=a, destination=north, roads=False),
        ComposedAction(actor=a, entry="beam", target=east),
    ]
    e, g = t.engine, t.game_id
    e.declare_action(t.players[0], "go", e.compose_intent(g, t.players[0], mine))
    wait(t, t.players[1], 600)
    e.close_round(g)
    e.begin_plan(g)
    e.auto_uses(g)
    assert [cast(dict[str, Any], x)["target"] for x in e.planned_uses(g)] == [None]


def test_whoever_has_moved_out_of_the_area_by_then_is_not_hit() -> None:
    """a 原地等 30 秒再朝东放 20 米宽的光束；b 同时往北走，30 秒时已经走出光束：打不到。"""
    t, a, b = table()
    east = TargetRef(kind="point", point=Point(x=100, y=Y, z=0))
    away = Location(pos=Point(x=50, y=Y + 200, z=0))
    hit = _fire(
        t,
        [
            ComposedAction(actor=a, wait_seconds=30),
            ComposedAction(actor=a, entry="beam", target=east),
        ],
        [ComposedAction(actor=b, destination=away, roads=False)],
    )
    assert b not in hit
