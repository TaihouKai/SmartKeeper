"""确认框标出这份声明会取消哪些自己角色还没做完的行动。"""

from __future__ import annotations

from smartkeeper.contracts import ActionItem, Intent
from smartkeeper.web import views
from tests.engine.harness import setup_table


def test_echo_names_characters_whose_unfinished_action_gets_replaced() -> None:
    t = setup_table("multi", 1)
    e, g, pid = t.engine, t.game_id, t.players[0]
    a, b = t.entities(pid)[:2]
    e.declare_action(pid, "wait", Intent(items=(ActionItem(actor=a, verb="", act_seconds=600),)))
    e.close_round(g, forced=True)
    names = {x.entity_id: x.label for x in e.handles(pid)}
    both = Intent(
        items=(
            ActionItem(actor=a, verb="", act_seconds=5),
            ActionItem(actor=b, verb="", act_seconds=5),
        )
    )
    assert views.echo(e, g, pid, "x", both, "p").replaces == [names[a]]
    only_b = Intent(items=(ActionItem(actor=b, verb="", act_seconds=5),))
    assert views.echo(e, g, pid, "x", only_b, "p").replaces == []
