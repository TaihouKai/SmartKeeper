"""设了 present 的设置物（警戒结界）：布下时就在范围里的活人，在布下之后那一轮的开头触发一次；之后只算进来的。"""

from __future__ import annotations

import pytest

from smartkeeper.contracts import DEAD_TAG, PatchOp, PlaceIn, Point, ValidationFailed
from tests.engine.harness import setup_table
from tests.engine.test_timeline import publish, trap_pack, wait


def test_a_ward_senses_whoever_is_already_inside_once() -> None:
    t = setup_table("single", 3, pack=trap_pack("placement(radius=100, perceive=0, present=True)"))
    e, g = t.engine, t.game_id
    p0, p1, p2 = t.players
    e0, e1, e2 = (t.entities(p)[0] for p in t.players)
    spots = {e0: (100, 100), e1: (150, 100), e2: (140, 100)}
    e.admin_patch(
        g,
        [
            PatchOp(op="replace", path=f"/entities/{x}/pos", value={"x": a, "y": b, "z": 0})
            for x, (a, b) in spots.items()
        ]
        + [PatchOp(op="add", path=f"/entities/{e2}/sheet/statuses/-", value={"tag": DEAD_TAG})],
    )
    wait(t, p0, 10)
    wait(t, p1, 300)
    e.close_round(g, forced=True)
    item = e.activities(g)[e0].steps[0].item
    publish(
        t,
        only=t.players,
        placements=[PlaceIn(owner=e0, entry="trap", at=Point(x=100, y=100), because=item)],
    )
    assert e.world_state(g)["placements"]["pl_1_1"]["present"] is True  # type: ignore[index]
    # 下一轮：e1 一直站在结界里，算触发（死了的 e2 不算）；设置者的玩家（行动还没做完）也必须有结果
    wait(t, p0, 600)
    e.close_round(g, forced=True)
    assert e.placement_report(g)["triggered_this_round"] == {"pl_1_1": [e1]}
    with pytest.raises(ValidationFailed) as err:
        e.apply_adjudication(g, t.simple_adjudication(only=[p1, p2]))
    assert "adj.triggered_needs_outcome" in {p.code for p in err.value.problems}
    publish(t, only=t.players)
    # 再下一轮：没人进出，不再触发
    wait(t, p1, 10)
    e.close_round(g, forced=True)
    assert e.placement_report(g)["triggered_this_round"] == {}
