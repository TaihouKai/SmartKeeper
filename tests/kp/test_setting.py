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


DUEL: dict[str, JsonValue] = {
    "id": "p.duel",
    "kind": "precedent",
    "name": "两个魔术师的决斗",
    "gist": "魔术师之间的决斗，先用尽魔力的一方输。",
    "text": "魔术师之间决斗时，先用尽魔力的一方输。DUEL_MARK",
    "source_refs": [],
}


def test_someone_who_acts_on_another_brings_the_precedents_of_what_they_are() -> None:
    from smartkeeper.contracts import PatchOp

    pack = _pack()
    g0 = pack.setting
    assert g0 is not None
    graph = g0.model_copy(
        update={
            "nodes": (*g0.nodes, DUEL),
            "links": (*g0.links, {"from": "p.duel", "to": "c.magus", "label": "一例"}),
        }
    )
    g = new_game(
        2,
        pack=pack.model_copy(update={"setting": graph}),
        handlers={"annotate_character": _annotate},
    )
    p1, p2 = g.players
    a, b = g.ents(p1)[0], g.ents(p2)[0]
    # 没有人对别人出手：不给
    g.play_round()
    assert "## 这场交手的先例" not in g.llm.by_purpose("adjudicate")[-1].prompt
    # 两个人都是魔术师（标注写的），一个对另一个出手：给“两个魔术师的决斗”这条先例，整条
    g.engine.admin_patch(
        g.game_id,
        [
            PatchOp(op="replace", path=f"/entities/{a}/pos", value={"x": -50, "y": -60, "z": 0}),
            PatchOp(op="replace", path=f"/entities/{b}/pos", value={"x": -45, "y": -60, "z": 0}),
        ],
    )
    g.engine.refresh_handles(g.game_id)
    ref = next(h.ref for h in g.engine.handles(p1) if h.entity_id == b)
    plain = g.llm.handlers["parse_intent"]
    g.llm.on(
        "parse_intent",
        lambda c: json.dumps(
            {
                "items": [
                    {
                        "actor": g.own_ref(p1),
                        "verb": "attack",
                        "targets": [{"ref": ref}],
                        "seconds": 600,
                    }
                ]
            }
        ),
    )
    g.declare(p1, f"我攻击 @[x]({ref})")
    g.llm.on("parse_intent", plain)
    g.declare(p2, "我四处看看。")
    judge = g.llm.by_purpose("adjudicate")[-1].prompt
    block = judge.split("## 这场交手的先例")[1].split("\n## ")[0]
    assert "### 两个魔术师的决斗（是这些的一例：魔术师）" in block and "DUEL_MARK" in block


def _read_text(call: FakeCall) -> str:
    """touch 请求里读的那段文字。"""
    user = str(call.messages[0].get("content"))
    return str(json.loads(user[user.index("{") :])["text"])


def test_what_a_text_means_without_the_name_is_read_once_and_kept() -> None:
    g = _game()
    p = g.players[0]
    said = "大家都叫我魔术师，其实我只会变戏法；我把用过术的地方擦干净，别让人看出来。"

    def touch(c: FakeCall) -> str:
        if _read_text(c) != said:
            return json.dumps({"touched": []})
        return json.dumps(
            {
                "touched": [{"id": "r.trace", "quote": "用过术的地方"}],
                "not_meant": [{"id": "c.magus", "quote": "其实我只会变戏法"}],
            },
            ensure_ascii=False,
        )

    g.llm.on("setting_touch", touch)
    g.play_round({p: said})
    judge = g.llm.by_purpose("adjudicate")[-1].prompt
    block = judge.split("## 这回合在场的设定")[1].split("\n## ")[0]
    # 没写名字：按意思读到的整条给了，说明是哪句话
    assert "### 魔术会留下痕迹（规律；文字说的「用过术的地方」就是这个（没写名字））" in block
    assert "TRACE_MARK" in block
    # 名字在这里是别的意思：单独核对过也这样说，不算提到
    assert "文字提到「魔术师」" not in block
    meant = g.llm.by_purpose("setting_meant")
    assert len(meant) == 1 and "魔术师" in meant[0].prompt and meant[0].quick
    # 对着清单读的请求不让模型先思考
    assert all(c.quick for c in g.llm.by_purpose("setting_touch"))
    # 同一段文字只读一次（裁定前、裁定里、记下给了什么都用同一份），记在 KP 一侧
    reads = [c for c in g.llm.by_purpose("setting_touch") if _read_text(c) == said]
    assert len(reads) == 1
    kept = [x for x in g.engine.view_for(g.game_id, KP) if x.type == "setting_touched"]
    assert any(x.payload["key"] == setting.touch_key(said) for x in kept)
    assert not [x for x in g.engine.view_for(g.game_id, p) if x.type == "setting_touched"]
    # 裁定自己也按意思读过（下一回合读上一回合的裁定时用同一份）
    texts = [_read_text(c) for c in g.llm.by_purpose("setting_touch")]
    assert len(texts) == len(set(texts))
    g.play_round({p: "我四处看看。"})
    assert [_read_text(c) for c in g.llm.by_purpose("setting_touch")].count(said) == 1


