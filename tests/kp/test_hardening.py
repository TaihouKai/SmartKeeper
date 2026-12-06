from __future__ import annotations

import json

import sqlalchemy as sa

from smartkeeper.contracts import KP, LLMResult, SearchRecord
from smartkeeper.kp import KPConfig
from smartkeeper.llm import FakeCall, FakeLLM, RecordingLLM, SqlLLMCallLog
from tests.kp.harness import new_game


def feedback_count(g, pid: str) -> int:  # type: ignore[no-untyped-def]
    return len([x for x in g.engine.view_for(g.game_id, pid) if x.type == "feedback"])


def test_raw_entity_id_in_feedback_is_rewritten() -> None:
    g = new_game(2)
    replies = iter(["你看见了 npc_thief。", "你看见了一个人。", "你看见了一个人。"])
    g.llm.on("feedback", lambda c: next(replies))
    g.play_round()
    assert g.engine.round(g.game_id, 1).status == "published"
    for p in g.players:
        texts = [x.payload["text"] for x in g.engine.view_for(g.game_id, p) if x.type == "feedback"]
        assert all("npc_" not in str(t) for t in texts)


def test_persistent_leak_is_rewritten_then_published_with_sentences_recorded() -> None:
    """泄密检查一直命中：重写到第三次，照样发出（不停下来等人），命中的句子记在回合草稿里。"""
    g = new_game(2)
    target = g.players[0]

    def leak(call: FakeCall) -> str:
        # 只把第一个玩家的反馈判为泄密
        own = "你的开场信息 " + target
        if own in call.prompt:
            return json.dumps(
                {"leaks": [{"sentence": "你的反馈。", "reason": "说出了真相"}]}, ensure_ascii=False
            )
        return '{"leaks": []}'

    hooks: list[tuple[str, int]] = []
    g.kp._on_review = lambda gid, n: hooks.append((gid, n))  # type: ignore[attr-defined]
    g.llm.on("leak_check", leak)
    g.play_round()
    r = g.engine.round(g.game_id, 1)
    assert r.status == "published"
    assert r.draft is not None
    leaks = r.draft["leaks"]
    assert isinstance(leaks, dict) and list(leaks) == [target]
    assert len([c for c in g.llm.by_purpose("feedback") if target in c.prompt]) == 3
    assert hooks == []
    assert feedback_count(g, target) == 1  # 照样发出去了


def test_rolling_summary_recorded_and_used_as_atmosphere_only() -> None:
    g = new_game(2)
    g.llm.on("summary", lambda c: "SUMMARY_MARK 局势紧张")
    published: list[int] = []
    g.kp._on_published = lambda gid, n: published.append(n)  # type: ignore[attr-defined]
    g.play_round()
    g.play_round()
    summaries = [x for x in g.engine.view_for(g.game_id, KP) if x.type == "summary"]
    assert len(summaries) == 2 and all(x.visibility.kind == "kp_only" for x in summaries)
    prompt = g.llm.by_purpose("adjudicate")[-1].prompt
    assert "## 滚动摘要（只提供氛围，不能作为事实依据）\n\nSUMMARY_MARK" in prompt
    # 摘要不会出现在玩家的视图里
    for p in g.players:
        assert all(x.type != "summary" for x in g.engine.view_for(g.game_id, p))
    assert published == [1, 2]


# ---------------- 世界观设定查询 ----------------


def searchable_llm() -> FakeLLM:
    llm = FakeLLM()
    llm.supports_search = True
    return llm


def test_web_search_off_means_no_search_tool() -> None:
    g = new_game(2, llm=searchable_llm())
    g.engine.update_settings(
        g.game_id, g.engine.game(g.game_id).settings.model_copy(update={"web_search": False})
    )
    g.play_round()
    assert not any(c.allow_search for c in g.llm.calls if c.purpose in ("plan", "adjudicate"))


def test_web_search_on_for_the_listed_calls_only() -> None:
    g = new_game(2, llm=searchable_llm())
    g.play_round()
    by = {c.purpose: c.allow_search for c in g.llm.calls}
    assert by["opening"] and by["plan"] and by["adjudicate"] and by["review_character"]
    assert not by["feedback"] and not by["parse_intent"] and not by["name_handle"]


def test_reference_sites_in_prompt_only_when_present() -> None:
    from smartkeeper.contracts import GameConfig
    from tests.engine.harness import SCENARIO_PUBLIC, make_engine
    from tests.fixtures import load_pack

    for pack_name, expect in (("multi", True), ("single", False)):
        engine, packs = make_engine()
        pack = load_pack(pack_name)
        pid = packs.create_pack("x")
        packs.save_version(pid, pack)
        g = engine.create_game(
            GameConfig(
                name="t", rulepack_id=pid, rulepack_version=1, scenario_public=SCENARIO_PUBLIC
            )
        )
        from smartkeeper.kp import Contexts

        ctx = Contexts(engine, KPConfig())
        system = ctx._system(g.id, "adjudicate")  # type: ignore[attr-defined]
        assert ("https://example.org/fixture-wiki" in system) == expect
        assert ("优先查下面这些参考网站" in system) == expect


