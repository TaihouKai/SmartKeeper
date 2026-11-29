"""解析行动时的先后：界面上点好的行动编号 F1…，文字补充的 1…；sequence 写 [先做的, 后做的]。"""

from __future__ import annotations

import json
import re

from smartkeeper.contracts import ActionItem, Intent
from tests.kp.harness import new_game


def test_a_clicked_attack_waits_for_the_spoken_order() -> None:
    g = new_game(1, start=True)
    pid = g.players[0]
    me = g.ents(pid)[0]
    fixed = Intent(items=(ActionItem(actor=me, verb="strike", act_seconds=0),))

    def parse(call):  # type: ignore[no-untyped-def]
        assert '"id":"F1"' in call.prompt.replace(" ", "")  # 界面上点好的行动带编号
        ref = re.search(r'"ref":\s*"(h[0-9a-f]+)",\s*"name"', call.prompt)
        assert ref
        return json.dumps(
            {
                "items": [{"actor": ref.group(1), "verb": "tell", "seconds": 5}],
                # 先说话（1），再出手（F1）；编号对不上的、自己等自己的不算
                "sequence": [["1", "F1"], ["9", "F1"], ["1", "1"]],
            }
        )

    g.llm.on("parse_intent", parse)
    intent = g.kp.parse_intent(pid, "I tell them first, then strike.", fixed)
    assert [it.verb for it in intent.items] == ["strike", "tell"]
    assert intent.items[0].after == (1,) and intent.items[1].after == ()
