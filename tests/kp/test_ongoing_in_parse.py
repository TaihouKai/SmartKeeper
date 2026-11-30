"""解析行动时，KP 看得到自己每个角色还没做完的行动：不写条目就照常继续，免得写一条“继续行动”把它取消了。"""

from __future__ import annotations

import json

from smartkeeper.contracts import ActionItem, Intent
from tests.kp.harness import new_game


def test_parse_context_lists_unfinished_actions() -> None:
    g = new_game(2)
    e = g.engine
    p0, p1 = g.players
    a, b = g.ents(p0)[0], g.ents(p1)[0]
    e.declare_action(
        p0, "wait long", Intent(items=(ActionItem(actor=a, verb="", act_seconds=600),))
    )
    e.declare_action(p1, "wait", Intent(items=(ActionItem(actor=b, verb="", act_seconds=10),)))
    e.close_round(g.game_id, forced=True)
    prompt, _ = g.kp.ctx.intent(p0, "等待")
    own = prompt.user.split("## 可指代的对象：玩家自己控制的实体（及各自的在场列表）", 1)[1]
    data = json.loads(own.split("\n## ", 1)[0].strip())
    assert data[0]["ongoing"]["left_seconds"] == 600