def test_searches_are_recorded_in_llm_call() -> None:
    class Searching:
        supports_search = True
        provider = "stub"

        def complete(self, **kw: object) -> LLMResult:
            assert kw["allow_search"] is True
            return LLMResult(
                text="ok", model="m", searches=(SearchRecord(query="q", urls=("https://a",)),)
            )

    log = SqlLLMCallLog(sa.create_engine("sqlite://"))
    rec = RecordingLLM(Searching(), log)  # type: ignore[arg-type]
    rec.complete(
        purpose="adjudicate", model="m", system="s", messages=[], allow_search=True, game_id="g"
    )
    (row,) = log.list("g")
    assert row.searches[0].query == "q" and row.searches[0].urls == ("https://a",)


def test_repair_known_aliases_only() -> None:
    from smartkeeper.kp.schemas import repair_adjudication

    raw = {
        "movements": [{"entity": "ent_1", "pos": {"x": 1, "y": 2, "z": 0}, "because": "a"}],
        "encounters": [{"entities": ["ent_1", "ent_2"], "observed_by": {"ent_1": "x", "p2": "y"}}],
        "outcomes": [],
    }
    out = repair_adjudication(raw, {"ent_1": "p1", "ent_2": "p2"})
    assert out["movements"][0]["to"] == {"x": 1, "y": 2, "z": 0}  # type: ignore[index]
    assert out["encounters"][0]["players"] == ["p1", "p2"]  # type: ignore[index]
    assert out["encounters"][0]["observed_by"] == {"p1": "x", "p2": "y"}  # type: ignore[index]


def test_plan_ignores_extra_query_keys() -> None:
    from smartkeeper.kp.schemas import PlanOut, parse

    plan = parse(
        PlanOut,
        '{"checks": [], "queries": [{"query_id": "q1", "kind": "distance", "reason": "why"}]}',
    )
    assert plan.queries[0].query_id == "q1"


def test_double_escaped_newlines_in_text_become_newlines() -> None:
    from smartkeeper.kp.schemas import OpeningOut, parse

    reply = json.dumps(
        {
            "broadcast": "第一段\n\n第二段\\n不动",  # 已经有真换行的不改
            "messages": {"p1": "【甲】你好。\\n\\n【乙】再见。"},
            "public_intel": [{"about": "npc_1", "text": "一\\n二"}],
        },
        ensure_ascii=False,
    )
    out = parse(OpeningOut, reply)
    assert out.messages["p1"] == "【甲】你好。\n\n【乙】再见。"
    assert out.public_intel[0].text == "一\n二"
    assert out.broadcast == "第一段\n\n第二段\\n不动"


def test_state_patch_values_are_left_as_written() -> None:
    from smartkeeper.kp.schemas import InstantOut, parse

    reply = json.dumps(
        {
            "result": "好了\\n完成",
            "state_patch": [{"op": "replace", "path": "/entities/e1/note", "value": "a\\nb"}],
        }
    )
    out = parse(InstantOut, reply)
    assert out.result == "好了\n完成"
    assert out.state_patch[0].value == "a\\nb"


def test_feedback_prose_never_reaches_the_kp() -> None:
    """反馈里的氛围修饰只给玩家看：之后的 KP 调用（裁定、规划、写反馈、聊天……）只看反馈依据的事实。"""
    g = new_game(2)
    g.llm.on("feedback", lambda c: "PROSE_MARK 霓虹映在湿漉漉的路面上。")
    g.play_round()
    pid = g.players[0]
    fb = [x for x in g.engine.view_for(g.game_id, pid) if x.type == "feedback"][-1]
    assert "PROSE_MARK" in str(fb.payload["text"])  # 玩家看到的是带修饰的
    assert "匆匆走过" in str(fb.payload["facts"])
    seen = len(g.llm.calls)
    g.engine.post_kp_chat(pid, "刚才那个人往哪走了？")
    g.kp.answer_chat(pid)
    g.play_round()
    later = [c for c in g.llm.calls[seen:] if c.purpose != "leak_check"]
    assert {c.purpose for c in later} >= {"adjudicate", "feedback", "chat"}
    assert all("PROSE_MARK" not in c.prompt for c in later)
    adjudicate = g.llm.by_purpose("adjudicate")[-1].prompt
    assert "KP 反馈（事实）" in adjudicate and "匆匆走过" in adjudicate


def test_feedback_writer_gets_scenery_own_sheet_texts_and_the_length_setting() -> None:
    g = new_game(2)
    g.play_round()
    call = g.llm.by_purpose("feedback")[-1]
    assert "景物素材" in call.prompt and "本轮结束时：第 1 天" in call.prompt
    assert "该玩家自己角色的角色卡文字" in call.prompt
    assert "全文合计最多大约 200 字" in call.system
    s = g.engine.game(g.game_id).settings
    g.engine.update_settings(g.game_id, s.model_copy(update={"narration_chars": 0}))
    g.play_round()
    assert "不写氛围描写" in g.llm.by_purpose("feedback")[-1].system


