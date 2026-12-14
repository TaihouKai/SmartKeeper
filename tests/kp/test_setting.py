"""设定图谱：审卡通过后标注角色卡；裁定按本轮的文字拿到设定、知道哪些是 KP 判断的；提到过的设定延续几回合。"""

from __future__ import annotations

import json

from pydantic import JsonValue

from smartkeeper.contracts import KP, ActionItem, GroupPreset, Intent, RulePack, SettingGraph
from smartkeeper.kp import setting
from smartkeeper.llm import FakeCall
from tests.fixtures import load_pack
from tests.kp.harness import Game, new_game

NODES: tuple[dict[str, JsonValue], ...] = (
    {
        "id": "c.magus",
        "kind": "concept",
        "name": "魔术师",
        "gist": "使用魔术的人。",
        "text": "使用魔术的人，靠法力回路运转魔力。",
        "source_refs": [],
    },
    {
        "id": "c.magic",
        "kind": "concept",
        "name": "魔术",
        "aliases": ["法力回路"],
        "gist": "以魔力改变世界的技术。",
        "text": "以魔力改变世界的技术。施术需要法力回路。",
        "source_refs": [],
    },
    {
        "id": "r.trace",
        "kind": "rule",
        "name": "魔术会留下痕迹",
        "gist": "用过魔术的地方，懂行的人看得出来。",
        "text": "用过魔术的地方会残留魔力，懂行的人看得出来。TRACE_MARK",
        "premise": "那片土地有灵脉。PREMISE_MARK",
        "source_refs": [],
    },
)
LINKS: tuple[dict[str, JsonValue], ...] = (
    {"from": "c.magic", "to": "r.trace", "label": "受制于"},
    {"from": "c.magus", "to": "c.magic", "label": "使用"},
)


def _pack() -> RulePack:
    pack = load_pack("single")
    tpl = pack.templates[0]
    g0 = tpl.groups[0]
    divine = GroupPreset.model_validate(
        {
            "name": "divine",
            "fields": {"level": 1},
            "config": 'target = "none"\ncheck = "spot"',
            "kp_part": "检定成功后得到的情报由 KP 定",
        }
    )
    g0 = g0.model_copy(update={"presets": (*g0.presets, divine)})
    return pack.model_copy(
        update={
            "templates": (
                tpl.model_copy(update={"groups": (g0, *tpl.groups[1:])}),
                *pack.templates[1:],
            ),
            "setting": SettingGraph(basis="这个世界有魔术。BASIS_MARK", nodes=NODES, links=LINKS),
        }
    )


def _annotate(call: FakeCall) -> str:
    assert "魔术师" in call.prompt  # 节点列表给了
    sheet = {
        "index": 0,
        "setting": ["魔术师", "不存在的节点"],
        "entries": [
            {
                "group": "skills",
                "entry": "first aid",
                "kp_part": "止血以外的效果由 KP 定",
                "aliases": ["急救术"],
                "setting": ["魔术"],
            }
        ],
    }
    return json.dumps({"sheets": [sheet]}, ensure_ascii=False)


def _game() -> Game:
    return new_game(1, pack=_pack(), handlers={"annotate_character": _annotate})


def test_an_approved_sheet_is_annotated_and_the_author_sees_it() -> None:
    g = _game()
    p = g.players[0]
    a = g.ents(p)[0]
    sheet = g.engine.world_state(g.game_id)["entities"][a]["sheet"]  # type: ignore[index]
    assert sheet["setting"] == ["魔术师", "不存在的节点"]  # type: ignore[index]
    entry = sheet["groups"]["skills"][0]  # type: ignore[index]
    assert entry["kp_part"] == "止血以外的效果由 KP 定" and entry["aliases"] == ["急救术"]  # type: ignore[index]
    # 作者看到的（建角页面读的）是标注以后的卡
    mine = g.engine.submitted_character(p)[0].sheet
    assert mine.setting == ("魔术师", "不存在的节点")
    assert mine.groups["skills"][0].setting == ("魔术",)
    assert not g.engine.annotation_needed(p)
    # 账本的世界里：他是魔术师，急救术是他的一项能力，属于魔术；找不到的节点名字丢掉
    world, _ = g.engine.ledger(g.game_id)
    me = next(x for x in world["entities"] if isinstance(x, dict) and x["id"] == a)  # type: ignore[union-attr,index]
    aspects = me["aspects"]  # type: ignore[index]
    assert aspects["setting"] == [{"node": "c.magus", "label": "是"}]  # type: ignore[index]
    ability = next(x for x in aspects["abilities"] if x["name"] == "first aid")  # type: ignore[index,union-attr]
    assert ability["aliases"] == ["急救术"] and ability["links"] == [
        {"to": "c.magic", "label": "属于"}
    ]  # type: ignore[index]


