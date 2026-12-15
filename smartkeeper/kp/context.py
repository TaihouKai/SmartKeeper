"""各种调用的上下文构造。只经由 engine 的读取接口取得对局内容，没有绕过它直接查库的路径。

信息隔离靠“不把不该说的内容放进 prompt”来保证：每个构造函数只取这种调用需要的最小上下文。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import cast

from pydantic import JsonValue

from smartkeeper.contracts import (
    KP,
    USE_SEP,
    Adjudication,
    ChronicleError,
    Intent,
    Point,
    SmartKeeperError,
)
from smartkeeper.engine import Engine, kp_meta, place_names_in, split_front_matter
from smartkeeper.kp import minds, recorder, setting, templates
from smartkeeper.kp.config import KPConfig
from smartkeeper.kp.render import (
    dumps,
    entity_tokens,
    kp_presets,
    kp_sheets,
    kp_world_state,
    player_text,
    render_events,
    replace_entity_tokens,
    section,
    texts_of,
)

UNKNOWN = {"zh": "某人", "en": "someone"}
SETTING_GAME = (
    "这局常用的设定（规则包的设定图谱里剧本和角色卡提到的部分：提到的节点全文，连着的只有要点。"
    "写了前提的节点只在前提成立时适用；和规则书、剧本、角色卡冲突时以它们为准）"
)
SETTING_SAID = (
    "这次提到的设定（设定图谱里和这次的文字有关的部分；写了前提的节点只在前提成立时适用）"
)
STYLE = {
    "zh": """文风：第二人称的小说片段，像小说里的一个场景，不是战报或日志。
- 写画面和动作：用具体的动词和感官细节（光、声音、震动、风、气味），句子有长有短，有节奏。
- 把规则结果翻译成故事里看得见的样子，不写游戏术语和数字：
  - 不写“检定”“成功/失败”“闪避成功”“造成 N 点伤害”“本轮”“回合”“移动还在进行中”这类词；
  - 伤害写成伤势看上去多重（擦伤、踉跄、重创、倒下），骰子和数值玩家另外看得到；
  - 距离和时间用人的感觉说（“还有两三百米”“转眼间”“几秒后”），不写小数，不精确到个位；
  - 还没做完的行动写成正在做的样子（“天马仍在夜空里向西掠去”）。
- 角色用技能、物品时，照“本轮用到的技能和物品的说明”写出它的样子（光芒、声势、形态）；结果里说喊出了名字的，可以写出喊出的名字。这只是描写它本身，不添加说明和结果里没有的效果、伤势和后果。
- “结果”“察觉”里的句子是给你的事实摘要，不是范文：不要照抄它的措辞和语序（“指定方向”“路线一侧”“本轮结束时”“仍在途中”），用小说的语言重新讲；可以从最有冲击力的那一刻写起。
- 外貌、衣着、武器、法术的细节只取自外观、角色卡文字和技能说明，没写的不要补（不凭空加披风、伤口位置、表情）。
- 叙述的事件、结果和人一个不能多、一个不能少，只是写法变成小说。""",
    "en": """Style: a second-person scene from a novel, not a battle report or a log.
- Show images and action: concrete verbs and sensory detail (light, sound, tremor, wind, smell); vary sentence length.
- Turn rule outcomes into what can be seen in the story; no game terms or numbers:
  - no "check", "success/failure", "dodged successfully", "dealt N damage", "this round", "turn", "movement still in progress";
  - damage as how bad the wound looks (graze, stagger, grievous, falls); the player sees dice and numbers separately;
  - distances and times as a person feels them ("two or three hundred metres off", "in a heartbeat", "seconds later"), no decimals;
  - unfinished actions as things under way ("the winged horse still sweeps west across the night").
