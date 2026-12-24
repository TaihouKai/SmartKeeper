"""NPC 先想再动：察觉得到玩家角色的 NPC 在裁定前先想好盘算，裁定照着演。"""

from __future__ import annotations

import json

from smartkeeper.contracts import KP, PatchOp
from smartkeeper.kp import KPConfig
from smartkeeper.kp.minds import npc_groups
from smartkeeper.llm import FakeCall
from tests.kp.harness import new_game


def test_npc_groups_by_scene() -> None:
    seen = {
        "n1": ["p1"],  # 看得到玩家角色
        "n2": ["n1"],  # 看得到 n1，但看不到玩家：不用想，除非另有理由
        "n3": ["p1"],  # 和 n1 看到同一个玩家角色：一组
        "n4": ["p2"],  # 另一处
        "n5": [],  # 玩家行动指向他
    }
    assert npc_groups(seen, {"p1", "p2"}, ["n5", "ghost"]) == [["n1", "n3"], ["n4"], ["n5"]]
    # n2 被拉进来时和 n1 一组
    assert npc_groups(seen, {"p1", "p2"}, ["n2"])[0] == ["n1", "n2", "n3"]


def _near(g, a: str, b: str) -> None:  # type: ignore[no-untyped-def]
    g.engine.admin_patch(
        g.game_id,
        [
            PatchOp(op="replace", path=f"/entities/{a}/pos", value={"x": -50, "y": -60, "z": 0}),
            PatchOp(op="replace", path=f"/entities/{b}/pos", value={"x": -46, "y": -60, "z": 0}),
        ],
    )


def test_an_npc_who_sees_a_player_thinks_before_the_adjudication() -> None:
    g = new_game(1)
    a = g.ents(g.players[0])[0]
    _near(g, a, "npc_thief")
    asked: list[str] = []

    def think(call: FakeCall) -> str:
        asked.append(call.prompt)
        mind = {
            "id": "npc_thief",
            "reads": [{"what": "这人盯上我了", "surface": "keep", "sure": "mid"}],
            "wants": "把包裹送到停车场",
            "move": "装作看手机，慢慢往西走 MIND_MARK",
            "next": "被叫住就装傻，被抓住就跑",
        }
        return json.dumps({"minds": [mind]}, ensure_ascii=False)

    g.llm.on("deliberate", think)
    g.play_round({g.players[0]: "我悄悄跟上那个穿连帽衫的人 SECRET_PLAN"})
    assert len(asked) == 1
    # 他此刻面对的：引擎算的他察觉到的人；玩家这回合要做什么，他不知道
    assert "此刻察觉到的人" in asked[0]
    assert "这是接下来这一回合" in asked[0]  # 我们加的那条规则真的到了模型面前
    assert "SECRET_PLAN" not in asked[0]
    judge = g.llm.by_purpose("adjudicate")[-1].prompt
    block = judge.split("## NPC 此刻的盘算")[1].split("\n## ")[0]
    assert "MIND_MARK" in block and "藏在心里" in block and "被叫住就装傻" in block
    minds = [x for x in g.engine.view_for(g.game_id, KP) if x.type == "npc_minds"]
    assert len(minds) == 1


def test_no_thinking_when_switched_off_or_when_it_fails() -> None:
    g = new_game(1, config=KPConfig(deliberate=False))
    _near(g, g.ents(g.players[0])[0], "npc_thief")
    g.play_round()
    assert not g.llm.by_purpose("deliberate")
    assert "NPC 此刻的盘算" not in g.llm.by_purpose("adjudicate")[-1].prompt

    g = new_game(1)
    _near(g, g.ents(g.players[0])[0], "npc_thief")
    g.llm.on("deliberate", lambda c: "不是 JSON")
    g.play_round()
    assert g.llm.by_purpose("deliberate")  # 想过（连重发），想不出来也照常裁定、发布
    assert g.engine.round(g.game_id).no == 2