def test_a_name_said_not_to_be_meant_counts_when_its_own_check_says_it_is() -> None:
    g = _game()
    p = g.players[0]
    said = "我是魔术师，今晚去河边看看。"

    def touch(c: FakeCall) -> str:
        if _read_text(c) != said:
            return json.dumps({"touched": []})
        return json.dumps(
            {"touched": [], "not_meant": [{"id": "c.magus", "quote": "我是魔术师"}]},
            ensure_ascii=False,
        )

    g.llm.on("setting_touch", touch)
    g.llm.on("setting_meant", lambda c: json.dumps({"meant": True}))
    g.play_round({p: said})
    block = g.llm.by_purpose("adjudicate")[-1].prompt.split("## 这回合在场的设定")[1]
    assert "文字提到「魔术师」" in block  # 单独问时说确实指它：照样算提到
    kept = next(
        x
        for x in g.engine.view_for(g.game_id, KP)
        if x.type == "setting_touched" and x.payload["key"] == setting.touch_key(said)
    )
    assert kept.payload["unmeant"] == []


def test_an_id_made_up_from_a_name_is_asked_about_once() -> None:
    g = _game()
    p = g.players[0]
    said = "我把用过术的地方擦干净。"

    def touch(c: FakeCall) -> str:
        if _read_text(c) != said:
            return json.dumps({"touched": []})
        if len(c.messages) == 1:  # 第一次：照名字编了个 id
            return json.dumps(
                {"touched": [{"id": "magic-trace", "quote": "用过术的地方"}]}, ensure_ascii=False
            )
        assert "magic-trace" in str(c.messages[-1].get("content"))
        return json.dumps(
            {"touched": [{"id": "r.trace", "quote": "用过术的地方"}]}, ensure_ascii=False
        )

    g.llm.on("setting_touch", touch)
    g.play_round({p: said})
    block = g.llm.by_purpose("adjudicate")[-1].prompt.split("## 这回合在场的设定")[1]
    assert "文字说的「用过术的地方」就是这个" in block
    assert len([c for c in g.llm.by_purpose("setting_touch") if _read_text(c) == said]) == 2


def test_a_failed_reading_costs_nothing_but_is_tried_again() -> None:
    g = _game()
    p = g.players[0]
    said = "我运转法力回路，占卜那个包裹的去向"
    g.llm.on("setting_touch", lambda c: "不是 JSON")
    g.play_round({p: said})
    block = g.llm.by_purpose("adjudicate")[-1].prompt.split("## 这回合在场的设定")[1]
    assert "文字提到「法力回路」" in block  # 名字照样认
    kept = {
        str(x.payload["key"])
        for x in g.engine.view_for(g.game_id, KP)
        if x.type == "setting_touched"
    }
    assert setting.touch_key(said) not in kept  # 没记下：下次读到再试
    asked = [c for c in g.llm.by_purpose("setting_touch") if _read_text(c) == said]
    assert len(asked) >= 2


def test_a_name_meant_otherwise_in_one_text_still_counts_where_it_is_meant() -> None:
    reads: list[setting.Touch | None] = [([], ["n"]), None, ([{"node": "m", "words": "w"}], ["k"])]
    # 第一段说 n 是别的意思，第二段写了 n 的名字（没读出来，照名字算）：n 还算提到
    touched, unmeant = setting.merge_touches(reads, lambda: [{"n"}, {"n"}, {"k"}])
    assert unmeant == ["k"] and touched == [{"node": "m", "words": "w"}]
    touched, unmeant = setting.merge_touches(reads, lambda: [{"n"}, set(), {"k"}])
    assert unmeant == ["n", "k"]
    # 一段说是别的意思、另一段按意思牵涉到它：算提到
    both: list[setting.Touch | None] = [([], ["n"]), ([{"node": "n", "words": "x"}], [])]
    assert setting.merge_touches(both, lambda: [{"n"}, set()])[1] == []


