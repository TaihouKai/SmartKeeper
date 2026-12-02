"""解析行动时，KP 写的气息编号（在场列表里只感到气息的人）也认得出是谁：玩家能说“对那股气息施法”。"""

from __future__ import annotations

import json

from tests.engine.test_presence_only import blind_pack
from tests.kp.harness import new_game


def test_parse_can_target_someone_you_only_sense() -> None:
    g = new_game(2, pack=blind_pack())
    p0 = g.players[0]
    book = g.engine.names(g.game_id, p0)
    prompt, refs = g.kp.ctx.intent(p0, "对那股气息施法")
    own = prompt.user.split("## 可指代的对象：玩家自己控制的实体（及各自的在场列表）", 1)[1]
    data = json.loads(own.split("\n## ", 1)[0].strip())
    sensed = [x for ent in data for x in ent["present"] if x["label"].startswith("气息")]
    assert sensed
    for x in sensed:
        who = book.now(refs[x["ref"]])  # 以前：气息编号不在对照表里，KP 写了也认不出
        assert who is not None and who.kind == "sensed" and who.ref == x["ref"]