def test_feedback_writer_knows_the_names_on_the_players_own_cards() -> None:
    """自己的角色彼此没有秘密：写反馈的模型拿到他自己每张卡上的名字（哪怕对别人保密、只显示代号），
    互相介绍时才写得出名字，不会写成“没有透露名字”。"""
    g = new_game(2)
    g.play_round()
    calls = g.llm.by_purpose("feedback")
    owns = [c.prompt.split("## 该玩家自己角色的角色卡文字")[1].split("## ")[0] for c in calls]
    for pid in g.players:
        names = [v.sheet.get("name") for v in g.engine.sheets(g.game_id, pid)]
        assert names and all(isinstance(n, str) for n in names)
        assert any(all(f'"name":"{n}"' in own for n in names) for own in owns)
    assert all("包括对别人保密的名字" in c.system for c in calls)


def test_feedback_writer_sees_the_looks_of_who_it_writes_about() -> None:
    """写反馈的模型拿到本轮提到的人和玩家自己角色的外观，人称、相貌按外观写，不按名字猜。"""
    g = new_game(2)
    seen: list[str] = []

    def write(c: FakeCall) -> str:
        seen.append(c.prompt)
        return "你四处看了看。"

    g.llm.on("feedback", write)
    g.play_round()
    assert seen
    for prompt in seen:
        assert "出场人物的外观" in prompt
        assert "性别" in prompt  # 写作要求里有按外观写人称
    own = [g.engine.appearance_of(g.game_id, e) for p in g.players for e in g.ents(p)]
    assert any(a and any(a in p for p in seen) for a in own)


def test_people_in_kp_text_link_to_the_players_handles_and_the_kp_sees_plain_labels() -> None:
    """反馈里写的 @代号 发给玩家时变成指向他代号的链接（界面上能点、改名跟着变）；KP 那边看到的还是 @代号。"""
    g = new_game(2)
    pid = g.players[0]
    h = g.engine.handles(pid)[0]
    label, ref = h.label, h.ref
    g.llm.on("feedback", lambda c: f"你看见@{label}站在路口。")
    g.play_round()
    fb = [x for x in g.engine.view_for(g.game_id, pid) if x.type == "feedback"][-1]
    assert f"@[{label}]({ref})" in str(fb.payload["text"])
    g.llm.on("chat", lambda c: f"那是@{label}。")
    g.engine.post_kp_chat(pid, "刚才那是谁？")
    g.kp.answer_chat(pid)
    reply = [x for x in g.engine.view_for(g.game_id, pid) if x.type == "pm_kp"][-1]
    assert reply.actor == KP and f"@[{label}]({ref})" in str(reply.payload["text"])
    g.play_round()
    assert f"那是@{label}。" in g.llm.by_purpose("adjudicate")[-1].prompt
    for c in g.llm.calls:
        assert f"]({ref})" not in c.prompt


def test_a_json_object_that_closes_early_is_an_output_error() -> None:
    """多写了一个 }：对象在 messages 后面就结束了，positions 成了尾巴。不能只取前半截（会悄悄丢掉位置），要让模型重写。"""
    import pytest

    from smartkeeper.kp import OutputError
    from smartkeeper.kp.schemas import extract_json

    broken = '{"broadcast":"b","messages":{"p1":"m"}},"places":[],"positions":{"e1":{"place":"x"}}}'
    with pytest.raises(OutputError):
        extract_json(broken)
    # 代码块的结尾、后面跟几句说明照常
    assert extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json('{"a": 1}\n以上是输出。') == {"a": 1}


def test_feedback_writer_gets_the_description_of_what_the_player_used() -> None:
    """玩家的角色本轮用了技能：写反馈的模型拿到它的说明，照它描写样子；文风要求不写术语和数字。"""
    from smartkeeper.contracts import GroupPreset
    from tests.fixtures import load_pack

    pack = load_pack("single")
    tpl = pack.templates[0]
    divine = GroupPreset.model_validate(
        {
            "name": "divine",
            "description": "SKILL_LOOK 掌心燃起一簇青白的火",
            "fields": {"level": 1},
            "config": 'target = "none"',
        }
    )
    g0 = tpl.groups[0].model_copy(update={"presets": (*tpl.groups[0].presets, divine)})
    tpl = tpl.model_copy(update={"groups": (g0, *tpl.groups[1:])})
    pack = pack.model_copy(update={"templates": (tpl, *pack.templates[1:])})
    g = new_game(2, pack=pack)
    a = g.ents(g.players[0])[0]
    use = {"source": a, "entry": "divine", "target": None, "params": {}, "reason": "x"}
    g.llm.on("plan", lambda c: json.dumps({"checks": [], "uses": [use], "queries": []}))
    g.play_round()
    calls = g.llm.by_purpose("feedback")
    mine = [c for c in calls if "SKILL_LOOK" in c.prompt]
    assert len(mine) == 1  # 只给用了它的那名玩家
    assert "本轮用到的技能和物品的说明" in mine[0].prompt
    assert all("不写游戏术语和数字" in c.system for c in calls)