def test_a_long_text_is_read_a_passage_at_a_time_each_within_its_limit() -> None:
    g = _game()
    p = g.players[0]
    para = "我沿着河岸一路往下走，留意水面上有没有异样的波纹，也留意岸边的脚印和被折断的芦苇。" * 12
    said = "\n".join([para, para, "最后我把用过术的地方擦干净。", para])
    assert len(said) > 1200

    def touch(c: FakeCall) -> str:
        if "用过术的地方" not in _read_text(c):
            return json.dumps({"touched": []})
        return json.dumps(
            {"touched": [{"id": "r.trace", "quote": "用过术的地方"}]}, ensure_ascii=False
        )

    g.llm.on("setting_touch", touch)
    g.play_round({p: said})
    parts = [c for c in g.llm.by_purpose("setting_touch") if _read_text(c) in said]
    parts = [c for c in parts if _read_text(c) != said]
    assert len(parts) >= 2  # 分段读（短的段落并在一起），没有一次读整段的
    assert all(c.max_tokens and c.max_tokens < 32000 for c in parts)  # 每段守着内核给的上限
    block = g.llm.by_purpose("adjudicate")[-1].prompt.split("## 这回合在场的设定")[1]
    assert "文字说的「用过术的地方」就是这个" in block  # 各段合成一份
    kept = [
        x
        for x in g.engine.view_for(g.game_id, KP)
        if x.type == "setting_touched" and x.payload["key"] == setting.touch_key(said)
    ]
    assert len(kept) == 1


HIDE: dict[str, JsonValue] = {
    "id": "a.hide",
    "kind": "ability",
    "name": "隐身术",
    "gist": "灵体才有的本事：把自己的气息完全藏起来。",
    "text": "灵体才有的本事：把自己的气息完全藏起来。HIDE_MARK",
    "source_refs": [],
}


def test_an_ability_the_doer_does_not_have_is_left_out() -> None:
    pack = _pack()
    g0 = pack.setting
    assert g0 is not None
    graph = g0.model_copy(update={"nodes": (*g0.nodes, HIDE)})
    g = new_game(1, pack=pack.model_copy(update={"setting": graph}))
    p = g.players[0]
    said = "我屏住呼吸，把自己的气息尽量压下去。"

    def touch(c: FakeCall) -> str:
        if _read_text(c) != said:
            return json.dumps({"touched": []})
        return json.dumps(
            {"touched": [{"id": "a.hide", "quote": "把自己的气息尽量压下去"}]}, ensure_ascii=False
        )

    holder = {"who": "我", "is": "人类", "has": "灵体", "ordinary": True, "theirs": False}
    g.llm.on("setting_touch", touch)
    g.llm.on("setting_holder", lambda c: json.dumps(holder, ensure_ascii=False))
    g.play_round({p: said})
    asked = g.llm.by_purpose("setting_holder")
    assert len(asked) == 1 and "隐身术" in asked[0].prompt
    assert asked[0].max_tokens and asked[0].quick  # 核对也守着内核给的上限、不先思考
    judge = g.llm.by_purpose("adjudicate")[-1].prompt
    assert "HIDE_MARK" not in judge  # 不是她的：不算她在用
    kept = next(
        x
        for x in g.engine.view_for(g.game_id, KP)
        if x.type == "setting_touched" and x.payload["key"] == setting.touch_key(said)
    )
    assert kept.payload["touched"] == []


def test_a_request_that_only_thought_within_its_limit_is_asked_again_with_more_room() -> None:
    from smartkeeper.contracts import LLMError

    g = _game()
    p = g.players[0]
    said = "我把用过术的地方擦干净。"
    first: list[int] = []

    def touch(c: FakeCall) -> str:
        if _read_text(c) != said:
            return json.dumps({"touched": []})
        assert c.max_tokens
        if not first:
            first.append(c.max_tokens)
            raise LLMError("llm.output_exhausted", "no content")
        assert c.max_tokens > first[0]
        return json.dumps(
            {"touched": [{"id": "r.trace", "quote": "用过术的地方"}]}, ensure_ascii=False
        )

    g.llm.on("setting_touch", touch)
    g.play_round({p: said})
    block = g.llm.by_purpose("adjudicate")[-1].prompt.split("## 这回合在场的设定")[1]
    assert "文字说的「用过术的地方」就是这个" in block
    assert len([c for c in g.llm.by_purpose("setting_touch") if _read_text(c) == said]) == 2
