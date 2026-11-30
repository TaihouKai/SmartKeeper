"""裁定的上下文里每个实体都写明乘车情况：免得 KP 照前几轮的叙述，以为下了车的人还被载着。"""

from __future__ import annotations

from smartkeeper.contracts import PatchOp
from tests.kp.harness import new_game


def test_each_entity_line_says_who_rides_with_whom() -> None:
    g = new_game(3)
    a, b, c = (g.ents(p)[0] for p in g.players)
    g.engine.admin_patch(g.game_id, [PatchOp(op="add", path="/rides", value={b: a})])
    body = g.kp.ctx._round_body(g.game_id, include_results=False)  # pyright: ignore[reportPrivateUsage]
    line = {
        eid: next(x for x in body.splitlines() if x.startswith(f"- 实体 {eid}："))
        for eid in (a, b, c)
    }
    assert f"载着 ['{b}']" in line[a]
    assert f"坐在 {a} 开的交通工具上" in line[b]
    assert "不在任何交通工具上" in line[c]
