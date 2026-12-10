"""后果：记账之后推演出后果，到时候交给裁定，审查看它有没有着落。"""

from __future__ import annotations

import json

from smartkeeper.llm import FakeCall
from tests.kp.harness import Game, new_game


def _event_id(g: Game, title: str) -> str:
    return next(str(x["id"]) for x in g.engine.ledger(g.game_id)[1] if x.get("title") == title)


def _poison(g: Game, a: str, where: str) -> None:
    """第 1 回合：a 往井里投毒，写在 where（public_events 或 kp_notes）里；记账员读出这件事。"""
    names = g.engine.ledger_names(g.game_id)
    text = f"{names[a]} 往井里投了毒 POISON_MARK"
    hook = "{{" + a + "}} 往井里投了毒 POISON_MARK"
    g.round_hooks[1] = {where: [hook] if where == "public_events" else hook}

    def read(call: FakeCall) -> str:
        if "POISON_MARK" not in json.dumps(call.messages, ensure_ascii=False):
            return json.dumps({"events": []})
        event = {"title": "投毒", "quote": text, "actors": [a]}
        return json.dumps({"events": [event]}, ensure_ascii=False)

    g.llm.on("ledger", read)


def test_a_consequence_comes_due_and_the_review_sends_back_a_missed_one() -> None:
    g = new_game(2)
    p1, p2 = g.players
    a, b = g.ents(p1)[0], g.ents(p2)[0]
    _poison(g, a, "public_events")

    def foresee(call: FakeCall) -> str:
        if "投毒" not in call.prompt:
            return json.dumps({"consequences": []})
        c = {
            "what": "喝过井水的人毒发 DUE_MARK",
            "because": [_event_id(g, "投毒")],
            "by": [],
            "to": [b],
            "informs": [b],
            "comes_in": 0,
        }
        return json.dumps({"consequences": [c]}, ensure_ascii=False)

    g.llm.on("foresee", foresee)
    verdicts = iter(["missed", "done"])
    g.llm.on(
        "review_consequences",
        lambda c: json.dumps(
            {
                "verdicts": [
                    {
                        "id": c.prompt.split("- [")[1].split("]")[0],
                        "verdict": next(verdicts),
                        "reason": "没写毒发",
                    }
                ]
            }
        ),
    )
    g.play_round()
    pending = g.engine.ledger_call(g.game_id, "query.consequences", [{}])
    assert isinstance(pending, list) and len(pending) == 1
    assert g.engine.ledger_rounds(g.game_id, "foresee") == {1}

    g.play_round()
    prompt = g.llm.by_purpose("adjudicate")[-1].prompt
    due = prompt.split("## 到时候了的后果")[1].split("\n## ")[0]
    assert "DUE_MARK" in due and "没有人，会自己发生" in due and "[" in due
    assert "发生时会得知起因的" in due
    # 审查判了 missed：裁定被提醒一次（同一次调用的后续消息里带着提醒），第二次判 done 就收下
    assert "consequence.missed" in prompt and "没写毒发" in prompt
    assert len(g.llm.by_purpose("review_consequences")) == 2


def test_a_player_character_is_never_set_to_do_something() -> None:
    g = new_game(2)
    p1, p2 = g.players
    a, b = g.ents(p1)[0], g.ents(p2)[0]
    _poison(g, a, "public_events")

    def foresee(call: FakeCall) -> str:
        if "投毒" not in call.prompt:
            return json.dumps({"consequences": []})
        cause = [_event_id(g, "投毒")]
        mine = {"what": "B 去报复 A", "because": cause, "by": [b], "to": [a], "comes_in": 60}
        nobody = {"what": "井水变黑", "because": cause, "by": [], "comes_in": 60}
        return json.dumps({"consequences": [mine, nobody]}, ensure_ascii=False)

    g.llm.on("foresee", foresee)
    g.play_round()
    pending = g.engine.ledger_call(g.game_id, "query.consequences", [{}])
    assert isinstance(pending, list)
    assert [c["what"] for c in pending if isinstance(c, dict)] == ["井水变黑"]


def test_someone_who_does_not_know_the_cause_does_not_act_on_it() -> None:
    g = new_game(2)
    p1 = g.players[0]
    a = g.ents(p1)[0]
    npc = next(i for i in g.engine.ledger_names(g.game_id) if i.startswith("npc_"))
    _poison(g, a, "kp_notes")  # 只有主持人知道：只有投毒的人自己知道

    def foresee(call: FakeCall) -> str:
        if "投毒" not in call.prompt:
            return json.dumps({"consequences": []})
        c = {
            "what": "NPC 去抓投毒的人",
            "because": [_event_id(g, "投毒")],
            "by": [npc],
            "to": [a],
            "comes_in": 60,
        }
        return json.dumps({"consequences": [c]}, ensure_ascii=False)

    g.llm.on("foresee", foresee)
    g.play_round()
    ev = next(x for x in g.engine.ledger(g.game_id)[1] if x.get("title") == "投毒")
    assert ev["knownTo"] == [a]
    assert g.engine.ledger_call(g.game_id, "query.consequences", [{}]) == []
    assert g.engine.ledger_rounds(g.game_id, "foresee") == {1}


def test_no_review_when_nothing_is_due() -> None:
    g = new_game(2)
    g.play_round()
    g.play_round()
    assert g.llm.by_purpose("review_consequences") == []
    assert "## 到时候了的后果" in g.llm.by_purpose("adjudicate")[-1].prompt


def test_a_round_that_cannot_be_read_twice_is_skipped_and_does_not_block_the_next() -> None:
    g = new_game(2)
    seen = [0]

    def ledger(call: FakeCall) -> str:
        # 第 1 回合的两次机会（各一次重发）都读不出来：前 4 次调用
        seen[0] += 1
        return "not json" if seen[0] <= 4 else json.dumps({"events": []})

    g.llm.on("ledger", ledger)
    g.play_round()
    assert g.engine.ledger_rounds(g.game_id) == set()  # 第一次没记上：等下一回合补
    g.play_round()
    reads = [(no, x) for no, st, x in g.engine.ledger_records(g.game_id) if st == "read"]
    assert reads[0] == (1, [])  # 补也失败：记成空的跳过
    assert g.engine.ledger_rounds(g.game_id) == {1, 2}


def test_a_consequence_the_adjudication_keeps_leaving_out_is_closed() -> None:
    g = new_game(2)
    p1, p2 = g.players
    a, b = g.ents(p1)[0], g.ents(p2)[0]
    _poison(g, a, "public_events")

    def foresee(call: FakeCall) -> str:
        if "投毒" not in call.prompt:
            return json.dumps({"consequences": []})
        c = {"what": "毒发", "because": [_event_id(g, "投毒")], "to": [b], "comes_in": 0}
        return json.dumps({"consequences": [c]}, ensure_ascii=False)

    def review(call: FakeCall) -> str:
        cid = call.prompt.split("- [")[1].split("]")[0]
        return json.dumps({"verdicts": [{"id": cid, "verdict": "missed", "reason": "没写"}]})

    g.llm.on("foresee", foresee)
    g.llm.on("review_consequences", review)
    g.play_round()
    g.play_round()
    assert len(g.llm.by_purpose("review_consequences")) == 2
    assert g.engine.ledger_call(g.game_id, "query.consequences", [{}]) == []
    assert [st for _, st, _ in g.engine.ledger_records(g.game_id)].count("review") == 1
    g.play_round()
    assert len(g.llm.by_purpose("review_consequences")) == 2  # 了结了，不再审
