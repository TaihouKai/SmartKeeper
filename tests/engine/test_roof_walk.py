"""在斜屋顶上走：贴着屋顶走过去；太陡的屋顶站不住（按角色卡上能走的坡度）。"""

from __future__ import annotations

import math

import pytest

from smartkeeper.contracts import ActionItem, Intent, Location, Point, ValidationFailed
from tests.engine.harness import Table, setup_table
from tests.engine.test_flight import place

GENTLE = 10 + 5 * math.tan(math.radians(30))
STEEP = 10 + 5 * math.tan(math.radians(60))


def roof_z(y: float, ridge: float) -> float:
    return ridge - (ridge - 10) * abs(y - 5) / 5


def walker() -> tuple[Table, str, str]:
    t = setup_table("single", 2, map_id="roofs")
    p0 = t.players[0]
    return t, p0, t.entities(p0)[0]


def test_walking_across_a_gentle_roof_stays_on_it() -> None:
    t, p0, ent = walker()
    place(t, ent, 2, 1, roof_z(1, GENTLE), "bldg_gentle")
    to = Point(x=18, y=9, z=roof_z(9, GENTLE))
    pts, _, _ = t.engine.preview_route(t.game_id, p0, ent, Location(pos=to, inside="bldg_gentle"))
    assert pts[-1] == to
    for p in pts:
        assert p.z == pytest.approx(roof_z(p.y, GENTLE), abs=1e-6)  # 一直在屋顶上，没有下楼
    assert any(abs(p.y - 5) < 0.2 for p in pts)  # 翻过屋脊


def test_a_roof_steeper_than_the_character_can_walk_is_refused() -> None:
    t, p0, ent = walker()
    place(t, ent, 2, 1, roof_z(1, GENTLE), "bldg_gentle")

    def codes(to: Point, inside: str) -> set[str]:
        item = ActionItem(actor=ent, verb="go", destination=Location(pos=to, inside=inside))
        with pytest.raises(ValidationFailed) as err:
            t.engine.declare_action(p0, "x", Intent(items=(item,)))
        return {p.code for p in err.value.problems}

    assert "space.too_steep" in codes(Point(x=50, y=2.5, z=roof_z(2.5, STEEP)), "bldg_steep")
    # 30° 的屋顶站得住：不报这个错（交上去没问题）
    ok = ActionItem(
        actor=ent,
        verb="go",
        destination=Location(pos=Point(x=10, y=7, z=roof_z(7, GENTLE)), inside="bldg_gentle"),
    )
    t.engine.declare_action(p0, "x", Intent(items=(ok,)))