def test_the_adjudication_gets_the_setting_its_texts_name_and_it_is_carried() -> None:
    g = _game()
    p = g.players[0]
    a = g.ents(p)[0]
    g.llm.on(
        "plan",
        lambda c: json.dumps(
            {
                "checks": [],
                "uses": [
                    {"source": a, "entry": "divine", "target": None, "params": {}, "reason": "占卜"}
                ],
                "queries": [],
            }
        ),
    )
    g.play_round({p: "我运转法力回路，占卜那个包裹的去向"})
    judge = g.llm.by_purpose("adjudicate")[-1].prompt
    assert "BASIS_MARK" in judge
    # 角色卡上标了魔术师、魔术：这局常用的设定里给了全文，这回合那段只写名字和为什么在场
    game = judge.split("## 这局常用的设定")[1].split("\n## ")[0]
    assert "### 魔术（概念；文字提到「魔术」）" in game
    block = judge.split("## 这回合在场的设定")[1].split("\n## ")[0]
    assert "### 魔术（文字提到「法力回路」；全文见上面）" in block
    assert "魔术会留下痕迹" in block  # 魔术受制于它
    assert "前提：那片土地有灵脉。PREMISE_MARK" in block  # 只在某些条件下成立：条件跟着节点给
    assert "### 魔术师" in block  # 他是魔术师
    # 用了的条目里由 KP 判断的部分：没有脚本，条目上写着由 KP 定的那部分
    judged = judge.split("## 本轮用了的条目里由 KP 判断的部分")[1].split("\n## ")[0]
    assert '"no_script":true' in judged and "检定成功后得到的情报由 KP 定" in judged
    reads = [x for x in g.engine.view_for(g.game_id, KP) if x.type == "setting_read"]
    assert len(reads) == 1
    carried = {str(c["node"]) for c in reads[0].payload["carried"]}  # type: ignore[index,union-attr]
    assert "c.magic" in carried

    # 下一回合文字不再提：提到过的照样在场
    g.play_round({p: "我四处看看。"})
    block = g.llm.by_purpose("adjudicate")[-1].prompt.split("## 这回合在场的设定")[1]
    assert "### 魔术（前几回合提到过，还在场；全文见上面）" in block


def test_chat_and_instant_actions_get_the_setting_their_texts_name() -> None:
    g = _game()
    p = g.players[0]
    g.play_round()
    g.engine.post_kp_chat(p, "法力回路是什么？")
    g.kp.answer_chat(p)
    chat = g.llm.by_purpose("chat")[-1].prompt
    block = chat.split("## 这次提到的设定")[1].split("\n## ")[0]
    assert "### 魔术（概念；文字提到「法力回路」）" in block and "PREMISE_MARK" in block

    me = g.ents(p)[0]
    g.llm.on("instant", lambda c: json.dumps({"result": "好了。", "state_patch": []}))
    quick = Intent(items=(ActionItem(actor=me, verb="运转", act_seconds=2),), instant=True)
    g.kp.instant_action(p, "我运转法力回路", quick)
    assert "### 魔术（文字提到「法力回路」；全文见上面）" in g.llm.by_purpose("instant")[-1].prompt


def test_a_node_given_above_is_only_named() -> None:
    reading: dict[str, JsonValue] = {
        "nodes": [
            {
                "id": "a",
                "kind": "concept",
                "name": "甲",
                "full": True,
                "text": "TEXT_A",
                "gist": "g",
            },
            {"id": "b", "kind": "rule", "name": "乙", "full": True, "text": "TEXT_B", "gist": "g"},
        ]
    }
    out = setting.reading_text(reading, lambda x: x, given=["a"])
    assert "TEXT_A" not in out and "### 甲（；全文见上面）" in out and "TEXT_B" in out


def test_without_a_setting_graph_nothing_changes() -> None:
    g = new_game(1)
    g.play_round({g.players[0]: "我运转法力回路"})
    judge = g.llm.by_purpose("adjudicate")[-1].prompt
    assert "## 这回合在场的设定" not in judge
    assert not [x for x in g.engine.view_for(g.game_id, KP) if x.type == "setting_read"]