- When a character uses a skill or item, draw its look (light, sound, shape) from "descriptions of skills used this round"; if the results say a name was called out, it may be written. This describes the thing itself only: add no effects, wounds or consequences beyond the description and the results.
- The "result" and "observations" sentences are a factual summary for you, not a model text: don't copy their wording or order ("the chosen direction", "one side of the route", "at the end of the round", "still on the way"); retell them as fiction, and feel free to open on the most striking moment.
- Take details of looks, clothing, weapons and powers only from appearances, sheet texts and skill descriptions; don't add what isn't written (no invented cloaks, wound locations, expressions).
- Narrate exactly the given events, outcomes and people, no more and no fewer; only the telling changes.""",
}
NARRATION = {
    "zh": "景物和环境的氛围描写（不是事件本身）全文合计最多大约 {n} 字，点到为止。",
    "en": "Keep scenery and atmosphere (not the events themselves) together to about {n} characters at most.",
}
NO_NARRATION = {
    "zh": "不写氛围描写，只写发生的事。",
    "en": "No atmosphere; write only what happened.",
}
HISTORY_TYPES = (
    "broadcast",
    "pm_kp",
    "action_declared",
    "feedback",
    "round_opened",
    "round_closed",
)


@dataclass(frozen=True)
class _Told:
    """一份反馈依据的事实，按读者的叫法写好；labels 是用到的叫法（实体 id -> 称呼）。"""

    result: str
    observations: list[str]
    seen: list[str]
    learned: list[tuple[str, str, list[str]]]  # (关于谁, 线索, 另行告诉他的字段)
    public: list[str]
    labels: dict[str, str]


@dataclass(frozen=True)
class Prompt:
    system: str
    user: str


# 写反馈时只感到气息（没看见）的人：不给外观，反馈里只能写“感到一股气息”
SENSED_ONLY = (
    "（只感到这个人的气息，看不到样子：只能写感到气息、大概在哪个方向多远，不能写外观、性别和动作）"
)


class Contexts:
    def __init__(
        self,
        engine: Engine,
        config: KPConfig,
        syntax_reference: Callable[[str], str] | None = None,
        touch: Callable[[str, Sequence[setting.Said]], list[setting.Touch | None]] | None = None,
    ) -> None:
        """touch：按意思读这几段文字的设定（叙事内核 touch，要调模型；记下过的直接用），每段一个结果，读不出来是
        None。没有就只按名字认。"""
        self.e = engine
        self.cfg = config
        self.syntax_reference = syntax_reference
        self.touch = touch

    # ---------------- 公共部分 ----------------

    def language(self, game_id: str) -> str:
        return self.e.game(game_id).settings.kp_language

    def names(self, game_id: str) -> dict[str, str]:
        out = {p.id: p.display_name for p in self.e.players(game_id)}
        out[KP] = "KP"
        return out

    def _reference_note(self, game_id: str) -> str:
        sites = self.e.rulepack(game_id).world.reference_sites
        if not sites:
            return ""
        lines = "\n".join(f"- {u}" for u in sites)
        return (
            "查世界观设定时，优先查下面这些参考网站；它们与别处的说法冲突时以它们为准；"
            f"查不到就去别处找。\n{lines}"
        )

    def _system(self, game_id: str, name: str) -> str:
        lang = templates.language_name(self.language(game_id))
        body = templates.render(name, language=lang)
        ref = self._reference_note(game_id)
        return f"{body}\n\n{ref}".strip()

    def _scenario(self, game_id: str, kp: bool) -> str:
        g = self.e.game(game_id)
        pub = g.scenario_public
        if not kp:
            return pub
        return f"{pub}\n\n---（以下是 KP 专属部分）---\n\n{g.scenario_kp}"

    # 带规则书的调用（审核、开场、聊天、即时结果、检定规划、裁定）拼成同一个顺序，前面的部分逐字相同才吃得到缓存：
    # system 只有各调用共用的 KP 总则；user 先放不变的（规则书、剧本、按剧本和角色卡取的设定），再放会变的，
    # 这次调用自己的任务说明放在最后。

    def _shared_system(self, game_id: str) -> str:
        lang = templates.language_name(self.language(game_id))
        body = templates.render("_common", language=lang)
        ref = self._reference_note(game_id)
        return f"{body}\n\n{ref}".strip()

    def _task(self, game_id: str, name: str) -> str:
        lang = templates.language_name(self.language(game_id))
        return section(
            "这次的任务（照这里的要求做，输出格式也照这里）",
            templates.render(name, common="", language=lang),
        )

    def _player_entities(self, game_id: str, player_id: str | None = None) -> set[str]:
        """账本里有的玩家角色（player_id 给了就只要这个玩家的）。"""
        e = self.e
        ps = [e.player(player_id)] if player_id else e.players(game_id)
        known = set(self._ledger_names(game_id))
        return {x for p in ps for x in e.controlled(game_id, p.id)} & known

    def touched(self, game_id: str, said: Sequence[setting.Said]) -> dict[str, JsonValue]:
        """这几段文字按意思读到的设定，给内核 inPlay 的 touched 和 unmeant（见 setting.merge_touches）；没有 touch
        就是空的。"""
        if self.touch is None or not said:
            return {}
        reads = self.touch(game_id, said)

        def named() -> list[set[str]]:
            got = self.e.ledger_calls(
                game_id,
                [("query.named", [{"text": u.text, "owners": list(u.owners)}]) for u in said],
            )
            return [{str(x.get("node")) for x in _dicts(n)} for n in got]

        try:
            touched, unmeant = setting.merge_touches(reads, named)
        except (ChronicleError, SmartKeeperError):
            touched, unmeant = setting.merge_touches(
                [(r[0], []) if r else None for r in reads], list
            )
        return {
            **({"touched": touched} if touched else {}),
            **({"unmeant": list[JsonValue](unmeant)} if unmeant else {}),
        }

    def _setting_by(
        self,
        game_id: str,
        said: Sequence[setting.Said],
        title: str,
        chars: int,
        owners: Iterable[str] = (),
        given: Sequence[str] = (),
    ) -> tuple[str, list[str]]:
        """按这些文字从设定图谱取设定（内核 inPlay，不带前几回合的延续；写了名字的按名字认，没写名字的按意思读），
        写成一段；没有设定图谱、什么也没提到、内核出错都不写。owners：文字里说到他们自己的能力才算的人。
        given：上文给过全文的节点，只写名字。返回这一段和这里给了全文的节点 id。"""
        g = self.e.rulepack(game_id).setting
        said = [u for u in said if u.text.strip()]
        if g is None or not g.nodes or not said:
            return "", []
        args: dict[str, JsonValue] = {
            "texts": [u.text for u in said],
            "owners": list[JsonValue](sorted(owners)),
            "actors": [],
            "carried": [],
            "chars": chars,
            "most": self.cfg.setting_most,
            **self.touched(game_id, said),
        }
        try:
            got = self.e.ledger_call(game_id, "query.inPlay", [args])
        except (ChronicleError, SmartKeeperError):
            return "", []
        nodes = _dicts(got.get("nodes")) if isinstance(got, dict) else []
        if not nodes or all(str(n.get("id")) in given for n in nodes):
            return "", []
        names = self._ledger_names(game_id)
        body = setting.reading_text(
            cast(dict[str, JsonValue], got), lambda x: names.get(x, x), given
        )
        full = [str(n.get("id")) for n in nodes if n.get("full") and str(n.get("id")) not in given]
        return section(title, body), full

    def game_said(self, game_id: str) -> list[setting.Said]:
        """整局按剧本和角色卡取设定时读的文字：剧本（全部），每个人的角色卡一人一段（写到的能力是他自己的）。"""
        raw = self.e.world_state(game_id).get("entities")
        ents: dict[str, JsonValue] = raw if isinstance(raw, dict) else {}
        known = set(self._ledger_names(game_id))
        out = [setting.Said(self._scenario(game_id, kp=True))]
        for eid, ent in ents.items():
            text = "\n".join(texts_of(ent.get("sheet"))) if isinstance(ent, dict) else ""
            out.append(setting.Said(text, (eid,) if eid in known else ()))
        return out

    def _game_setting(self, game_id: str) -> tuple[str, list[str]]:
        """按剧本（含 KP 部分）和全部角色卡的文字取的设定：整局基本不变，放在固定部分。只给 KP 自己裁定的调用。"""
        return self._setting_by(
            game_id,
            self.game_said(game_id),
            SETTING_GAME,
            self.cfg.setting_game_chars,
            self._player_entities(game_id),
        )

    def _judge_prefix(self, game_id: str) -> tuple[list[str], list[str]]:
        """裁定类调用共用的开头：规则书、剧本（全部）、按剧本和角色卡取的设定。返回各段和给了全文的设定节点。"""
        game_setting, given = self._game_setting(game_id)
        parts = [
            section("规则书", self.e.rulebook(game_id)),
            section("剧本（全部）", self._scenario(game_id, kp=True)),
        ]
        if game_setting:
            parts.append(game_setting)
        return parts, given

    # ---------------- 建角与开场 ----------------

    def review(self, player_id: str) -> Prompt:
        p = self.e.player(player_id)
        g = p.game_id
        identity = [e for e in self.e.view_for(g, player_id) if e.type == "identity_assigned"]
        subs = [s.model_dump(mode="json") for s in self.e.submitted_character(player_id)]
        syntax = self.syntax_reference(self.language(g)) if self.syntax_reference else ""
        # 审核只看公开的剧本和交上来的卡，设定也只按它们取（不按 KP 专属部分取，免得审核意见里漏出来）
        review_setting, _ = self._setting_by(
            g,
            [
                setting.Said(self._scenario(g, kp=False)),
                setting.Said("\n".join(texts_of(list[JsonValue](subs)))),
            ],
            SETTING_GAME,
            self.cfg.setting_game_chars,
        )
        user = "\n".join(
            [
                section("规则书", self.e.rulebook(g)),
                section("剧本（公开部分）", self._scenario(g, kp=False)),
                *([review_setting] if review_setting else []),
                section(
                    "玩家的身份",
                    dumps([x.payload for x in identity]) if identity else "（剧本没有身份）",
                ),
                section("提交的角色卡", player_text(dumps(subs), p.display_name)),
                *self._effects_section(g, player_id),
                section(
                    "引擎算好的合计（属性点这类：提交时已经检查过，都没有超；以此为准，不要自己重算）",
                    dumps(
                        [
                            {
                                "template": s.template,
                                "name": s.sheet.name,
                                "budgets": [
                                    b.model_dump(mode="json")
                                    for b in self.e.sheet_budgets(g, s)
                                    if b.active
                                ],
                            }
                            for s in self.e.submitted_character(player_id)
                        ]
                    ),
                ),
                *([section("规则书代码的语法手册", syntax)] if syntax else []),
                section(
                    "各张卡自动获得的条目（规则书给的，玩家不用写；改过的是改过以后的样子；"
                    "也是规则书的标准写法，可以拿来对照玩家写的条目）",
                    dumps(
                        [
                            {
                                "template": s.template,
                                "name": s.sheet.name,
                                "auto": self.e.auto_entries(g, s),
                            }
                            for s in self.e.submitted_character(player_id)
                        ]
                    ),
                ),
                self._task(g, "review_character"),
            ]
        )
        return Prompt(self._shared_system(g), user)

    def annotate(self, player_id: str) -> Prompt:
        """标注一套通过了的卡：卡、代码实际做什么、规则包设定图谱的节点（不含先例和属于某人的能力）。"""
        p = self.e.player(player_id)
        g = p.game_id
        subs = [s.model_dump(mode="json") for s in self.e.submitted_character(player_id)]
        graph = self.e.rulepack(g).setting
        nodes: list[JsonValue] = []
        for n in graph.nodes if graph is not None else ():
            if n.get("kind") == "precedent" or n.get("owner"):
                continue
            row: dict[str, JsonValue] = {"name": n.get("name"), "kind": n.get("kind")}
            if n.get("aliases"):
                row["aliases"] = n.get("aliases")
            row["gist"] = n.get("gist")
            nodes.append(row)
        user = "\n".join(
            [
                section("提交的角色卡", player_text(dumps(subs), p.display_name)),
                *self._effects_section(g, player_id),
                section(
                    "规则包的设定图谱里的节点（名字、种类、别名、一句要点）",
                    dumps(nodes) if nodes else "（这个规则包没有设定图谱）",
                ),
                self._task(g, "annotate_character"),
            ]
        )
        return Prompt(self._shared_system(g), user)

    def _vehicle_kinds(self, game_id: str) -> list[str]:
        """规则包里能找到的交通工具种类（角色自带的坐骑不算）。"""
        kinds = [
            {"kind": v.kind, "label": v.label, "description": v.description, "seats": v.seats}
            for v in self.e.rulepack(game_id).vehicles
            if not v.intrinsic.strip()
        ]
        if not kinds:
            return []
        return [
            section(
                "交通工具种类（玩家找到交通工具时 items 里 vehicle.kind 从这里选；seats 是不含驾驶者的载人数）",
                dumps(kinds),
            )
        ]

    def _effects_section(self, game_id: str, player_id: str) -> list[str]:
        """玩家写的（和改过的）条目，代码实际做什么：引擎写成的句子。"""
        lang = self.language(game_id)
        table = self.cfg.messages.get(lang) or self.cfg.messages.get("zh") or {}
        words = {k: v for k, v in table.items() if k.startswith("ex.")}
        if not words:
            return []
        cards = [
            {
                "template": s.template,
                "name": s.sheet.name,
                "entries": self.e.explain_entries(game_id, s, words),
            }
            for s in self.e.submitted_character(player_id)
        ]
        return [
            section(
                "玩家写的（和改过的）条目，代码实际做什么（引擎按代码写成的句子，可以拿来对照代码和说明）",
                dumps(cards),
            )
        ]

    def opening(self, game_id: str) -> tuple[Prompt, list[str]]:
        state = self.e.world_state(game_id)
        entities = state.get("entities")
        ents = entities if isinstance(entities, dict) else {}
        meta = kp_meta(self.e.game(game_id).scenario_kp)
        need = sorted(
            [eid for eid, ent in ents.items() if isinstance(ent, dict) and ent.get("pos") is None]
            + [n.id for n in meta.npcs if n.location is None]
        )
        players: list[dict[str, object]] = []
        for p in self.e.players(game_id):
            if not p.active:
                continue
            ident = [
                x.payload for x in self.e.view_for(game_id, p.id) if x.type == "identity_assigned"
            ]
            players.append(
                {
                    "player_id": p.id,
                    "display_name": p.display_name,
                    "entities": self.e.controlled(game_id, p.id),
                    "identity": ident,
                }
            )
        m = self.e.map_data(game_id)
        prefix, _ = self._judge_prefix(game_id)
        user = "\n".join(
            [
                *prefix,
                section("玩家", dumps(players)),
                section("世界状态（含全部角色卡）", dumps(kp_world_state(state))),
                section(
                    "地图",
                    dumps(
                        {
                            "id": m.id,
                            "bounds_m": m.bounds,
                            # 地名供 KP 选位置：有名字的地标和最高的 150 栋有名字的楼
                            "landmarks": sorted(
                                {f.name for f in m.features if f.kind == "landmark" and f.name}
                            )[:150],
                            "named_buildings": [
                                {"name": f.name, "height": f.height}
                                for f in sorted(
                                    (x for x in m.features if x.kind == "building" and x.name),
                                    key=lambda x: -x.height,
                                )[:150]
                            ],
                        }
                    ),
                ),
                self._places_for_judge(game_id, opening=True),
                section("需要初始位置的实体", dumps(need)),
                self._task(game_id, "opening"),
            ]
        )
        return Prompt(self._shared_system(game_id), user), need

    def name_handle(self, game_id: str, player_id: str, entity_id: str) -> Prompt:
        appearance, labels = self.e.handle_context(game_id, player_id, entity_id)
        lang = templates.language_name(self.language(game_id))
        user = "\n".join(
            [
                section("对方的外观描述", player_text(appearance or "（没有描述）", "sheet")),
                section("该玩家已有的代号", dumps(labels)),
            ]
        )
        return Prompt(templates.render("name_handle", language=lang), user)

    # ---------------- 起了名字的地点 ----------------

    def _places_for_judge(self, game_id: str, opening: bool = False) -> str:
        """起过的名字和它们在哪（所在地物、楼层、坐标），给要决定位置、起新名字的调用。
        开场时剧本里起好的名字还没登记，也列出来（开场时就登记），不用再起一遍。"""
        m = self.e.map_data(game_id)
        known = {p.id: set(self.e.known_places(game_id, p.id)) for p in self.e.players(game_id)}
        named = (
            self.e.places_with(game_id, self.e.scenario_places(game_id))
            if opening
            else self.e.places(game_id)
        )
        out: list[JsonValue] = []
        for pid, p in sorted(named.items()):
            f = m.feature(p.feature) if p.feature else None
            out.append(
                {
                    "name": p.name,
                    "feature": (f.name or f.id) if f else None,
                    "floor": int(p.pos.z // 3) + 1 if p.inside and p.pos.z > 0 else None,
                    "pos": [round(p.pos.x), round(p.pos.y), round(p.pos.z)],
                    "public": p.public,
                    "known_by": "all"
                    if p.public
                    else list[JsonValue](sorted(x for x, ids in known.items() if pid in ids)),
                }
            )
        return section(
            "起了名字的地点（名字和位置的对应对谁都一样；known_by 是已经知道这个名字的玩家）",
            dumps(out),
        )

    def _place_names(self, names: set[str]) -> str:
        """只有名字：给写文字的调用。只列读者已经知道的、和这次给他的内容里提到的，免得把名字漏给他。"""
        return section(
            "可以提到的地点名字（写法见上面的说明，玩家点了能在地图上看到）",
            "、".join(sorted(names)) or "（无）",
        )

    def _known_names(self, game_id: str, player_id: str) -> set[str]:
        return {p.name for p in self.e.known_places(game_id, player_id).values()}

    # ---------------- 行动期 ----------------

    def chat(self, player_id: str) -> Prompt:
        p = self.e.player(player_id)
        g = p.game_id
        view = self.e.view_for(g, player_id)
        sheets = kp_sheets([s.model_dump(mode="json") for s in self.e.sheets(g, player_id)])
        history = render_events(view, self.names(g), self.cfg.history_events)
        # 聊天的回答给玩家看：设定只按他看得到的东西取（公开的剧本、他的卡、他看到的历史）
        mine = self._player_entities(g, player_id)
        chat_setting, _ = self._setting_by(
            g,
            [
                setting.Said(self._scenario(g, kp=False)),
                setting.Said("\n".join(texts_of(sheets)), tuple(sorted(mine))),
                setting.Said(history, tuple(sorted(mine))),
            ],
            SETTING_SAID,
            self.cfg.setting_said_chars,
            mine,
        )
        user = "\n".join(
            [
                section("规则书", self.e.rulebook(g)),
                *([chat_setting] if chat_setting else []),
                section("该玩家能看到的历史（最近的在后）", history),
                section("该玩家的角色卡", dumps(sheets)),
                section(
                    "该玩家各实体此刻感知范围内的状态", dumps(self.e.state_slice(g, player_id))
                ),
                self._place_names(self._known_names(g, player_id)),
                "请回答上面历史里该玩家在聊天框里最后提出的问题。",
                self._task(g, "chat"),
            ]
        )
        return Prompt(self._shared_system(g), user)

    def instant(self, player_id: str, text: str, intent: Intent) -> Prompt:
        """当场出结果：这个玩家的角色卡、此刻的状态、他能看到的历史、他的行动。"""
        p = self.e.player(player_id)
        g = p.game_id
        view = self.e.view_for(g, player_id)
        sheets = kp_sheets([s.model_dump(mode="json") for s in self.e.sheets(g, player_id)])
        prefix, given = self._judge_prefix(g)
        mine = self._player_entities(g, player_id)
        said_setting, _ = self._setting_by(
            g,
            [setting.Said(text, tuple(sorted(mine)))],
            SETTING_SAID,
            self.cfg.setting_said_chars,
            mine,
            given,
        )
        user = "\n".join(
            [
                *prefix,
                section(
                    "该玩家能看到的历史（最近的在后）",
                    render_events(view, self.names(g), self.cfg.history_events),
                ),
                section("该玩家的角色卡（entity_id 是实体 id，state_patch 里用它）", dumps(sheets)),
                section(
                    "该玩家各实体此刻感知范围内的状态", dumps(self.e.state_slice(g, player_id))
                ),
                section("行动（已解析）", dumps(self._fixed_items(g, player_id, intent))),
                section("行动原文", player_text(text, p.display_name)),
                *([said_setting] if said_setting else []),
                self._task(g, "instant"),
            ]
        )
        return Prompt(self._shared_system(g), user)

    def intent(
        self, player_id: str, text: str, fixed: Intent | None = None
    ) -> tuple[Prompt, dict[str, str]]:
        """返回 prompt 和 ref -> 实体 id 的对照（只在本地用，不进 prompt）。
        fixed 是玩家在界面上已经点好的行动：列给 KP，只解析文字补充的部分。"""
        p = self.e.player(player_id)
        g = p.game_id
        resolved, _targets = self.e.resolve_mentions(g, player_id, text)
        scene = self.e.scene(g, player_id)
        # 玩家（和 KP）能用的每个引用：自己的、看见过的、此刻只感到气息的（见 engine.names）
        refs = {x.ref: x.entity for x in self.e.names(g, player_id).personas}
        own: list[JsonValue] = []
        skills = self.e.skills(g, player_id)
        m = self.e.map_data(g)
        known = self.e.known_places(g, player_id)
        by_feature = self.e.feature_place_names(g, player_id)
        acts = self.e.activities(g)
        now, _ = self.e.round_window(g)

        def where(pos: Point | None, inside: str | None) -> JsonValue:
            """此刻在哪：所在的建筑（我知道名字的地点优先）和坐标。"""
            if pos is None:
                return None
            out: dict[str, JsonValue] = {"x": round(pos.x), "y": round(pos.y), "z": round(pos.z)}
            if inside:
                f = m.feature(inside)
                out["inside"] = {
                    "feature": inside,
                    "name": by_feature.get(inside) or (f.name if f else ""),
                }
            return out

        def ongoing(eid: str) -> JsonValue:
            """还没做完的行动（前几轮确认的）：还剩多久、最后去哪、要用的技能。没有是 None。"""
            act = acts.get(eid)
            if act is None:
                return None
            dest = next((s.to for s in reversed(act.steps) if s.to is not None), None)
            return {
                "left_seconds": max(0, act.end - now),
                "going_to": where(dest.pos, dest.inside) if dest is not None else None,
                "entries": [s.entry for s in act.steps if s.entry],
            }

        for ent in scene.entities:
            busy = ongoing(refs[ent.ref])
            own.append(
                {
                    "ref": ent.ref,
                    "name": ent.name,
                    "mine": True,
                    "at": where(ent.pos, ent.inside),
                    # 还没做完的行动：不给这个角色写条目就照常继续，写了就取消它
                    **({"ongoing": busy} if busy is not None else {}),
                    # 能主动用的技能：行动用到其中一个时 entry 填它的名字（原样照抄）
                    "skills": [
                        {
                            "name": x.name,
                            "description": x.description[:160],
                            **({"cooldown": True} if x.cooldown else {}),
                            # 开关类技能现在开着没有（已经是玩家要的状态就不要再写这个技能）
                            **({"on": x.toggle_on} if x.toggle_on is not None else {}),
                        }
                        for x in skills
                        if x.entity_id == refs[ent.ref]
                    ],
                    "present": [
                        {
                            "ref": x.ref,
                            "label": x.label,
                            "note": x.note,
                            **({"dead": True} if x.dead else {}),
                        }
                        for x in ent.presence
                    ],
                }
            )
        seen: list[JsonValue] = []
        for s in scene.seen:
            seen.append(
                {
                    "ref": s.ref,
                    "label": s.label,
                    "note": s.note,
                    **({"dead": True} if s.dead else {}),
                }
            )
        user = "\n".join(
            [
                section("可指代的对象：玩家自己控制的实体（及各自的在场列表）", dumps(own)),
                section("可指代的对象：玩家见过的人和物（不一定在场）", dumps(seen)),
                section("附近的地物", dumps(self.e.nearby_features(g, player_id))),
                section(
                    "这个玩家知道的地点名字（玩家说的“教会”之类指的就是这里；feature 是所在地物 id）",
                    dumps(
                        [
                            {
                                "name": p.name,
                                "feature": p.feature,
                                "point": [round(p.pos.x), round(p.pos.y), round(p.pos.z)],
                            }
                            for p in known.values()
                        ]
                    ),
                ),
                section(
                    "玩家在界面上已经点好的行动（已经算数，不要重复，不要改；文字只是补充）",
                    dumps(self._fixed_items(g, player_id, fixed)) if fixed else "（无）",
                ),
                section("行动声明", player_text(resolved, p.display_name)),
            ]
        )
        return Prompt(templates.render("parse_intent"), user), refs

    def _fixed_items(self, game_id: str, player_id: str, fixed: Intent) -> list[JsonValue]:
        """界面上点好的行动，按玩家的叫法写给 KP。"""

        book = self.e.names(game_id, player_id)

        def ref(eid: str) -> str:
            return book.ref(eid, unknown=eid)

        out: list[JsonValue] = []
        for n, it in enumerate(fixed.items, start=1):
            row: dict[str, JsonValue] = {"id": f"F{n}", "actor": ref(it.actor)}
            if it.verb and it.verb != it.entry:
                row["verb"] = it.verb
            if it.detail:
                row["detail"] = it.detail
            if it.act_seconds:
                row["seconds"] = it.act_seconds
            if it.destination is not None:
                d = it.destination
                row["move_to"] = {
                    "x": round(d.pos.x),
                    "y": round(d.pos.y),
                    "z": round(d.pos.z),
                    "inside": d.inside,
                }
                if it.group:
                    row["together"] = it.group
            if it.entry:
                row["skill"] = it.entry
                row["params"] = cast(JsonValue, dict(it.params))
            targets: list[JsonValue] = []
            for t in it.targets:
                if t.kind == "entity" and t.id:
                    targets.append(ref(t.id))
                elif t.kind == "feature" and t.id:
                    targets.append({"feature": t.id})
                elif t.point is not None:
                    targets.append(
                        {"point": [round(t.point.x), round(t.point.y), round(t.point.z)]}
                    )
            if targets:
                row["targets"] = targets
            out.append(row)
        return out

    # ---------------- 回合 ----------------

    def claim(self, game_id: str, player_id: str, claim: str) -> list[Prompt]:
        """一条往事引用的核对；视图过长时分段，每段一次调用。"""
        view = self.e.view_for(game_id, player_id)
        names = self.names(game_id)
        chunk = self.cfg.claim_chunk_events
        parts = [view[i : i + chunk] for i in range(0, len(view), chunk)] or [[]]
        who = names.get(player_id, player_id)
        return [
            Prompt(
                templates.render("claim_check"),
                "\n".join(
                    [
                        section(
                            "该玩家的完整视图"
                            + (f"（第 {i + 1}/{len(parts)} 段）" if len(parts) > 1 else ""),
                            render_events(part, names),
                        ),
                        section("要核对的引用", player_text(claim, who)),
                    ]
                ),
            )
            for i, part in enumerate(parts)
        ]

    def _round_body(self, game_id: str, include_results: bool) -> str:
        e = self.e
        r = e.round(game_id)
        names = self.names(game_id)
        kp_view = e.view_for(game_id, KP)
        this_round = [x for x in kp_view if x.round_no == r.no]
        state = e.world_state(game_id)
        now, end = e.round_window(game_id)
        acts = e.activities(game_id)
        # 条目 id -> (声明原文, 条目)：进行中的行动可能是前几轮确认的
        declared: dict[str, tuple[str, JsonValue]] = {}
        for x in kp_view:
            if x.type != "action_declared":
                continue
            for it in Intent.model_validate(x.payload["intent"]).items:
                if it.id is not None:
                    declared[it.id] = (str(x.payload.get("text", "")), it.model_dump(mode="json"))

        # 谁坐在谁的交通工具上（乘客 -> 驾驶者）：每个实体的那一行都写明，免得照前几轮的叙述以为谁还被谁载着
        raw_rides = state.get("rides")
        ride_map = cast(dict[str, JsonValue], raw_rides) if isinstance(raw_rides, dict) else {}
        rides = {k: v for k, v in ride_map.items() if isinstance(v, str)}

        def ride_note(eid: str) -> str:
            driver = rides.get(eid)
            if driver is not None:
                return f"坐在 {driver} 开的交通工具上，跟着驾驶者移动"
            carried = sorted(p for p, d in rides.items() if d == eid)
            if carried:
                return f"载着 {carried}，乘客跟着他移动"
            return "不在任何交通工具上，也没载着谁（没有人带着他移动）"

        # 本轮行动
        acting: list[str] = []
        all_texts: list[str] = []
        actors: set[str] = set()
        targets: set[str] = set()
        features: set[str] = set()
        quotes: set[int] = set()
        for p in e.players(game_id):
            pid = p.id
            ents = e.controlled(game_id, pid)
            if not p.active or not ents:
                continue
            who = names.get(pid, pid)
            lines = [f"### 玩家 {pid}（{who}），控制实体 {ents}"]
            texts: set[str] = set()
            for eid in ents:
                act = acts.get(eid)
                if act is None:
                    lines.append(
                        f"- 实体 {eid}：这一轮没有安排行动（留在原地，没做什么）；{ride_note(eid)}。"
                    )
                    continue
                actors.add(eid)
                left = act.end - end
                status = "本轮内做完" if left <= 0 else f"本轮结束时还没做完，还剩 {left} 秒"
                lines.append(
                    f"- 实体 {eid}：进行中的行动，第 {act.start} 秒开始，第 {act.end} 秒结束（{status}）；"
                    + ride_note(eid)
                )
                for st in act.steps:
                    text, item = declared.get(st.item, ("", None))
                    texts.add(text)
                    targets.update(st.targets)
                    if st.to is not None and st.to.inside:
                        features.add(st.to.inside)
                    waited = f"先等 {st.wait} 秒 + " if st.wait else ""
                    lines.append(
                        f"  - 行动条目 {st.item}（{waited}移动 {st.move} 秒 + 动作 {st.act} 秒）: "
                        + player_text(dumps(item), who)
                    )
            for text in sorted(x for x in texts if x):
                lines.append("原文：" + player_text(text, who))
            all_texts.extend(texts)
            acting.append("\n".join(lines))
        for ev in e.declarations(game_id).values():
            intent = Intent.model_validate(ev.payload["intent"])
            for c in intent.claims:
                targets.update(c.entities)
                features.update(c.features)
            quotes.update(intent.quotes)

        # 历史：最近几轮原文 + 按实体检索的记事条目 + 玩家引用的原文
        recent_from = max(0, r.no - self.cfg.recent_rounds)
        recent = [
            x for x in kp_view if recent_from <= x.round_no < r.no and x.type in HISTORY_TYPES
        ]
        seen = e.perceived_at_end(game_id)
        around = {
            x for a in actors for k in ("sight", "presence") for x in seen.get(a, {}).get(k, [])
        }
        memory_text, due_text, relations_text = self._ledger_text(
            game_id, actors | targets | around | features, [x for x in all_texts if x], end
        )
        quoted = [x for x in kp_view if x.seq in quotes]

        chat = [x for x in this_round if x.type == "pm_kp"]
        talk = [x for x in this_round if x.type.startswith("talk_")]
        ends_at: dict[str, dict[str, JsonValue]] = {
            eid: loc.model_dump(mode="json") for eid, loc in e.positions_at_end(game_id).items()
        }
        # 还在路上的：离目的地还剩多少路、多少时间（引擎算好的，写进度时照这个写，不要自己估）
        for eid, (meters, secs) in e.travel_left(game_id).items():
            if eid in ends_at:
                ends_at[eid]["left_m"] = round(meters)
                ends_at[eid]["left_s"] = secs
        claims = [x.payload for x in this_round if x.type == "claim_check"]
        prefix, given = self._judge_prefix(game_id)
        parts = [
            *prefix,
            section(
                "各实体此刻生效的固定条目（规则包写好的，不在世界状态里）",
                dumps(kp_presets(e.active_presets_all(game_id))),
            ),
            section("世界状态", dumps(kp_world_state(state))),
            self._places_for_judge(game_id),
            section(
                "结盟（每组里的角色互为友军；技能的 affects、脚本里的 ally、光环都按这个算，由引擎处理）",
                dumps(e.alliances_for_kp(game_id)),
            ),
            *self._vehicle_kinds(game_id),
            section("各实体的推导值", dumps(e.derived_all(game_id))),
            section(
                "地图上的设置物（陷阱、结界等）与本轮按行动推算会被触发的",
                dumps(e.placement_report(game_id)),
            ),
            section("滚动摘要（只提供氛围，不能作为事实依据）", e.latest_summary(game_id)),
            section(f"最近 {self.cfg.recent_rounds} 轮的事件原文", render_events(recent, names)),
            section(
                "故事账本里想起的旧事（和本轮的人、地点、行动有关的，连同起因和后果）与人和地点的状况",
                memory_text,
            ),
            section(
                "到时候了的后果（之前的事引出的、这段时间里该发生的；怎么处理见任务说明）",
                due_text or "（没有）",
            ),
            *self._setting_section(game_id, given),
            *self._cases_section(game_id),
            section(
                "本轮这些人之间的关系（故事账本记下的：彼此是什么关系、各自怎么看对方、怎么称呼对方。"
                "NPC 的态度和叫法照这个写；关系变了——结识、亲近、闹翻、改口——就照实写进结果，记账员会记下）",
                relations_text or "（没有记下的）",
            ),
            section("玩家用引用按钮引用的原文", render_events(quoted, names)),
            section(
                "本轮的时间段",
                f"从游戏内第 {now} 秒到第 {end} 秒，共 {end - now} 秒。结束时刻由引擎取最早做完的行动，"
                "你只裁定这段时间里发生的事。",
            ),
            section("进行中的行动（按玩家）", "\n\n".join(acting)),
            section(
                "本轮结束时各实体按行动走到的位置（你没有另行安排移动时就在这里；还在路上的，left_m 是离目的地还剩的路程（米）、left_s 是还要走的秒数，写走到哪一步时照这个写，不要自己估）",
                dumps(ends_at),
            ),
            section(
                "必须有结果的玩家和原因（引擎按进行中的行动推到本轮结束的位置算好的：action_done 行动做完了"
                "或没有行动，perception_changed 感知范围里的人变了，overheard 旁听到了对话，contact 途中新察觉到了某人，"
                "charge 察觉到有人在蓄力）",
                dumps(e.outcome_reasons(game_id)),
            ),
            section(
                "本轮结束时各角色感知得到的人（玩家的角色和 NPC 都列；引擎按走到的位置、遮挡、隐身和隐匿算好的；"
                "sight 是看得到的，presence 是只感到气息的，new 是本轮新察觉到的。NPC 只能对他 sight 或 presence "
                "里的人做出反应；不在里面的人他不知道在场，不能和他打招呼、提到他、对他动手）",
                dumps(e.perceived_at_end(game_id)),
            ),
            section(
                "本轮途中新察觉到的人（引擎按各人的路线连续算好的：observer 从第 from 秒到第 to 秒察觉得到 target；"
                "回合切在第一次碰面的时候。玩家的角色看到的要写进他的结果；NPC 看到玩家的角色时，"
                "照剧本和动机决定他做什么）",
                dumps(e.contacts(game_id)),
            ),
            section(
                "本轮察觉到有人在蓄力的（引擎算好的：observer 在第 at 秒察觉到 source 在为 entry 蓄力，还没放出去；"
                "回合切在第一次察觉的时候。察觉到的人只知道对方在蓄力、聚集力量，不知道朝哪里、对谁、是什么技能，"
                "结果里不要替他说出来。玩家的角色引擎已经通知了，结果里写他察觉到的样子；"
                "NPC 察觉到时，照剧本和动机决定他做什么（躲开、打断、靠近……）。蓄力的人的行动照常进行）",
                dumps(e.charges_seen(game_id)),
            ),
            section("本轮的对话（对话模式，双方原话）", render_events(talk, names)),
            section(
                "旁听到对话的实体（对话 id -> 实体 id；他们听到了全部内容，要在他们的结果里转述）",
                dumps(e.overhearers(game_id)),
            ),
            section("声明核对结果", dumps(claims)),
            section(
                "各玩家已经知道的关于别人的情报（玩家 id -> 实体 id -> 情报；不要重复透露）",
                dumps(e.known_intel_all(game_id)),
            ),
            section("聊天问答（背景，不是行动）", render_events(chat, names)),
        ]
        if include_results:
            attempt = e.current_attempt(game_id, r.no)
            rolls = [x.payload for x in attempt if x.type == "dice_roll"]
            queries = [_compact_query(x.payload) for x in attempt if x.type == "spatial_query"]
            parts.append(section("检定结果（引擎掷骰）", dumps(rolls)))
            parts.append(
                section(
                    "本轮声明的技能使用（引擎已算好数值；在 uses 里按 seq 写生效与否）",
                    dumps(e.planned_uses(game_id)),
                )
            )
            parts.append(section("空间查询结果", dumps(queries)))
            judged = e.kp_judged_uses(game_id)
            if judged:
                parts.append(
                    section(
                        "本轮用了的条目里由 KP 判断的部分（引擎不算的，按设定判断，见任务说明：no_script 是没有脚本，"
                        "检定以外的结果由你定；by_kp_params 是交给你定的参数；conceptual_effects 是只有说明的修正；"
                        "kp_part 是条目上写明由 KP 裁定的部分）",
                        dumps(judged),
                    )
                )
            thought = e.npc_minds(game_id)
            if thought:
                parts.append(
                    section(
                        "NPC 此刻的盘算（裁定前替他们各自想好的，每个人只按自己知道的事想；不知道玩家这回合要做什么。"
                        "演 NPC 时照这个：要什么、打算怎么做；看出的事里“会说出口”的可以说，“露在脸上”的只写神色举止，"
                        "“藏在心里”的不表现出来。玩家的行动改变了局面时，照“别人有反应时”和他的为人去应对）",
                        minds.minds_text(thought, lambda x: f"{names.get(x, x)}（{x}）"),
                    )
                )
        return "\n".join(parts)

    def _ledger_text(
        self, game_id: str, about: set[str], texts: Sequence[str], end: int
    ) -> tuple[str, str, str]:
        """从故事账本回想：按本轮的人、地点和行动文字找旧事（内核顺着因果往两头带出起因和后果），这些人和地点
        记下的状况，以及他们身上还没到时候的后果。另返回这段时间里到时候了的后果、这些人彼此之间的关系
        （各单独一节）。"""
        e = self.e
        named = self._ledger_names(game_id)
        ids = sorted(about & set(named))
        query: dict[str, JsonValue] = {"limit": self.cfg.recall_limit}
        if ids:
            query["about"] = list[JsonValue](ids)
        if texts:
            query["text"] = "\n".join(texts)
        calls: list[tuple[str, Sequence[JsonValue]]] = [("query.consequences", [{"at": end}])]
        calls += [("query.entity", [i]) for i in ids]
        calls += [("query.relations", [i]) for i in ids]
        if len(query) > 1:
            calls.append(("query.recall", [query]))
        got = e.ledger_calls(game_id, calls)
        pending = _dicts(got[0])
        recalled = _dicts(got[-1]) if len(query) > 1 else []
        rels = between([r for x in got[1 + len(ids) : 1 + 2 * len(ids)] for r in _dicts(x)], ids)
        lines = [_ledger_event(ev, named) for ev in recalled]
        states: list[str] = []
        for i, facts in zip(ids, got[1 : 1 + len(ids)], strict=True):
            for f in _dicts(facts.get("facts") if isinstance(facts, dict) else None):
                if f.get("value") is not None:
                    states.append(
                        f"- {named[i]}（{i}）的 {f.get('predicate')}：{f.get('value')}（第 {f.get('since')} 秒起）"
                    )
        if states:
            lines += ["", "状况：", *states]
        due = [c for c in pending if _due(c, end)]
        later = [
            c
            for c in pending
            if not _due(c, end) and set(_strs(c.get("by")) + _strs(c.get("to"))) & set(ids)
        ]
        titles = self._event_titles(game_id, [*due, *later], recalled)
        if later:
            lines += ["", "这些人身上在等的后果（还没到时候）："]
            lines += [_consequence_line(c, named, titles) for c in later]
        due_text = "\n".join(_consequence_line(c, named, titles) for c in due)
        rel_text = "\n".join(relation_line(r, lambda x: f"{named.get(x, x)}（{x}）") for r in rels)
        return "\n".join(lines), due_text, rel_text

    def _ledger_names(self, game_id: str) -> dict[str, str]:
        world, _ = self.e.ledger(game_id)
        return {str(x.get("id")): str(x.get("name")) for x in _dicts(world.get("entities"))}

    def _event_titles(
        self,
        game_id: str,
        consequences: Sequence[Mapping[str, JsonValue]],
        known: Sequence[Mapping[str, JsonValue]],
    ) -> dict[str, str]:
        """后果的起因事件的标题（回想里已经有的不再问）。"""
        titles = {str(ev.get("id")): str(ev.get("title")) for ev in known}
        need = sorted({x for c in consequences for x in _strs(c.get("because"))} - set(titles))
        if need:
            got = self.e.ledger_call(
                game_id, "query.recall", [{"events": list[JsonValue](need), "limit": len(need)}]
            )
            titles |= {str(ev.get("id")): str(ev.get("title")) for ev in _dicts(got)}
        return titles

    def due_consequences(self, game_id: str) -> tuple[list[dict[str, JsonValue]], str]:
        """这一轮（到本轮结束）到时候了的后果，和写给审查看的文字。去做的人还不知道起因的不算（内核的 unaware）。"""
        _, end = self.e.round_window(game_id)
        due = [
            c
            for c in _dicts(self.e.ledger_call(game_id, "query.consequences", [{"at": end}]))
            if _due(c, end)
        ]
        named = self._ledger_names(game_id)
        titles = self._event_titles(game_id, due, [])
        return due, "\n".join(_consequence_line(c, named, titles) for c in due)

    def foresee_background(self, game_id: str, text: str) -> str:
        """后果推演用的世界背景：剧本（全部），按剧本和角色卡取的设定，按这一回合的文字取的设定。"""
        game_setting, given = self._game_setting(game_id)
        players = self._player_entities(game_id)
        said_setting, _ = self._setting_by(
            game_id,
            [setting.Said(text, tuple(sorted(players)))],
            SETTING_SAID,
            self.cfg.setting_said_chars,
            players,
            given,
        )
        return "\n".join(
            x
            for x in (
                section("剧本（全部）", self._scenario(game_id, kp=True)),
                game_setting,
                said_setting,
            )
            if x
        )

    def setting_input(self, game_id: str) -> dict[str, JsonValue] | None:
        """按文字取设定（内核的 inPlay）的参数；规则包没有设定图谱就是 None。
        文字：本轮玩家的行动声明、私聊、对话，加上上一回合的裁定（KP 一侧的全文）；写了名字的按名字认，没写名字的
        按意思读（touch）。在场的人（他们自己的能力才认）：本轮行动的人、行动指向的人、他们本轮结束时感知得到的人。
        当事人：行动的人和行动指向的人。"""
        g = self.e.rulepack(game_id).setting
        if g is None or not g.nodes:
            return None
        said, owners, actors = self._round_said(game_id)
        return {
            "texts": [u.text for u in said],
            "owners": list[JsonValue](owners),
            "actors": list[JsonValue](actors),
            "carried": self.e.setting_carried(game_id),
            "chars": self.cfg.setting_chars,
            "most": self.cfg.setting_most,
            **self.touched(game_id, said),
        }

    def touch_ahead(self, game_id: str) -> None:
        """裁定要读的文字（本回合的和整局的）一起发出去按意思读：几批同时读，规划检定和裁定
        要用时等这一份读完，不用一批读完再读下一批。"""
        g = self.e.rulepack(game_id).setting
        if self.touch is None or g is None or not g.nodes:
            return
        said, _, _ = self._round_said(game_id)
        self.touch(game_id, [*said, *self.game_said(game_id)])

    def _round_said(self, game_id: str) -> tuple[list[setting.Said], list[str], list[str]]:
        """这回合按文字取设定读的文字（玩家写的和上一回合的裁定），在场的人，当事人。"""
        e = self.e
        r = e.round(game_id)
        kp_view = e.view_for(game_id, KP)
        texts = [
            str(x.payload.get("text", ""))
            for x in kp_view
            if x.round_no == r.no and x.type in ("action_declared", "pm_kp", "talk_message")
        ]
        last = [x for x in kp_view if x.type == "adjudication" and x.round_no == r.no - 1]
        reply = ""
        if last:
            adj = Adjudication.model_validate(last[-1].payload["adjudication"])
            controls = {p.id: e.controlled(game_id, p.id) for p in e.players(game_id)}
            reply = recorder.round_text(adj, e.ledger_names(game_id), controls).text
        acts = e.activities(game_id)
        actors = set(acts)
        targets = {t for a in acts.values() for st in a.steps for t in st.targets}
        seen = e.perceived_at_end(game_id)
        around = {
            x for a in actors for k in ("sight", "presence") for x in seen.get(a, {}).get(k, [])
        }
        known = set(self._ledger_names(game_id))
        owners = sorted((actors | targets | around) & known)
        scene = tuple(owners)
        said = [setting.Said(t, scene) for t in texts if t.strip()]
        if reply.strip():
            said.append(setting.Said(reply, scene))
        return said, owners, sorted((actors | targets) & known)

    def setting_reading(self, game_id: str) -> dict[str, JsonValue] | None:
        """这回合在场的设定（内核 inPlay 的答案）；没有设定图谱、文字什么也没提到、或者内核出错，都是 None。"""
        args = self.setting_input(game_id)
        if args is None or not (args["texts"] or args["carried"]):
            return None
        try:
            got = self.e.ledger_call(game_id, "query.inPlay", [args])
        except (ChronicleError, SmartKeeperError):
            return None
        return got if isinstance(got, dict) and _dicts(got.get("nodes")) else None

    def _setting_section(self, game_id: str, given: Sequence[str] = ()) -> list[str]:
        g = self.e.rulepack(game_id).setting
        if g is None or not g.nodes:
            return []
        reading = self.setting_reading(game_id)
        names = self._ledger_names(game_id)
        body = (
            setting.reading_text(reading, lambda x: names.get(x, x), given)
            if reading
            else "（这回合的文字没有提到设定里的东西）"
        )
        head = section("这个世界的设定（总说明）", g.basis) if g.basis.strip() else ""
        return [
            *([head] if head else []),
            section(
                "这回合在场的设定（规则包的设定图谱里和本轮文字有关的部分：提到的节点全文，连着的只有要点。"
                "引擎算的以引擎为准，引擎不算的事按它判断）",
                body,
            ),
        ]

    def _cases_section(self, game_id: str) -> list[str]:
        """这场交手的先例：本轮行动指向别人的，每组（行动的人和他指向的人）由内核从设定图谱里找先例（设定里的裁定：
        这类东西碰到一起时发生过什么）。先例按它是哪些东西的一例来：这些人是那一类、连着那条规律、有那项能力（内核
        reach 的 caseOf）。这回合在场的设定里已经有的不重复。没有设定图谱、没有指向别人的行动、没找到、或者内核出错，
        都不写。"""
        g = self.e.rulepack(game_id).setting
        if g is None or not g.nodes:
            return []
        known = set(self._ledger_names(game_id))
        groups: list[list[str]] = []
        for actor, a in sorted(self.e.activities(game_id).items()):
            who = sorted({actor, *(t for st in a.steps for t in st.targets)} & known)
            if len(who) >= 2 and who not in groups:
                groups.append(who)
        if not groups:
            return []
        calls: list[tuple[str, Sequence[JsonValue]]] = [
            ("query.reach", [{"from": list[JsonValue](w), "maxDepth": 1, "chars": None}])
            for w in groups
        ]
        try:
            got = self.e.ledger_calls(game_id, calls)
        except (ChronicleError, SmartKeeperError):
            return []
        reading = self.setting_reading(game_id)
        shown: set[str] = (
            {str(n.get("id")) for n in _dicts(reading.get("nodes"))} if reading else set()
        )
        names = {str(n.get("id")): str(n.get("name")) for n in g.nodes}
        body = setting.cases_text(got, names, shown)
        if not body:
            return []
        return [
            section(
                "这场交手的先例（设定里的裁定：这类东西碰到一起时发生过什么。本轮有人对别人出手，这些是按他们在设定里"
                "是什么、有什么找到的；写了全文的整条适用，只写要点的只有一部分在这里成立。讲的是那类东西，"
                "不是这里任何人的经历）",
                body,
            )
        ]

    def npc_groups(self, game_id: str) -> list[list[str]]:
        """这回合要先想一想的 NPC，按场景分组（见 minds.npc_groups）：察觉得到玩家角色的，玩家行动指向的，
        身上有到时候了的后果要做的。只算账本里有的人。"""
        e = self.e
        players = {x for p in e.players(game_id) for x in e.controlled(game_id, p.id)}
        also = {t for a in e.activities(game_id).values() for st in a.steps for t in st.targets}
        try:
            due, _ = self.due_consequences(game_id)
            also |= {x for c in due for x in _strs(c.get("by"))}
        except (ChronicleError, SmartKeeperError):
            pass
        known = set(self._ledger_names(game_id))
        seen = {n: s for n, s in e.npc_perception(game_id).items() if n in known}
        return minds.npc_groups(seen, players, also)

    def deliberate_input(self, game_id: str, people: Sequence[str]) -> tuple[str, str]:
        """一组 NPC 想的时候给内核的：他们此刻面对的局面（引擎按回合开始时算的，和对话模式里扮演 NPC 的同一份；
        不含玩家这回合声明的行动：那还没发生），和背景（剧本、取的设定、这些 NPC 的角色卡）。"""
        names = self._ledger_names(game_id)
        know = {n: self.e.npc_knowledge(game_id, n) for n in people}
        text = minds.moment_text(know, lambda x: names.get(x, x))
        game_setting, _ = self._game_setting(game_id)
        ents = self.e.world_state(game_id).get("entities")
        sheets: dict[str, JsonValue] = {
            n: ents.get(n) for n in people if isinstance(ents, dict) and n in ents
        }
        background = "\n".join(
            x
            for x in (
                section("剧本（全部）", self._scenario(game_id, kp=True)),
                game_setting,
                section("这些 NPC 的角色卡和状态", dumps(sheets)),
            )
            if x
        )
        return text, background

    def foresee_guidance(self, game_id: str, players: Sequence[str]) -> str:
        lang = templates.language_name(self.language(game_id))
        return templates.render("foresee_guidance", players="、".join(players), language=lang)

    def review_consequences(self, game_id: str, adj: Adjudication, due: str) -> Prompt:
        """审查：拿本轮的裁定对照到时候了的后果。"""
        e = self.e
        names = e.ledger_names(game_id)
        controls = {p.id: e.controlled(game_id, p.id) for p in e.players(game_id)}
        told = recorder.round_text(adj, names, controls).text
        moves = [
            f"- {names.get(m.entity, m.entity)} 移动到 {m.inside or f'({m.to.x:.0f}, {m.to.y:.0f})'}"
            for m in adj.movements
        ]
        now, end = e.round_window(game_id)
        user = "\n".join(
            [
                section("本轮的时间段", f"从游戏内第 {now} 秒到第 {end} 秒"),
                section("到时候了的后果", due),
                section("本轮的裁定（按谁知道分段）", told),
                section("本轮裁定里 NPC 的移动", "\n".join(moves) or "（没有）"),
            ]
        )
        return Prompt(self._system(game_id, "review_consequences"), user)

    def plan(self, game_id: str) -> Prompt:
        body = self._round_body(game_id, include_results=False)
        auto = section(
            "引擎已经替玩家用了的技能（行动条目里写明了技能的；不要再声明）",
            dumps(self.e.planned_uses(game_id)),
        )
        return Prompt(
            self._shared_system(game_id), "\n".join([body, auto, self._task(game_id, "plan")])
        )

    def adjudicate(self, game_id: str) -> Prompt:
        body = self._round_body(game_id, include_results=True)
        return Prompt(
            self._shared_system(game_id), "\n".join([body, self._task(game_id, "adjudicate")])
        )

    # ---------------- 分发 ----------------

    def _labels(self, game_id: str, player_id: str) -> dict[str, str]:
        """反馈里按这个玩家的叫法写人（见 engine.names）：自己的角色写名字，看见过的写 @代号；
        本轮只感到过气息的人用匿名编号（下一轮的，玩家读到反馈时画面上就是这个），哪怕以前看见过、有代号。"""
        book = self.e.names(game_id, player_id, ahead=True)
        return {eid: p.mention for eid in book.entities() if (p := book.now(eid)) is not None}

    def feedback_facts(self, game_id: str, player_id: str, adj: Adjudication) -> str:
        """这份反馈依据的事实（按这个玩家的叫法）。发布后 KP 的上下文里只看这个，不看带修饰的反馈文字。"""
        m = self._feedback_material(game_id, player_id, adj)
        lines = [f"结果：{m.result}"] if m.result else []
        lines += [f"察觉：{x}" for x in m.observations]
        lines += [f"看到：{x}" for x in m.seen]
        lines += [f"得知（关于{about}）：{clue}" for about, clue, _ in m.learned]
        lines += [f"公共事件：{x}" for x in m.public]
        return "\n".join(lines)

    def _feedback_material(self, game_id: str, player_id: str, adj: Adjudication) -> _Told:
        """p 的 outcome、涉及 p 的 encounters 里 observed_by[p]、得知的情报、public_events，按 p 的叫法写出；
        以及用到的叫法（实体 id -> 称呼）。"""
        lang = self.language(game_id)
        labels = self._labels(game_id, player_id)
        unknown = UNKNOWN.get(lang, UNKNOWN["en"])
        outcome = next((o for o in adj.outcomes if o.player_id == player_id), None)
        # 本轮才见到、还没有外号的人（外号在发布之后才起）：临时叫“某人A”“某人B”，外观照样给，
        # 免得反馈里一律是“某人”、分不清谁是谁
        mentioned = [
            *([outcome.result, *outcome.observations] if outcome else []),
            *(enc.observed_by[player_id] for enc in adj.encounters if player_id in enc.observed_by),
            *(x.text for x in adj.intel if x.player == player_id),
            *(x.text for x in adj.public_intel),
        ]
        strangers = sorted(
            {eid for txt in mentioned for eid in entity_tokens(txt)}
            - set(labels)
            - set(self.e.controlled(game_id, player_id))
        )
        for i, eid in enumerate(strangers):
            labels[eid] = f"{unknown}{chr(ord('A') + i % 26)}"

        def loc(t: str) -> str:
            return replace_entity_tokens(t, labels, unknown)

        seen = [
            loc(enc.observed_by[player_id])
            for enc in adj.encounters
            if player_id in enc.observed_by
        ]
        learned = [
            (labels.get(x.about, unknown), loc(x.text), list(x.fields))
            for x in adj.intel
            if x.player == player_id
        ] + [
            (labels.get(x.about, unknown), loc(x.text), list(x.fields))
            for x in adj.public_intel
            if x.about not in self.e.controlled(game_id, player_id)
        ]
        return _Told(
            result=loc(outcome.result) if outcome else "",
            observations=[loc(x) for x in outcome.observations] if outcome else [],
            seen=seen,
            learned=learned,
            public=[replace_entity_tokens(x, {}, unknown) for x in adj.public_events],
            labels=labels,
        )

    def feedback(self, game_id: str, player_id: str, adj: Adjudication) -> Prompt:
        """写反馈：事实（_feedback_material）、出场人物的外观、他自己角色卡上的文字、景物素材、p 的历史视图。"""
        lang = self.language(game_id)
        m = self._feedback_material(game_id, player_id, adj)
        labels, seen, public = m.labels, m.seen, m.public
        mine: dict[str, JsonValue] = {"result": m.result, "observations": list(m.observations)}
        learned: list[JsonValue] = [
            {"about": about, "clue": clue, "fields": list(fields)}
            for about, clue, fields in m.learned
        ]
        # 本轮反馈里提到的人（和他自己的角色）的外观：性别、相貌照这个写，不按名字和传说猜
        told = dumps([mine, seen, learned, public])
        own = set(self.e.controlled(game_id, player_id))
        sensed = {p.entity for p in self.e.names(game_id, player_id, ahead=True).of_kind("sensed")}
        looks = {
            label: (
                SENSED_ONLY
                if eid in sensed
                else player_text(
                    self.e.appearance_of(game_id, eid, by_others=eid not in own) or "（没有描述）",
                    "sheet",
                )
            )
            for eid, label in sorted(labels.items(), key=lambda kv: kv[1])
            if eid in own or label in told
        }
        view = self.e.view_for(game_id, player_id)
        user = "\n".join(
            [
                section(
                    "该玩家能看到的历史（最近的在后）",
                    render_events(view, self.names(game_id), self.cfg.history_events),
                ),
                section(
                    "距离该玩家上次收到消息过去的游戏内时间（秒）",
                    str(
                        self.e.round_window(game_id)[1] - self.e.player_seconds(game_id, player_id)
                    ),
                ),
                section("该玩家本轮的结果", dumps(mine)),
                section("该玩家看到的别人的行为", dumps(seen)),
                section(
                    "该玩家本轮得知的情报（在叙述里自然带出线索；fields 的值会另行告诉他，不要写出来）",
                    dumps(learned),
                ),
                section("公共事件", dumps(public)),
                section(
                    "该玩家自己角色的角色卡文字（转述他们说了什么时只能用这里有的、玩家让说的）",
                    player_text(dumps(self._own_texts(game_id, player_id)), "sheet"),
                ),
                section(
                    "本轮用到的技能和物品的说明（他自己的角色用的；只用来描写它看起来什么样）",
                    player_text(dumps(self._used_texts(game_id, player_id)), "sheet"),
                ),
                section(
                    "景物素材（取自地图，只作氛围，不是事件；不要从这里编出人或事）",
                    "\n".join(self.e.scenery(game_id, player_id)),
                ),
                section("剧本公开部分（氛围、世界观参考）", self._scenario(game_id, kp=False)),
                self._place_names(
                    self._known_names(game_id, player_id) | set(place_names_in(told))
                ),
                section(
                    "出场人物的外观（性别、相貌、人称以此为准）",
                    "\n".join(f"- {k}：{v}" for k, v in looks.items()) or "（无）",
                ),
                section(
                    "称呼（故事账本记下的，谁怎么叫谁；写到他们说话时照这个叫）",
                    self._addresses(game_id, own, {e: k for e, k in labels.items() if k in told})
                    or "（没有记下的）",
                ),
            ]
        )
        n = self.e.game(game_id).settings.narration_chars
        table = NARRATION if n > 0 else NO_NARRATION
        style = STYLE.get(lang, STYLE["en"]) + "\n" + table.get(lang, table["en"]).format(n=n)
        system = templates.render("feedback", language=templates.language_name(lang), style=style)
        return Prompt(system, user)

    def _addresses(self, game_id: str, own: set[str], others: Mapping[str, str]) -> str:
        """玩家自己的角色和这份反馈里出场的人互相怎么称呼。只给称呼：谁心里怎么看谁、是什么关系，这个玩家
        不一定知道。others：实体 id → 这个玩家对他的叫法。"""
        if not own or not others:
            return ""
        mine = sorted(own)
        got = self.e.ledger_calls(game_id, [("query.relations", [x]) for x in mine])
        lines: list[str] = []
        for me, rels in zip(mine, got, strict=True):
            for r in between(_dicts(rels), [me, *others]):
                if r.get("ended"):
                    continue
                for v in _dicts(r.get("views")):
                    who = str(v.get("who"))
                    other = next((x for x in _strs(r.get("people")) if x != who), "")
                    forms = address_text(v.get("address"))
                    if not forms:
                        continue
                    a = others.get(who, "你的角色" if who == me else who)
                    b = others.get(other, "你的角色" if other == me else other)
                    lines.append(f"- {a}称呼{b}：{forms}")
        return "\n".join(lines)

    def _used_texts(self, game_id: str, player_id: str) -> dict[str, str]:
        """他自己的角色本轮用了的技能、物品（物品的用途连同物品本身）的说明：写反馈时照它描写样子。"""
        own = set(self.e.controlled(game_id, player_id))
        r = self.e.round(game_id).no
        used = {
            str(x.payload.get("entry") or "")
            for x in self.e.view_for(game_id, KP)
            if x.type == "entry_used"
            and x.round_no == r
            and x.payload.get("source") in own
            and x.payload.get("area_of") is None
        }

        def rows(x: JsonValue) -> list[dict[str, JsonValue]]:
            return [r for r in x if isinstance(r, dict)] if isinstance(x, list) else []

        texts: dict[str, str] = {}
        for v in self.e.sheets(game_id, player_id):
            groups = v.sheet.get("groups")
            for entries in groups.values() if isinstance(groups, dict) else ():
                for row in rows(entries):
                    name, desc = str(row.get("name") or ""), str(row.get("description") or "")
                    if name in used:
                        texts[name] = desc
                    for u in rows(row.get("uses")):
                        full = f"{name}{USE_SEP}{u.get('name') or ''}"
                        if full in used:
                            both = [desc, str(u.get("description") or "")]
                            texts[full] = "\n".join(x for x in both if x)
        return {k: v for k, v in texts.items() if v}

    def _own_texts(self, game_id: str, player_id: str) -> dict[str, dict[str, str]]:
        """他自己各角色卡上的名字和文字字段（来历、外观之类；不含数值和技能代码）。

        按代号列出，但卡上的名字（哪怕对别人保密）也给：他自己的角色彼此知道，
        少了它，写反馈的模型只知道代号，会把“互相介绍”写成没说出名字。
        """
        out: dict[str, dict[str, str]] = {}
        for v in self.e.sheets(game_id, player_id):
            fields = v.sheet.get("fields")
            texts = (
                {k: x for k, x in fields.items() if isinstance(x, str) and x.strip()}
                if isinstance(fields, dict)
                else {}
            )
            name = v.sheet.get("name")
            if isinstance(name, str) and name.strip():
                texts = {"name": name, **texts}
            out[v.label or (name if isinstance(name, str) else v.entity_id)] = texts
        return out

    def broadcast(self, game_id: str, adj: Adjudication) -> Prompt:
        lang = self.language(game_id)
        unknown = UNKNOWN.get(lang, UNKNOWN["en"])
        public_history = self.e.view_for(game_id, "public")
        user = "\n".join(
            [
                section(
                    "公开历史",
                    render_events(public_history, self.names(game_id), self.cfg.history_events),
                ),
                section(
                    "本轮公共事件",
                    dumps([replace_entity_tokens(x, {}, unknown) for x in adj.public_events]),
                ),
                self._place_names(
                    {p.name for p in self.e.places(game_id).values() if p.public}
                    | set(place_names_in(dumps(list(adj.public_events))))
                ),
            ]
        )
        return Prompt(templates.render("broadcast", language=templates.language_name(lang)), user)

    def scenario_body(self, game_id: str) -> str:
        return split_front_matter(self.e.game(game_id).scenario_public)[1]

    # ---------------- 加固 ----------------

    def leak(self, game_id: str, player_id: str, adj: Adjudication, text: str) -> Prompt:
        """泄密检查：这份反馈、允许的内容、不该让他知道的内容（别人的部分和剧本的 KP 专属部分）。"""
        allowed = self.feedback(game_id, player_id, adj).user
        others = {
            "outcomes": [
                o.model_dump(mode="json") for o in adj.outcomes if o.player_id != player_id
            ],
            "encounters": [
                {k: v for k, v in enc.observed_by.items() if k != player_id}
                for enc in adj.encounters
            ],
        }
        g = self.e.game(game_id)
        user = "\n".join(
            [
                section("要检查的反馈", text),
                section("允许的内容", allowed),
                section("不该让他知道的内容：本轮裁定里别人的部分", dumps(others)),
                section("不该让他知道的内容：剧本的 KP 专属部分", g.scenario_kp),
            ]
        )
        return Prompt(templates.render("leak_check"), user)

    def npc_talk(self, game_id: str, talk_id: str) -> Prompt:
        """对话模式里扮演 NPC：剧本、这个 NPC 的角色卡和位置、对方的外观、对话原文。"""
        t = self.e.talk(game_id, talk_id)
        state = self.e.world_state(game_id)
        ents = state.get("entities")
        npc = ents.get(t.b_entity) if isinstance(ents, dict) else None
        names = self.names(game_id)
        appearance = self.e.appearance_of(game_id, t.a_entity)
        lines = [
            f"{'NPC' if m.speaker == t.b_entity else '对方'}: "
            + (
                m.text
                if m.speaker == t.b_entity
                else player_text(m.text, names.get(t.a_player, "?"))
            )
            for m in t.messages
        ]
        user = "\n".join(
            [
                section("剧本（全部）", self._scenario(game_id, kp=True)),
                section("KP 长期备忘", str(state.get("kp_notes", ""))),
                section(f"你扮演的 NPC（实体 {t.b_entity}）", dumps(npc)),
                section(
                    "这个 NPC 自己知道的（引擎按实际发生过的事算的：现在几点、他见过的人、他之前和人说过的话）",
                    dumps(self.e.npc_knowledge(game_id, t.b_entity, except_talk=t.id)),
                ),
                section(
                    "对方的外观（NPC 只知道这些）",
                    player_text(appearance or "（没有描述）", "sheet"),
                ),
                section(
                    "这个 NPC 和对方的关系（故事账本记下的；态度和称呼照这个）",
                    self._relation(game_id, t.b_entity, t.a_entity) or "（还没有记下的关系）",
                ),
                # NPC 知道剧本里的一切，说出口的名字对方就知道了；已经知道的单独列出
                self._place_names({p.name for p in self.e.places(game_id).values()}),
                section(
                    "对方已经知道的地点名字",
                    "、".join(sorted(self._known_names(game_id, t.a_player))) or "（无）",
                ),
                section("对话原文（最近的在后）", "\n".join(lines) or "（对方刚发起对话）"),
            ]
        )
        return Prompt(self._system(game_id, "npc_talk"), user)

    def _relation(self, game_id: str, npc: str, other: str) -> str:
        """NPC 和对方的关系。对方用“对方”称：NPC 不一定知道他的真名。"""
        r = self.e.ledger_call(game_id, "query.relation", [npc, other])
        if not isinstance(r, dict):
            return ""
        return relation_line(r, lambda x: "这个 NPC" if x == npc else "对方")

    def summary(self, game_id: str, adj: Adjudication) -> Prompt:
        lang = templates.language_name(self.language(game_id))
        user = "\n".join(
            [
                section("上一版摘要", self.e.latest_summary(game_id)),
                section("本轮裁定", dumps(adj.model_dump(mode="json"))),
            ]
        )
        return Prompt(templates.render("summary", language=lang), user)


def _bare(v: JsonValue) -> JsonValue:
    """去掉空值（None、空串、空列表、空对象），给 KP 看的内容省 token。"""
    if isinstance(v, dict):
        out = {k: _bare(x) for k, x in v.items()}
        return {k: x for k, x in out.items() if x not in (None, "", [], {})}
    if isinstance(v, list):
        return [_bare(x) for x in v]
    return v


def map_row_text(r: Mapping[str, JsonValue]) -> str:
    """看地图的一行，写成紧凑的一行字：id | 名字（剧情里起的名字）| 种类 类型 | 面积 高度 | 方向 距离。"""
    name = str(r.get("name") or "")
    if r.get("place"):
        name += f"（{r['place']}）"
    name = name or "-"
    what = " ".join(str(x) for x in (r.get("kind"), r.get("type")) if x)
    size = " ".join(
        f"{v:.0f}{unit}"
        for v, unit in ((r.get("area"), "m²"), (r.get("height"), "m高"))
        if isinstance(v, int | float) and v
    )
    d = r.get("distance")
    where = f"{r.get('bearing') or ''} {d:.0f}m".strip() if isinstance(d, int | float) else ""
    return " | ".join([str(r.get("id")), name, what, size or "-", where or "-"])


def _compact_query(payload: Mapping[str, JsonValue]) -> JsonValue:
    """空间查询的记录给 KP 看：去掉空值；看地图的结果一行一个地物（不重复写字段名）。"""
    out = cast(dict[str, JsonValue], _bare(dict(payload)))
    res = out.get("result")
    if isinstance(res, dict) and isinstance(res.get("rows"), list):
        rows = cast(list[JsonValue], res["rows"])
        # query_id、kind 上面的 query 里有了
        brief: dict[str, JsonValue] = {
            k: v for k, v in res.items() if k not in ("query_id", "kind")
        }
        brief["rows"] = [
            map_row_text(cast(dict[str, JsonValue], x)) for x in rows if isinstance(x, dict)
        ]
        if res.get("total") != len(rows):
            brief["more"] = f"共 {res.get('total')} 个，只列了前 {len(rows)} 个"
        out["result"] = brief
    return out


def _ledger_event(ev: Mapping[str, JsonValue], names: Mapping[str, str]) -> str:
    def who(v: JsonValue) -> str:
        return (
            "、".join(names.get(x, x) for x in v if isinstance(x, str))
            if isinstance(v, list)
            else ""
        )

    at = ev.get("at")
    when = at.get("from") if isinstance(at, dict) else at
    bits = [
        f"{label}：{who(ev.get(k))}"
        for label, k in (("在场", "actors"), ("受影响", "affected"), ("地点", "places"))
        if who(ev.get(k))
    ]
    causes = ev.get("causes")
    if isinstance(causes, list) and causes:
        bits.append("起因：" + "、".join(str(c) for c in causes))
    known = ev.get("knownTo", "public")
    bits.append("谁知道：" + ("所有人" if known == "public" else who(known) or "只有主持人"))
    account = ev.get("account")
    body = (
        f"{ev.get('title')}：{account}"
        if account and account != ev.get("title")
        else str(ev.get("title"))
    )
    return f"- 第 {when} 秒 [{ev.get('id')}] {body}（{'；'.join(bits)}）"


def _dicts(v: JsonValue) -> list[dict[str, JsonValue]]:
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def _strs(v: JsonValue) -> list[str]:
    if isinstance(v, str):
        return [v]
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []


def _due(c: Mapping[str, JsonValue], end: int) -> bool:
    """到时候了（最早的时刻不晚于本轮结束），且去做的人都知道起因。"""
    comes = c.get("comes")
    return isinstance(comes, int | float) and comes <= end and not _strs(c.get("unaware"))


def _consequence_line(
    c: Mapping[str, JsonValue], names: Mapping[str, str], titles: Mapping[str, str]
) -> str:
    def who(v: JsonValue) -> str:
        return "、".join(f"{names.get(x, x)}（{x}）" for x in _strs(v))

    bits = [
        "起因：" + "、".join(f"[{x}] {titles.get(x, '')}".strip() for x in _strs(c.get("because")))
    ]
    bits.append("去做的：" + (who(c.get("by")) or "没有人，会自己发生"))
    if who(c.get("to")):
        bits.append("落到：" + who(c.get("to")))
    if who(c.get("informs")):
        bits.append("发生时会得知起因的：" + who(c.get("informs")))
    bits.append(f"第 {c.get('comes')} 秒起")
    if c.get("lapses") is not None:
        bits.append(f"过了第 {c.get('lapses')} 秒就不会再发生")
    if c.get("hostile"):
        bits.append("带敌意")
    return f"- [{c.get('id')}] {c.get('what')}（{'；'.join(bits)}）"


_USE = {"always": "总是", "usually": "通常", "sometimes": "有时"}


def between(
    rels: Sequence[Mapping[str, JsonValue]], people: Iterable[str]
) -> list[Mapping[str, JsonValue]]:
    """两个人都在 people 里的关系，每对一条。"""
    keep = set(people)
    out: dict[tuple[str, ...], Mapping[str, JsonValue]] = {}
    for r in rels:
        pair = _strs(r.get("people"))
        if len(pair) == 2 and set(pair) <= keep:
            out.setdefault(tuple(sorted(pair)), r)
    return list(out.values())


def address_text(forms: JsonValue) -> str:
    """称呼：「师父」（通常）、「老东西」（有时，生气时）。"""
    bits: list[str] = []
    for f in _dicts(forms):
        how = _USE.get(str(f.get("use")), str(f.get("use")))
        when = f.get("when")
        bits.append(f"「{f.get('term')}」（{how}{'，' + str(when) if when else ''}）")
    return "、".join(bits)


def relation_line(r: Mapping[str, JsonValue], name: Callable[[str], str]) -> str:
    """一对人的关系（KP 一侧看的，全部写出来）。"""
    pair = _strs(r.get("people"))
    bits = [f"{'和'.join(name(x) for x in pair)}：{r.get('bond') or '（没写是什么关系）'}"]
    for v in _dicts(r.get("views")):
        who = name(str(v.get("who")))
        if v.get("sees"):
            bits.append(f"{who}眼中的对方：{v.get('sees')}")
        if address_text(v.get("address")):
            bits.append(f"{who}称呼对方：{address_text(v.get('address'))}")
    if r.get("together"):
        bits.append(f"在一起时：{r.get('together')}")
    if r.get("since") is not None:
        bits.append(f"第 {r.get('since')} 秒起")
    if r.get("ended"):
        bits.append("这段关系已经结束")
    return "- " + "；".join(bits)
