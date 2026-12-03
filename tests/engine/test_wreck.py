"""能毁楼的范围技能（设置里 destroys_buildings = True）：用了以后，范围里每栋楼从被打到的最低处往上那一截，
被扫掉的体积够规则包的 destroy_share 就从那里往上毁掉。默认不毁楼。

小地图：Tower 占 0..20 × 0..20、高 30；Low House 占 40..60 × 0..20、高 10。使用者站在 Tower 南边 (10, -40)，
朝北放一道长 100 米、宽 60 米的长条：Tower 几乎整栋在里面，Low House 只擦到边。"""

from __future__ import annotations

from typing import Any, cast

from smartkeeper.contracts import GroupPreset, PatchOp, Point, RulePack, ShapeDef, UseResult
from smartkeeper.rules import RulesService
from tests.engine.harness import Table, setup_table
from tests.engine.test_timeline import publish
from tests.engine.test_uses import begin
from tests.fixtures import load_pack


def pack(destroys: bool, share: float = 0.5) -> RulePack:
    base = load_pack("single")
    tpl = base.templates[0]
    g = tpl.groups[0]
    flag = "\ndestroys_buildings = True" if destroys else ""
    beam = GroupPreset(
        name="cannon",
        fields={"level": 1},
        config=f"shape = capsule(length=100, width=60){flag}",
        script="target.damage(1)",
    )
    g2 = g.model_copy(
        update={"presets": (*g.presets, beam), "shapes": ShapeDef(allowed=("capsule",))}
    )
    tpl2 = tpl.model_copy(update={"groups": (g2, *tpl.groups[1:])})
    return base.model_copy(
        update={"templates": (tpl2, *base.templates[1:]), "destroy_share": share}
    )


def fire(destroys: bool, share: float = 0.5, listed: bool = True) -> tuple[Table, Any]:
    p = pack(destroys, share)
    assert RulesService().validate_pack(p) == []
    t = setup_table("single", 2, pack=p)
    a = t.entities(t.players[0])[0]
    t.engine.admin_patch(
        t.game_id,
        [PatchOp(op="replace", path=f"/entities/{a}/pos", value={"x": 10, "y": -40, "z": 0})],
    )
    begin(t)
    u = t.engine.use_entry(t.game_id, a, "cannon", None, {}, "x", aim=Point(x=10, y=60, z=0))
    publish(t, only=t.players, uses=[UseResult(seq=u.seq)] if listed else [])
    return t, u


def wrecked(t: Table) -> dict[str, Any]:
    changes = cast(list[dict[str, Any]], t.engine.world_state(t.game_id)["map_changes"])
    return {c["feature"]: c["above_z"] for c in changes}


def test_by_default_an_area_skill_leaves_buildings_alone() -> None:
    t, u = fire(destroys=False)
    assert u.payload["buildings"] == []
    assert wrecked(t) == {}


def test_a_building_destroying_skill_takes_down_what_it_mostly_covers() -> None:
    t, u = fire(destroys=True)
    hit = {b["feature"]: b for b in cast(list[dict[str, Any]], u.payload["buildings"])}
    assert set(hit) == {"bldg_tower"}  # Low House 只擦到边
    assert hit["bldg_tower"]["share"] > 0.9
    assert wrecked(t) == {"bldg_tower": None}  # 从地面起打到：整栋


def test_the_threshold_comes_from_the_rulebook() -> None:
    t, u = fire(destroys=True, share=1.0)  # 要整整扫掉才算：Tower 顶上一角没扫到
    assert u.payload["buildings"] == []
    assert wrecked(t) == {}


def test_nothing_happens_until_the_use_is_listed() -> None:
    t, _ = fire(destroys=True, listed=False)
    assert wrecked(t) == {}


def test_the_switch_needs_an_area() -> None:
    base = load_pack("single")
    tpl = base.templates[0]
    g = tpl.groups[0]
    bad = GroupPreset(name="poke", fields={"level": 1}, config="destroys_buildings = True")
    g2 = g.model_copy(update={"presets": (*g.presets, bad)})
    p = base.model_copy(
        update={"templates": (tpl.model_copy(update={"groups": (g2, *tpl.groups[1:])}),)}
    )
    codes = {x.code for x in RulesService().validate_pack(p)}
    assert "config.destroys_needs_shape" in codes
