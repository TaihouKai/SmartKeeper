"""叙事内核的一步模型调用：截断了只问缺的部分。"""

from __future__ import annotations

import json

from smartkeeper.llm import FakeCall
from tests.kp.harness import new_game


def test_a_cut_answer_is_kept_and_only_the_rest_is_asked() -> None:
    g = new_game(2)
    p1, p2 = g.players
    a, b = g.ents(p1)[0], g.ents(p2)[0]
    names = g.engine.ledger_names(g.game_id)
    g.round_hooks[1] = {
        "public_events": [
            "{{" + a + "}} 打了 {{" + b + "}} 一巴掌 MARK_ONE",
            "{{" + b + "}} 踢了 {{" + a + "}} 一脚 MARK_TWO",
        ]
    }
    one = {
        "title": "一巴掌",
        "quote": f"{names[a]} 打了 {names[b]} 一巴掌 MARK_ONE",
        "actors": [a],
        "affected": [b],
    }
    two = {
        "title": "一脚",
        "quote": f"{names[b]} 踢了 {names[a]} 一脚 MARK_TWO",
        "actors": [b],
        "affected": [a],
    }
    seen: list[str] = []

    def recorder(call: FakeCall) -> str:
        text = json.dumps(call.messages, ensure_ascii=False)
        if "MARK_ONE" not in text:
            return json.dumps({"events": []})
        seen.append(text)
        if len(seen) == 1:  # 第一次：写到第二件事一半，到了输出上限
            whole = json.dumps({"events": [one, two]}, ensure_ascii=False)
            g.llm.cut_next("ledger")  # 这一次回答之后报“到了输出上限”
            return whole[: whole.index('"一脚"') + 3]
        return json.dumps({"events": [two]}, ensure_ascii=False)

    g.llm.on("ledger", recorder)
    g.play_round()
    assert len(seen) == 2
    titles = sorted(
        str(x.get("title")) for x in g.engine.ledger(g.game_id)[1] if x.get("type") == "event"
    )
    assert titles == ["一巴掌", "一脚"]
