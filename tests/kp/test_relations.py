"""人与人的关系和称呼：记账员读出来，裁定看到这些人之间的关系，反馈和 NPC 对话照记下的称呼叫人。"""

from __future__ import annotations

import json

from smartkeeper.contracts import PatchOp
from smartkeeper.llm import FakeCall
from tests.kp.harness import new_game


def test_relations_and_forms_of_address_reach_the_adjudication_and_the_feedback() -> None:
    g = new_game(2)
    p1, p2 = g.players
    a, b = g.ents(p1)[0], g.ents(p2)[0]
    names = g.engine.ledger_names(g.game_id)
    thief = "npc_thief"
    g.round_hooks[1] = {
        "public_events": [
            "{{" + thief + "}} 冲 {{" + a + "}} 喊了一声小鬼 REL_MARK",
            "{{" + a + "}} 和 {{" + b + "}} 结为盟友 ALLY_MARK",
        ]
    }
    called = f"{names[thief]} 冲 {names[a]} 喊了一声小鬼 REL_MARK"
    allied = f"{names[a]} 和 {names[b]} 结为盟友 ALLY_MARK"

    def recorder(call: FakeCall) -> str:
        text = json.dumps(call.messages, ensure_ascii=False)
        if "REL_MARK" not in text:
            return json.dumps({"events": []})
        return json.dumps(
            {
                "events": [{"title": "结盟", "quote": allied, "actors": [a, b]}],
                "relations": [
                    {
                        "people": [a, b],
                        "bond": "盟友",
                        "views": [{"who": b, "sees": "可靠但莽撞"}],
                        "quote": allied,
                    },
                    {
                        "people": [thief, a],
                        "bond": "冤家",
                        "address": [
                            {
                                "by": thief,
                                "to": a,
                                "term": "小鬼",
                                "use": "usually",
                                "quote": called,
                            }
                        ],
                        "quote": called,
                    },
                ],
            },
            ensure_ascii=False,
        )

    g.llm.on("ledger", recorder)
    g.play_round()
    rels = g.engine.ledger_call(g.game_id, "query.relations", [a])
    assert isinstance(rels, list) and len(rels) == 2

    # 两人站在一起：裁定的上下文里有他们的关系（连同各自怎么看对方）
    g.engine.admin_patch(
        g.game_id,
        [
            PatchOp(op="replace", path=f"/entities/{a}/pos", value={"x": -50, "y": -60, "z": 0}),
            PatchOp(op="replace", path=f"/entities/{b}/pos", value={"x": -45, "y": -60, "z": 0}),
        ],
    )
    g.play_round()
    judge = g.llm.by_purpose("adjudicate")[-1].prompt
    block = judge.split("## 本轮这些人之间的关系")[1].split("\n## ")[0]
    assert "盟友" in block and "可靠但莽撞" in block

    # 反馈里出场的小偷：只给称呼，不给他心里怎么看、是什么关系
    fb = next(c.prompt for c in reversed(g.llm.by_purpose("feedback")) if names[a] in c.prompt)
    said = fb.split("## 称呼")[1].split("\n## ")[0]
    assert "「小鬼」（通常）" in said
    assert "冤家" not in said
