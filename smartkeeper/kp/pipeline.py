"""KP：几种互相独立、各自只拿最小必要上下文的 LLM 调用，以及回合裁定管线。

LLM 不直接改状态：它的输出是 JSON，先在本地解析校验，再交给 engine 应用。
"""

from __future__ import annotations

import contextlib
import json
import re
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor

from pydantic import BaseModel, JsonValue

from smartkeeper.contracts import KP as KP_ACTOR
from smartkeeper.contracts import (
    ActionItem,
    Adjudication,
    ChronicleError,
    ClaimRef,
    EntryNote,
    Event,
    IllegalState,
    Intent,
    LedgerEntry,
    LLMCallLog,
    LLMClient,
    LLMError,
    LLMResult,
    Location,
    Message,
    NotFound,
    Opening,
    Problem,
    Round,
    SheetNote,
    SmartKeeperError,
    TargetRef,
    ValidationFailed,
)
from smartkeeper.engine import MAX_TEXT, Engine
from smartkeeper.kp import recorder, setting
from smartkeeper.kp.config import KPConfig
from smartkeeper.kp.context import Contexts, Prompt
from smartkeeper.kp.render import entity_tokens
from smartkeeper.kp.schemas import (
    AnnotateOut,
    ClaimCheckOut,
    ConsequenceReviewOut,
    HandleOut,
    InstantOut,
    IntentOut,
    LeakOut,
    NpcTalkOut,
    OpeningOut,
    OutputError,
    PlanOut,
    ReviewOut,
    parse,
    repair_adjudication,
    unescape_newlines,
)

SEARCH_PURPOSES = {"review_character", "opening", "chat", "plan", "adjudicate"}
RETRY_NOTE = "上一次的输出有错误，整份作废：\n{errors}\n请修正后重新输出完整的结果，格式要求不变。"

type RoundHook = Callable[[str, int], None]

# 反馈里出现实体 ID 或未替换的实体记号，一定是泄密（玩家永远不该看到实体 ID）
_RAW_ID = re.compile(r"\{\{[A-Za-z0-9_\-]+\}\}|\b(?:ent|npc)_[A-Za-z0-9_]+\b")


# 内核 touch 的说明里“这个 id 不在给的清单上”的那种（多半是照名字自己编的 id）
_NOT_OFFERED = re.compile(r'^"(.+)" is not an entry that was offered')
_TOUCH_AGAIN = (
    "These ids are in none of the lists: {ids}. An id is the first field of an entry's line, copied as it "
    "stands. Answer again in the same SHAPE with only the entries you meant by them, each under its id from "
    "the lists; empty lists if there is none."
)
_TOUCH_AGAIN_TOKENS = 600  # 问编的 id 指的是哪条：答得很短（和叙事内核自己的宿主一样）
_EXHAUSTED_WIDER = 4  # 叙事内核的请求在上限里只想没答：上限放宽几倍再问一次


def _problems_text(err: SmartKeeperError) -> str:
    lines = [f"- {err.code} {err.params or ''}".rstrip()]
    lines += [f"- {p.code} at {p.path} {p.params or ''}".rstrip() for p in err.problems[:30]]
    return "\n".join(lines)


# 这一局（id）的一类调用（judge：开场、检定规划、回合裁定；否则其余调用）用哪个实现和模型
type Models = Callable[[str, bool], tuple[LLMClient, str]]


def fixed_models(
    judge: LLMClient, judge_model: str, writer: LLMClient, writer_model: str
) -> Models:
    """每局都用同一套（测试和命令行工具用）。"""
    return lambda _game_id, is_judge: (judge, judge_model) if is_judge else (writer, writer_model)


def _check_purpose(step: dict[str, JsonValue]) -> str:
    """核对请求的用途（记录里分得开）：内核两种核对的 task 一样，按回答的形状分。"""
    props = _obj(step.get("schema")).get("properties")
    return "setting_meant" if isinstance(props, dict) and "meant" in props else "setting_holder"


class KP:
    def __init__(
        self,
        engine: Engine,
        models: Models,
        config: KPConfig,
        *,
        call_log: LLMCallLog | None = None,
        on_published: RoundHook | None = None,
        on_review: RoundHook | None = None,
        syntax_reference: Callable[[str], str] | None = None,
        schedule: Callable[[float, Callable[[], None]], None] | None = None,
    ) -> None:
        """models：这一局的这一类调用用哪个实现和模型（每局可以选不同的一套）。
        syntax_reference：语言 -> 规则书代码的语法手册（审核角色卡时给 KP，好看懂玩家写的代码）。
        on_review：回合出错（KP 重试用尽）时通知一声，只是告知，引擎自己会接着重试。
        schedule：过多少秒以后执行一件事（自动重试用；测试里换成立刻执行或记下来）。"""
        self.engine = engine
        self.models = models
        self.cfg = config
        self.ctx = Contexts(engine, config, syntax_reference, self._touch_many)
        self._log = call_log
        self._on_published = on_published
        self._on_review = on_review
        self._schedule = schedule or _later
        self._failures: dict[str, int] = {}  # 每一局连续出错的次数（发布了就清零）
        self._locks: dict[str, threading.Lock] = {}
        self._ledger_locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()
        # 正在读和读过的 touch（局, 文字的摘要）：同一段文字同时只发一次请求
        self._touching: dict[tuple[str, str], Future[setting.Touch | None]] = {}

    # ================= 调用的公共部分 =================

    def _lock(self, game_id: str) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(game_id, threading.Lock())

    def _ledger_lock(self, game_id: str) -> threading.Lock:
        """记账和推后果一次只跑一份（两回合接连发布时，后一份等前一份记完再看还剩哪些回合）。"""
        with self._locks_guard:
            return self._ledger_locks.setdefault(game_id, threading.Lock())

    def _client(self, game_id: str, judge: bool) -> tuple[LLMClient, str]:
        return self.models(game_id, judge)

    def _allow_search(self, game_id: str, purpose: str, client: LLMClient) -> bool:
        return (
            purpose in SEARCH_PURPOSES
            and self.engine.game(game_id).settings.web_search
            and client.supports_search
        )

    def _call(
        self,
        purpose: str,
        game_id: str,
        prompt: Prompt,
        messages: list[Message],
        judge: bool,
        max_tokens: int | None = None,
        quick: bool = False,
    ) -> LLMResult:
        client, model = self._client(game_id, judge)
        return client.complete(
            purpose=purpose,
            model=model,
            system=prompt.system,
            messages=messages,
            allow_search=self._allow_search(game_id, purpose, client),
            game_id=game_id,
            max_tokens=max_tokens,
            quick=quick,
        )

    def _mark(self, res: LLMResult, ok: bool) -> None:
        if self._log is not None and res.call_id is not None:
            self._log.mark(res.call_id, ok)

    def _text(self, purpose: str, game_id: str, prompt: Prompt, judge: bool = False) -> str:
        res = self._call(
            purpose, game_id, prompt, [{"role": "user", "content": prompt.user}], judge
        )
        text = str(unescape_newlines(res.text.strip()))
        self._mark(res, bool(text))
        if not text:
            raise LLMError("llm.empty_reply", purpose)
        return text[:MAX_TEXT]

    def _structured[T: BaseModel, R](
        self,
        purpose: str,
        game_id: str,
        prompt: Prompt,
        model: type[T],
        apply: Callable[[T], R],
        judge: bool,
        repair: Callable[[object], object] | None = None,
        lint: Callable[[T], list[Problem]] | None = None,
        lint_rounds: int = 1,
    ) -> R:
        """解析成 model 并交给 apply（通常是 engine 的写入）。解析或校验失败带着错误重试，最多 max_retries 次。

        lint 是只提醒不拦的检查：有问题时让模型改（不占重试次数），最多提醒 lint_rounds 次，之后不管还有没有都收下；
        改出来的不合格、重试又用尽了，就用最后一次提醒之前的那份。"""
        messages: list[Message] = [{"role": "user", "content": prompt.user}]
        last: Exception | None = None
        fallback: T | None = None
        reminded = 0
        attempts = 0
        while attempts <= self.cfg.max_retries:
            res = self._call(purpose, game_id, prompt, messages, judge)
            try:
                out = parse(model, res.text, repair)
                hints = lint(out) if lint is not None and reminded < lint_rounds else []
                if hints:
                    fallback = out
                    reminded += 1
                    errors = _problems_text(ValidationFailed("reminders", hints))
                else:
                    attempts += 1
                    result = apply(out)
                    self._mark(res, True)
                    return result
            except OutputError as e:
                attempts += 1
                errors = str(e)
                last = e
            except ValidationFailed as e:
                attempts += 1
                errors = _problems_text(e)
                last = e
            self._mark(res, False)
            messages = [
                *messages,
                {"role": "assistant", "content": res.text or "（空）"},
                {"role": "user", "content": RETRY_NOTE.format(errors=errors)},
            ]
        if fallback is not None:
            return apply(fallback)
        assert last is not None
        raise last

    # ================= 建角与开场 =================

    def review_character(self, player_id: str) -> ReviewOut:
        """建角审核：通过，或给出修改意见。只看描述性内容，不评判强弱。"""
        game_id = self.engine.player(player_id).game_id

        def apply(out: ReviewOut) -> ReviewOut:
            if out.approved:
                self.engine.approve_character(player_id, out.comments)
            else:
                self.engine.reject_character(player_id, out.comments or "-")
            return out

        try:
            out = self._structured(
                "review_character",
                game_id,
                self.ctx.review(player_id),
                ReviewOut,
                apply,
                judge=False,
            )
        except (LLMError, OutputError, ValidationFailed):
            # 审核写不出来（模型出错）：过一会儿自动再审几次；还不行就停下，管理员看日志后在管理台重新审核
            key = f"review:{player_id}"
            n = self._failures.get(key, 0)
            self._failures[key] = n + 1
            if n < len(RETRY_DELAYS):
                self._schedule(RETRY_DELAYS[n], lambda: self._review_again(player_id))
            raise
        self._failures.pop(f"review:{player_id}", None)
        if out.approved:
            with contextlib.suppress(LLMError, OutputError, SmartKeeperError):
                self.annotate_character(player_id)
        return out

    def annotate_character(self, player_id: str) -> None:
        """给通过了的卡补上标注（由 KP 裁定的部分、别名、设定归属），只填作者没写的栏。单独一次便宜的调用；
        出错就不标（下一回合发布后再补）。"""
        game_id = self.engine.player(player_id).game_id
        if not self.engine.annotation_needed(player_id):
            return

        def apply(out: AnnotateOut) -> None:
            notes = [
                SheetNote(
                    index=s.index,
                    setting=tuple(s.setting),
                    entries=tuple(
                        EntryNote(
                            group=x.group,
                            entry=x.entry,
                            kp_part=x.kp_part,
                            aliases=tuple(x.aliases),
                            setting=tuple(x.setting),
                        )
                        for x in s.entries
                    ),
                )
                for s in out.sheets
            ]
            self.engine.annotate_character(player_id, notes)

        self._structured(
            "annotate_character",
            game_id,
            self.ctx.annotate(player_id),
            AnnotateOut,
            apply,
            judge=False,
        )

    def _annotate_pending(self, game_id: str) -> None:
        """通过了还没标注的卡（改用标注以前通过的、或者标注出错了的）补上。"""
        for p in self.engine.players(game_id):
            with contextlib.suppress(LLMError, OutputError, SmartKeeperError):
                self.annotate_character(p.id)

    def _review_again(self, player_id: str) -> None:
        """自动重审：还在等审核（没有撤回、没有重新提交过）才审。"""
        if self.engine.character_status(player_id) != "submitted":
            return
        with contextlib.suppress(LLMError, OutputError, SmartKeeperError):
            self.review_character(player_id)

    def open_game(self, game_id: str) -> Round:
        """开场：广播起始剧情、私发开场信息、给出剧本没有指定的初始位置，开启第 1 轮。"""
        prompt, need = self.ctx.opening(game_id)

        def apply(out: OpeningOut) -> Round:
            declared = [*self.engine.scenario_places(game_id), *out.places]
            positions = {
                k: self.engine.resolve_place(game_id, v, declared)
                for k, v in out.positions.items()
                if k in need
            }
            opening = Opening(
                broadcast=out.broadcast,
                messages=out.messages,
                places=tuple(out.places),
                public_intel=tuple(out.public_intel),
                positions=positions,
            )
            return self.engine.start_game(game_id, opening)

        r = self._structured("opening", game_id, prompt, OpeningOut, apply, judge=True)
        self.name_pending_handles(game_id)
        return r

    # ================= 代号 =================

    def name_handle(self, game_id: str, player_id: str, entity_id: str) -> str:
        """外观代号：只依据对方的外观描述。"""

        def apply(out: HandleOut) -> str:
            return self.engine.set_handle_label(player_id, entity_id, out.label).label

        prompt = self.ctx.name_handle(game_id, player_id, entity_id)
        return self._structured("name_handle", game_id, prompt, HandleOut, apply, judge=False)

    def name_pending_handles(self, game_id: str) -> None:
        for player_id, entity_id in self.engine.unnamed_handles(game_id):
            try:
                self.name_handle(game_id, player_id, entity_id)
            except (LLMError, OutputError, ValidationFailed):
                continue  # 命名失败就保留临时代号 #n，下次再试

    # ================= 行动期 =================

    def answer_chat(self, player_id: str) -> str:
        """澄清对话：只读。它的输出只有一段回复文字，没有任何途径改变世界。"""
        game_id = self.engine.player(player_id).game_id
        reply = self._text("chat", game_id, self.ctx.chat(player_id))
        self.engine.post_kp_chat(player_id, reply, from_kp=True)
        return reply

    def instant_action(self, player_id: str, text: str, intent: Intent) -> Event:
        """当场出结果（引擎已经核对过能当场出）：KP 写给玩家的结果和他自己角色的变化，引擎校验后写入。"""
        game_id = self.engine.player(player_id).game_id

        def apply(out: InstantOut) -> Event:
            return self.engine.apply_instant_result(
                game_id, player_id, intent, out.result, out.state_patch, text
            )

        prompt = self.ctx.instant(player_id, text, intent)
        return self._structured("instant", game_id, prompt, InstantOut, apply, judge=True)

    def parse_intent(self, player_id: str, text: str, fixed: Intent | None = None) -> Intent:
        """意图解析：不写入。玩家确认后才由调用方调用 engine.declare_action。

        fixed：玩家在界面上已经点好的行动（不经过 KP）。这时只解析文字补充的部分，和点好的合在一起；
        文字和点好的行动矛盾时 conflict 写原因（不能提交）。"""
        game_id = self.engine.player(player_id).game_id
        prompt, refs = self.ctx.intent(player_id, text, fixed)
        own = set(self.engine.controlled(game_id, player_id))
        m = self.engine.map_data(game_id)

        def convert(out: IntentOut) -> Intent:
            unresolved = list(out.unresolved)
            items: list[ActionItem] = []
            base = list(fixed.items) if fixed else []
            # 解析出的第几条（从 1 数）在合起来的行动里是第几条（从 0 数）；对应不上执行者被丢掉的没有
            slot: dict[str, int] = {f"F{n}": n - 1 for n in range(1, len(base) + 1)}
            for i, it in enumerate(out.items, start=1):
                actor = refs.get(it.actor)
                if actor is None or actor not in own:
                    if len(own) == 1:
                        actor = next(iter(own))
                    else:
                        unresolved.append(it.actor)
                        continue
                targets: list[TargetRef] = []
                for t in it.targets:
                    if t.ref is not None:
                        if t.ref in refs:
                            targets.append(TargetRef(kind="entity", id=refs[t.ref]))
                        else:
                            unresolved.append(t.ref)
                    elif t.feature is not None:
                        if m.feature(t.feature) is not None:
                            targets.append(TargetRef(kind="feature", id=t.feature))
                        else:
                            unresolved.append(t.feature)
                    elif t.point is not None:
                        targets.append(TargetRef(kind="point", point=t.point))
                dest: Location | None = None
                if it.destination is not None:
                    d = it.destination
                    if d.point is not None and d.land:
                        dest = self.engine.ground_below(game_id, d.point.x, d.point.y)
                    elif d.point is not None:
                        dest = Location(pos=d.point)
                    elif d.feature is not None:
                        try:
                            dest = self.engine.feature_location(game_id, d.feature, d.z)
                        except (NotFound, ValidationFailed):
                            unresolved.append(d.feature)
                items.append(
                    ActionItem(
                        actor=actor,
                        verb=it.verb,
                        targets=tuple(targets),
                        destination=dest,
                        detail=it.detail,
                        # 用了技能：耗时至少是施放时间（引擎算）
                        act_seconds=max(
                            it.seconds,
                            self.engine.cast_seconds(game_id, actor, it.entry) if it.entry else 0,
                        ),
                        entry=it.entry,
                        when=it.when,
                    )
                )
                slot[str(i)] = len(base) + len(items) - 1
            merged = [*base, *items]
            # 先后：后做的那条记下要等哪几条（编号对不上的不算，绕成圈的由引擎排的时候丢掉）
            for first, then in out.sequence:
                a, b = slot.get(str(first).strip()), slot.get(str(then).strip())
                if a is None or b is None or a == b or a in merged[b].after:
                    continue
                merged[b] = merged[b].model_copy(update={"after": (*merged[b].after, a)})
            claims = tuple(
                ClaimRef(
                    text=c.text,
                    entities=tuple(refs[r] for r in c.refs if r in refs),
                    features=tuple(f for f in c.features if m.feature(f) is not None),
                )
                for c in out.claims
            )
            return Intent(
                items=tuple(merged),
                claims=claims,
                unresolved=tuple(dict.fromkeys(unresolved)),
                conflict=out.conflict.strip(),
                instant=out.instant,
            )

        return self._structured("parse_intent", game_id, prompt, IntentOut, convert, judge=False)

    def npc_reply(
        self, game_id: str, talk_id: str, wait: Callable[[str], None] | None = None
    ) -> str:
        """对话模式里替 NPC 回一句；KP 也可以让 NPC 结束对话。wait 在写入前调用（模拟打字的延迟）。"""
        out = self._structured(
            "npc_talk",
            game_id,
            self.ctx.npc_talk(game_id, talk_id),
            NpcTalkOut,
            lambda o: o,
            judge=False,
        )
        if wait is not None:
            wait(out.text)
        with contextlib.suppress(IllegalState):  # 等待期间对方已经结束了对话
            self.engine.say(game_id, talk_id, KP_ACTOR, out.text)
            if out.end:
                self.engine.end_talk(game_id, talk_id, KP_ACTOR)
        return out.text

    def on_action(self, game_id: str) -> bool:
        """有人提交行动后调用：全员都已确认行动就自动结算。返回是否开始了结算。"""
        with self._lock(game_id):
            if not self.engine.ready_to_close(game_id):
                return False
            self.engine.close_round(game_id)
        self.run_round(game_id)
        return True

    def on_reaction(self, game_id: str) -> None:
        """有人交了应对之后调用：本轮没有在等的应对了，就接着裁定（不重新规划）。"""
        if not self.engine.pending_reactions(game_id):
            self.run_round(game_id)

    def force_close(self, game_id: str) -> None:
        """管理员强制结算（维护：有玩家一直不来、要让这一局往下走时）：没交行动的玩家本轮视为没有行动。"""
        with self._lock(game_id):
            self.engine.close_round(game_id, forced=True)
        self.run_round(game_id)

    # ================= 回合裁定管线 =================

    def run_round(self, game_id: str) -> None:
        """声明核对 → 检定与查询规划 → 掷骰与空间查询 → 裁定 → 各反馈 → 泄密检查 → 发布。

        接口不依赖“一次调用处理全体玩家”：以后可以在这里按互不影响的区域分组多次裁定，
        engine 和裁定 JSON 的结构不变。
        """
        with self._lock(game_id):
            if self.engine.round(game_id).status != "adjudicating":
                return
            try:
                # 规划做完了（例如在等应对、或者等完了接着来）就不再重新规划
                if not self.engine.plan_done(game_id):
                    steps = self._minds_steps(game_id)
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        thinking = pool.submit(self._think, game_id, steps)
                        touching = pool.submit(self._touch_ahead, game_id)
                        self._check_claims(game_id)
                        self._run_plan(game_id)
                        thought = thinking.result()
                        touching.result()
                    if thought:
                        self.engine.record_minds(game_id, thought)
                    self.engine.mark_plan_done(game_id)
                if self.engine.pending_reactions(game_id):
                    return  # 有人被攻击、还没选怎么应对：等他交了再接着裁定（没有时限）
                read_before = self._setting_before(game_id)
                adj = self._adjudicate(game_id)
                if adj is not None and read_before is not None:
                    self._record_setting(game_id, adj, *read_before)
            except (LLMError, OutputError, SmartKeeperError) as e:
                self._fail(game_id, e)
                self._retry_later(game_id)
                return
            if adj is None:
                self._retry_later(game_id)
                return
            ok = self._write_outputs(game_id, adj)
            round_no = self.engine.round(game_id).no
            if ok:
                self.engine.publish_round(game_id)
        if ok:
            self._failures.pop(game_id, None)
            self.after_publish(game_id, round_no, adj)
        else:
            self._retry_later(game_id)
        self.name_pending_handles(game_id)

    # ================= 出错时自动重试 =================

    def _retry_later(self, game_id: str) -> None:
        """这一轮出错了（调模型失败、输出用不了、裁定重试用尽、反馈写不出来）：过一会儿自动重试，
        一共几次；还不行就停下（游戏照样等着，不需要游戏里的谁做什么），通知管理员看日志，
        修好代码后重启服务或在管理台点“重跑”就接着跑。"""
        n = self._failures.get(game_id, 0)
        self._failures[game_id] = n + 1
        if n < len(RETRY_DELAYS):
            self._schedule(RETRY_DELAYS[n], lambda: self.retry(game_id))
        else:
            self._hook(self._on_review, game_id, self.engine.round(game_id).no)

    def resume(self, game_id: str) -> None:
        """管理员修好代码后让停下的一轮接着跑：重新给几次自动重试，马上试一次。"""
        self._failures.pop(game_id, None)
        self.retry(game_id)

    def retry(self, game_id: str) -> None:
        """重试出错停下的一轮：裁定已经有了（只是反馈没写出来）就只重写反馈再发布；
        裁定都没有就整轮重跑。"""
        try:
            r = self.engine.round(game_id)
        except SmartKeeperError:
            return
        if r.status != "review":
            self._failures.pop(game_id, None)
            return
        raw = (r.draft or {}).get("adjudication")
        if raw is None:
            self.rerun(game_id)
            return
        adj = Adjudication.model_validate(raw)
        with self._lock(game_id):
            ok = self._write_outputs(game_id, adj)
            if ok:
                self.engine.publish_round(game_id)
        if ok:
            self._failures.pop(game_id, None)
            self.after_publish(game_id, r.no, adj)
            self.name_pending_handles(game_id)
        else:
            self._retry_later(game_id)

    def after_publish(self, game_id: str, round_no: int, adj: Adjudication | None = None) -> None:
        """发布之后：记账员把这一回合（和前面没记上的）记进故事账本，后果推演从新记下的事推出后果，
        更新滚动摘要，通知（webhook）。先通知（记账和推后果要一两分钟，不让玩家等）。失败都不影响游戏：没做的
        下一回合发布后补上。"""
        self._hook(self._on_published, game_id, round_no)
        self._annotate_pending(game_id)
        if adj is not None and self.cfg.rolling_summary:
            with contextlib.suppress(LLMError, SmartKeeperError):
                text = self._text("summary", game_id, self.ctx.summary(game_id, adj))
                self.engine.record_summary(game_id, round_no, text)
        if self.cfg.ledger:
            with (
                self._ledger_lock(game_id),
                contextlib.suppress(LLMError, SmartKeeperError, ChronicleError),
            ):
                self.record_ledger(game_id)

    def unrecorded_rounds(self, game_id: str) -> list[int]:
        """该记账的回合：最近记过的那一回合之后发布了的。一回合都没记过时，从旧裁定里最后一份记事条目（改用记账员
        以前的回合才有，已经转进账本）之后起。"""
        e = self.engine
        done = e.ledger_rounds(game_id)
        published = [r.no for r in e.rounds(game_id) if r.status == "published"]
        if done:
            start = max(done) + 1
        else:
            legacy = [
                x.round_no
                for x in e.view_for(game_id, KP_ACTOR)
                if x.type == "adjudication"
                and _obj(x.payload.get("adjudication")).get("memory_entries")
            ]
            start = max(legacy, default=0) + 1
        return [n for n in published if n >= start]

    def record_ledger(self, game_id: str) -> None:
        """记账，再对记过账、还没推过后果的回合推后果（按回合先后）。

        每回合有两次机会：发布后一次，下一回合发布后补一次；补也失败的就记成空的跳过，不挡后面的回合
        （账本的时间只能往前走，后面的回合记上以后它就再也补不进去了）。"""
        e = self.engine
        latest = max((r.no for r in e.rounds(game_id) if r.status == "published"), default=0)
        for no in self.unrecorded_rounds(game_id):
            try:
                self._record_round(game_id, no)
            except (LLMError, SmartKeeperError, ChronicleError):
                if no >= latest:
                    raise
                e.record_ledger(game_id, no, [])
        if not self.cfg.foresee:
            return
        records = e.ledger_records(game_id)
        foreseen = {no for no, st, _ in records if st == "foresee"}
        for no, st, entries in records:
            if st != "read" or no in foreseen:
                continue
            events = [str(x["id"]) for x in entries if x.get("type") == "event" and "id" in x]
            try:
                self._foresee_round(game_id, no, events)
            except (LLMError, SmartKeeperError, ChronicleError):
                if no >= latest:
                    raise
                e.record_ledger(game_id, no, [], stage="foresee")

    def _round_text(self, game_id: str, no: int) -> tuple[recorder.RoundText, int] | None:
        """一回合的裁定拼成的分段文字和回合结束的那一秒；这回合没有裁定就是 None。"""
        e = self.engine
        evs = [
            x
            for x in e.view_for(game_id, KP_ACTOR)
            if x.type == "adjudication" and x.round_no == no
        ]
        if not evs:
            return None
        adj = Adjudication.model_validate(evs[-1].payload["adjudication"])
        r = e.round(game_id, no)
        end = r.ended_second if r.ended_second is not None else r.started_second
        controls = {p.id: e.controlled(game_id, p.id) for p in e.players(game_id)}
        return recorder.round_text(adj, e.ledger_names(game_id), controls), end

    def _players(self, game_id: str) -> set[str]:
        e = self.engine
        return {x for p in e.players(game_id) for x in e.controlled(game_id, p.id)}

    def _record_round(self, game_id: str, no: int) -> None:
        got = self._round_text(game_id, no)
        if got is None:
            return
        rt, end = got
        e = self.engine
        if not rt.text:
            e.record_ledger(game_id, no, [])
            return
        step = e.ledger_call(
            game_id,
            "read.prepare",
            [
                {
                    "text": rt.text,
                    "at": end,
                    "idPrefix": f"r{no}",
                    "language": self.ctx.language(game_id),
                }
            ],
        )
        entries = self._kernel_step(game_id, "ledger", "read", step)
        e.record_ledger(game_id, no, recorder.gate(entries, rt, self._players(game_id)))

    def _foresee_round(self, game_id: str, no: int, events: list[str]) -> None:
        """后果推演：从这一回合记下的事推出会引出什么（谁会去做什么、什么会自己发生、什么时候）。"""
        e = self.engine
        got = self._round_text(game_id, no) if events else None
        if got is None:
            e.record_ledger(game_id, no, [], stage="foresee")
            return
        rt, _ = got
        players = self._players(game_id)
        names = e.ledger_names(game_id)
        step = e.ledger_call(
            game_id,
            "foresee.prepare",
            [
                {
                    "events": list[JsonValue](events),
                    "background": self.ctx.foresee_background(game_id, rt.text),
                    "guidance": self.ctx.foresee_guidance(
                        game_id, sorted(names.get(x, x) for x in players)
                    ),
                    "tick": "一秒",
                    "idPrefix": f"c{no}",
                    "language": self.ctx.language(game_id),
                }
            ],
        )
        entries = self._kernel_step(game_id, "foresee", "foresee", step)
        e.record_ledger(game_id, no, recorder.gate_consequences(entries, players), stage="foresee")

    def _setting_before(
        self, game_id: str
    ) -> tuple[dict[str, JsonValue], dict[str, JsonValue] | None] | None:
        """裁定前取设定：(参数, 内核 inPlay 的答案)；规则包没有设定图谱就是 None。"""
        try:
            args = self.ctx.setting_input(game_id)
            return (args, self.ctx.setting_reading(game_id)) if args is not None else None
        except (ChronicleError, SmartKeeperError):
            return None

    def _record_setting(
        self,
        game_id: str,
        adj: Adjudication,
        args: dict[str, JsonValue],
        reading: dict[str, JsonValue] | None,
    ) -> None:
        """记下这回合给了裁定哪些设定，和下一回合还算数的节点（内核 inPlayAfter：裁定又提到的延续的重新算起，
        裁定新提到的下一回合在场）。出错就不记（下一回合从头按文字取）。"""
        e = self.engine
        try:
            controls = {p.id: e.controlled(game_id, p.id) for p in e.players(game_id)}
            text = recorder.round_text(adj, e.ledger_names(game_id), controls).text
            got = e.ledger_call(game_id, "query.named", [{"text": text, "owners": args["owners"]}])
            # 裁定自己牵涉到的设定：写了名字的（名字在这里是别的意思的不算），没写名字的按意思读（下一回合读上一回合的
            # 裁定时用同一份）
            owners = tuple(str(x) for x in _list(args["owners"]))
            read = self._touch_many(game_id, [setting.Said(text, owners)])[0]
            touched, unmeant = read or ([], [])
            named = list(
                dict.fromkeys(
                    [
                        *(
                            str(x.get("node"))
                            for x in (got if isinstance(got, list) else [])
                            if isinstance(x, dict) and str(x.get("node")) not in unmeant
                        ),
                        *(str(_obj(t).get("node")) for t in touched),
                    ]
                )
            )
            base: dict[str, JsonValue] = reading or {
                "nodes": [],
                "named": [],
                "carried": args["carried"],
            }
            after = e.ledger_call(
                game_id,
                "query.inPlayAfter",
                [setting.after_args(base, named, self.cfg.setting_turns)],
            )
            e.record_setting_read(
                game_id,
                e.round(game_id).no,
                setting.given(base),
                list(after) if isinstance(after, list) else [],
            )
        except (ChronicleError, SmartKeeperError):
            return

    def _minds_steps(self, game_id: str) -> list[JsonValue]:
        """NPC 先想再动：这回合要先想一想的 NPC 按场景分组，每组一次叙事内核的 `deliberate`。这里只准备请求
        （读的都是回合开始时的局面，在规划检定改动什么之前）；出错就不想，不挡回合。"""
        if not self.cfg.deliberate:
            return []
        e = self.engine
        try:
            leave = sorted(self._players(game_id))
            steps: list[JsonValue] = []
            for people in self.ctx.npc_groups(game_id):
                text, background = self.ctx.deliberate_input(game_id, people)
                args: dict[str, JsonValue] = {
                    "people": list[JsonValue](people),
                    "text": text,
                    "leave": list[JsonValue](leave),
                    "background": background,
                    "prompt": {
                        "add": [
                            "这是接下来这一回合（几分钟游戏时间）里的打算：打算做的要是他这段时间里真做得到的",
                        ]
                    },
                    "language": self.ctx.language(game_id),
                }
                steps.append(e.ledger_call(game_id, "deliberate.prepare", [args]))
            return steps
        except (ChronicleError, SmartKeeperError):
            return []

    def _think(self, game_id: str, steps: list[JsonValue]) -> list[JsonValue]:
        """调模型想（各组依次），交内核检查，返回盘算。哪一组想不出来就跳过那一组。"""
        out: list[JsonValue] = []
        for step in steps:
            try:
                raw = self._kernel_run(game_id, "deliberate", "deliberate", step).get("minds")
            except (LLMError, OutputError, SmartKeeperError, ChronicleError):
                continue
            out += [x for x in raw if isinstance(x, dict)] if isinstance(raw, list) else []
        return out

    def _touch_ahead(self, game_id: str) -> None:
        """这回合要读的文字一起发出去按意思读（规划检定要用时等它）；读不出来的照名字认，不挡回合。"""
        with contextlib.suppress(LLMError, SmartKeeperError, ChronicleError):
            self.ctx.touch_ahead(game_id)

    def _touch_many(self, game_id: str, said: Sequence[setting.Said]) -> list[setting.Touch | None]:
        """按意思读这几段文字牵涉到的设定（叙事内核 touch）。记下过的直接用；没记下的：长文字切成几段（内核
        prepareAll），所有段一起发、每段守着内核给的输出上限，合起来（acceptAll）；读出来的能力每项再单独问一次
        是不是做这件事的人的（settle）。读完的记下（同一段文字只读一次；个别片段没读出来的那段只按名字认）；一段也没
        读出来的是 None，不记，下次再读。"""
        if not self.cfg.setting_touch or not said:
            return [None] * len(said)
        try:
            have: dict[str, setting.Touch] = dict(self.engine.setting_touches(game_id))
        except SmartKeeperError:
            return [None] * len(said)
        keys = [setting.touch_key(u.text) for u in said]
        todo: dict[str, setting.Said] = {
            k: u for k, u in zip(keys, said, strict=True) if k not in have and u.text.strip()
        }
        # 同一段文字别的调用正在读（例如回合开始时一起发出去的那一份）：等它，不另发请求
        waits: dict[str, Future[setting.Touch | None]] = {}
        mine: dict[str, tuple[setting.Said, Future[setting.Touch | None]]] = {}
        with self._locks_guard:
            for k, u in todo.items():
                f = self._touching.get((game_id, k))
                if f is None:
                    f = Future[setting.Touch | None]()
                    self._touching[(game_id, k)] = f
                    mine[k] = (u, f)
                waits[k] = f
        got: dict[str, setting.Touch | None] = {}
        try:
            got = self._touch(game_id, {k: u for k, (u, _) in mine.items()})
        finally:
            for k, (_, f) in mine.items():
                f.set_result(got.get(k))
                if got.get(k) is None:  # 没读出来：下次再读
                    with self._locks_guard:
                        self._touching.pop((game_id, k), None)
        for k, f in waits.items():
            r = f.result()
            if r is not None:
                have[k] = r
        return [have.get(k) for k in keys]

    def _touch(
        self, game_id: str, units: dict[str, setting.Said]
    ) -> dict[str, setting.Touch | None]:
        """读几段文字（键是文字的摘要）。三步，每步的请求都一起发：各段的各个片段；合起来；核对（能力是不是
        做事的人的、说“不是指它”的名字是不是真的不指它）。"""
        e = self.engine
        out: dict[str, setting.Touch | None] = dict.fromkeys(units)
        steps: dict[str, list[dict[str, JsonValue]]] = {}
        for k, u in units.items():
            with contextlib.suppress(SmartKeeperError, ChronicleError):
                raw = e.ledger_call(
                    game_id, "touch.prepareAll", [{"text": u.text, "owners": list(u.owners)}]
                )
                steps[k] = [_obj(s) for s in _list(raw)]
        jobs = [(k, i) for k, ss in steps.items() for i in range(len(ss)) if ss]
        if not jobs:
            return out
        width = max(1, self.cfg.writer_concurrency)

        def passage(j: tuple[str, int]) -> tuple[str | None, bool]:
            return self._touch_answer(game_id, steps[j[0]][j[1]])

        with ThreadPoolExecutor(max_workers=width) as pool:
            answers = dict(zip(jobs, pool.map(passage, jobs), strict=True))
        readings: dict[str, dict[str, JsonValue]] = {}
        for k, ss in steps.items():
            if not ss:
                continue
            said = [answers[(k, i)] for i in range(len(ss))]
            with contextlib.suppress(SmartKeeperError, ChronicleError):
                res = _obj(
                    e.ledger_call(
                        game_id,
                        "touch.acceptAll",
                        [
                            list[JsonValue](ss),
                            [a for a, _ in said],
                            [{"cut": cut} for _, cut in said],
                        ],
                    )
                )
                if res.get("ok"):
                    readings[k] = res
        checks = [
            (k, i, _obj(c))
            for k, res in readings.items()
            for i, c in enumerate(_list(res.get("checks")))
        ]
        if checks:

            def check(c: tuple[str, int, dict[str, JsonValue]]) -> tuple[str | None, bool]:
                return self._limited_answer(game_id, _check_purpose(c[2]), c[2])

            with ThreadPoolExecutor(max_workers=width) as pool:
                verdicts = list(pool.map(check, checks))
            for k, res in list(readings.items()):
                mine = [v for (kk, _, _), v in zip(checks, verdicts, strict=True) if kk == k]
                if not mine:
                    continue
                with contextlib.suppress(SmartKeeperError, ChronicleError):
                    settled = _obj(
                        e.ledger_call(
                            game_id,
                            "touch.settle",
                            [res, [a for a, _ in mine], [{"cut": cut} for _, cut in mine]],
                        )
                    )
                    if settled.get("ok"):
                        readings[k] = settled
        for k, res in readings.items():
            touched = [x for x in _list(res.get("touched")) if isinstance(x, dict)]
            unmeant = [str(x) for x in _list(res.get("unmeant"))]
            out[k] = (list[JsonValue](touched), unmeant)
            # 有段（放宽上限也）没读出来的照样记下：那段只按名字认，不然每回合整段重读、规划每回合都要等
            with contextlib.suppress(SmartKeeperError):
                e.record_setting_touch(game_id, k, touched, unmeant)
        return out

    def _touch_answer(self, game_id: str, step: dict[str, JsonValue]) -> tuple[str | None, bool]:
        """一个片段的回答（没有回答是 None）。回答里有不在任何清单上的 id（多半是照名字自己编的）：在同一段对话里
        问一次指的是哪条，把问出来的并进回答（编的那几个拿掉），交给内核一起检查。"""
        text, cut = self._limited_answer(game_id, "setting_touch", step)
        if text is None:
            return None, cut
        try:
            res = _obj(self.engine.ledger_call(game_id, "touch.accept", [step, text, {"cut": cut}]))
        except (SmartKeeperError, ChronicleError):
            return text, cut
        wrong = [m.group(1) for n in _list(res.get("notes")) if (m := _NOT_OFFERED.match(str(n)))]
        if not wrong:
            return text, cut
        again: dict[str, JsonValue] = {
            **step,
            "maxTokens": _TOUCH_AGAIN_TOKENS,
            "messages": [
                *_list(step.get("messages")),
                {"role": "assistant", "content": text},
                {"role": "user", "content": _TOUCH_AGAIN.format(ids=json.dumps(wrong))},
            ],
        }
        more, _ = self._limited_answer(game_id, "setting_touch", again)
        return (setting.merge_answers(text, more, wrong) if more else text), cut

    def _limited_answer(
        self, game_id: str, purpose: str, step: dict[str, JsonValue]
    ) -> tuple[str | None, bool]:
        """叙事内核的一个请求，守着它给的输出上限；调用失败是 None。这些请求本来不让模型思考；关不掉思考的
        服务商可能把上限全用在思考上、一个字也没答：放宽到几倍再问一次，不然这段文字每次读都失败、每次都重读。"""
        limit = step.get("maxTokens")
        cap = limit if isinstance(limit, int) else None
        for _ in range(2):
            try:
                return self._kernel_answer(game_id, purpose, step, cap)
            except LLMError as e:
                if e.code != "llm.output_exhausted" or cap is None:
                    break
                cap *= _EXHAUSTED_WIDER
        return None, False

    def _kernel_step(
        self, game_id: str, purpose: str, op: str, step: JsonValue
    ) -> list[LedgerEntry]:
        """叙事内核准备好的一次模型调用，返回内核收下的条目。"""
        raw = self._kernel_run(game_id, purpose, op, step).get("entries")
        return [x for x in raw if isinstance(x, dict)] if isinstance(raw, list) else []

    def _kernel_run(
        self, game_id: str, purpose: str, op: str, step: JsonValue
    ) -> dict[str, JsonValue]:
        """叙事内核准备好的一次模型调用（用写反馈的便宜模型）：调模型，交给内核检查，返回内核收下的结果。

        回答被截断时，内核留下已经完整的部分，给一个只问缺的部分的新请求（`rest`）：接着问，直到答完；
        某次续问一点也没多收下就停（不会无休止地问下去）。不是截断的不合格，照内核给的重发一次。"""
        e = self.engine
        current = _obj(step)
        retried = False
        progress: str | None = None
        while True:
            text, cut = self._kernel_answer(game_id, purpose, current)
            res = _obj(e.ledger_call(game_id, f"{op}.accept", [current, text, {"cut": cut}]))
            if res.get("ok"):
                return res
            rest = res.get("rest")
            if isinstance(rest, dict):
                got = json.dumps(rest.get("sofar"), ensure_ascii=False, sort_keys=True)
                if got == progress:
                    break
                progress, current = got, rest
                continue
            if not retried and isinstance(res.get("retry"), list):
                retried, current = True, {**current, "messages": res["retry"]}
                continue
            break
        raise LLMError(f"{purpose}.unreadable", str(res.get("problems"))[:500])

    def _kernel_answer(
        self, game_id: str, purpose: str, step: JsonValue, max_tokens: int | None = None
    ) -> tuple[str, bool]:
        """返回答案和“是不是到了输出上限才停的”。max_tokens：这次的输出上限（None：客户端自己的）。
        步骤说 thinking: 'off' 的（对着清单读的小请求）不让模型先思考。"""
        st = _obj(step)
        msgs = st.get("messages")
        listed = [m for m in (msgs if isinstance(msgs, list) else []) if isinstance(m, dict)]
        system = "\n\n".join(str(m.get("content")) for m in listed if m.get("role") == "system")
        rest: list[Message] = [
            {
                "role": "assistant" if m.get("role") == "assistant" else "user",
                "content": str(m.get("content")),
            }
            for m in listed
            if m.get("role") != "system"
        ]
        res = self._call(
            purpose,
            game_id,
            Prompt(system, ""),
            rest,
            judge=False,
            max_tokens=max_tokens,
            quick=st.get("thinking") == "off",
        )
        self._mark(res, bool(res.text.strip()))
        return res.text, res.stop_reason in _CUT

    @staticmethod
    def _hook(hook: RoundHook | None, game_id: str, round_no: int) -> None:
        if hook is not None:
            with contextlib.suppress(Exception):
                hook(game_id, round_no)

    def _fail(self, game_id: str, err: Exception) -> None:
        detail: dict[str, JsonValue] = {"type": type(err).__name__, "message": str(err)[:2000]}
        with contextlib.suppress(IllegalState):  # 已经在待审核了
            self.engine.fail_round(game_id, detail)

    def check_claim(self, game_id: str, player_id: str, claim: str) -> ClaimCheckOut:
        """核对一条对往事的引用。依据只有该玩家的完整视图（过长时分段，取最好的结果）。不写入。"""
        rank = {"fails": 0, "partial": 1, "holds": 2}
        best = ClaimCheckOut(verdict="fails", evidence=[], note="")
        for prompt in self.ctx.claim(game_id, player_id, claim):
            try:
                out = self._structured(
                    "claim_check", game_id, prompt, ClaimCheckOut, lambda o: o, judge=False
                )
            except (OutputError, ValidationFailed):
                continue
            if rank[out.verdict] > rank[best.verdict]:
                best = out
        visible = {e.seq for e in self.engine.view_for(game_id, player_id)}
        return best.model_copy(update={"evidence": [s for s in best.evidence if s in visible]})

    def _check_claims(self, game_id: str) -> None:
        for pid, ev in self.engine.declarations(game_id).items():
            intent = Intent.model_validate(ev.payload["intent"])
            for claim in intent.claims:
                out = self.check_claim(game_id, pid, claim.text)
                self.engine.record_claim_check(
                    game_id, pid, claim.text, out.verdict, out.evidence, out.note
                )

    def _run_plan(self, game_id: str) -> None:
        self.engine.begin_plan(game_id)  # 重跑时，之前那次的掷骰和查询作废
        # 行动里点了技能的：引擎先替玩家用掉（KP 不用再声明，也不会漏）
        self.engine.auto_uses(game_id)
        auto = {
            (str(u.get("source")), str(u.get("entry")))
            for u in self.engine.planned_uses(game_id)
            if isinstance(u, dict) and u.get("item")
        }
        plan = self._structured(
            "plan", game_id, self.ctx.plan(game_id), PlanOut, lambda o: o, judge=True
        )
        # KP 又声明了一遍引擎已经用过的：跳过
        plan = plan.model_copy(
            update={"uses": [u for u in plan.uses if (u.source, u.entry) not in auto]}
        )
        # 先用技能，再掷 KP 声明的检定：技能设置里有检定的，引擎用的时候已经替它掷过了，
        # KP 又为同一个人声明同一项检定（例如“占卜要感知检定”）就跳过，不然一件事掷两次
        for use in plan.uses:
            # 玩家行动里点了、留给 KP 定参数的技能：对象和瞄的点照玩家的，KP 只补参数
            if self.engine.use_declared(game_id, use.source, use.entry, use.params, use.reason):
                continue
            try:
                self.engine.use_entry(
                    game_id, use.source, use.entry, use.target, use.params, use.reason
                )
            except (ValidationFailed, NotFound):
                continue  # 用不了（没有这个技能、魔力不够等）：裁定时就看不到它
        rolled = {
            (str(u.get("source")), str(chk.get("check")))
            for u in self.engine.planned_uses(game_id)
            if isinstance(u, dict) and isinstance(chk := u.get("check"), dict)
        }
        for c in plan.checks:
            if c.check is not None and (c.entity, c.check) in rolled:
                continue
            try:
                if c.adhoc is not None:
                    self.engine.run_adhoc_check(game_id, c.entity, c.adhoc, c.reason)
                elif c.check is not None:
                    self.engine.run_check(game_id, c.entity, c.check, c.against, c.reason)
            except (ValidationFailed, NotFound):
                continue  # 声明不合法的检定不执行；裁定时看不到它的结果
        for roll in plan.rolls:
            try:
                self.engine.roll_formula(
                    game_id, roll.entity, roll.field, roll.entry, roll.reason, roll.params
                )
            except (ValidationFailed, NotFound):
                continue  # 不存在的条目或字段不掷；裁定时看不到它的结果
        for q in plan.queries:
            try:
                self.engine.spatial_query(game_id, q)
            except (ValidationFailed, NotFound):
                continue

    def _adjudicate(self, game_id: str) -> Adjudication | None:
        def apply(adj: Adjudication) -> Adjudication:
            self.engine.apply_adjudication(game_id, adj)
            return adj

        due: list[dict[str, JsonValue]] = []
        due_text = ""
        if self.cfg.review_rounds > 0:
            with contextlib.suppress(ChronicleError, SmartKeeperError):
                due, due_text = self.ctx.due_consequences(game_id)

        linted = [0]
        declined: list[str] = []  # 最后一次审查还判“漏了”的后果

        def lint(adj: Adjudication) -> list[Problem]:
            # 实体记号只提醒一次；后果的审查最多 review_rounds 次
            linted[0] += 1
            hints = self.engine.untokened_entities(game_id, adj) if linted[0] == 1 else []
            if due and linted[0] <= self.cfg.review_rounds:
                missed = self._review_consequences(game_id, adj, due, due_text)
                hints += missed
                if linted[0] == self.cfg.review_rounds:
                    declined[:] = [str(h.params.get("id")) for h in missed]
            return hints

        try:
            owner = {
                e: p.id
                for p in self.engine.players(game_id)
                for e in self.engine.controlled(game_id, p.id)
            }
            adj = self._structured(
                "adjudicate",
                game_id,
                self.ctx.adjudicate(game_id),
                Adjudication,
                apply,
                judge=True,
                repair=lambda raw: repair_adjudication(raw, owner),
                lint=lint,
                lint_rounds=max(1, self.cfg.review_rounds),
            )
        except (OutputError, ValidationFailed) as e:
            self._fail(game_id, e)  # 重试用尽：回合停在“待审核”，等管理员处理
            return None
        if declined:
            # 提醒满了裁定还是不演：当成 KP 定了它不发生，了结（否则每回合都挂着、都被提醒）
            _, end = self.engine.round_window(game_id)
            closed: list[LedgerEntry] = [
                {"type": "consequence", "id": x, "over": True, "at": end} for x in declined
            ]
            with contextlib.suppress(SmartKeeperError):
                self.engine.record_ledger(
                    game_id, self.engine.round(game_id).no, closed, stage="review"
                )
        return adj

    def _review_consequences(
        self, game_id: str, adj: Adjudication, due: list[dict[str, JsonValue]], due_text: str
    ) -> list[Problem]:
        """审查：到时候了的后果在裁定里该演没演的，写成给裁定的提醒。审查自己出错就不提醒（不拦裁定）。"""
        try:
            out = self._structured(
                "review_consequences",
                game_id,
                self.ctx.review_consequences(game_id, adj, due_text),
                ConsequenceReviewOut,
                lambda o: o,
                judge=False,
            )
        except (LLMError, OutputError, ValidationFailed):
            return []
        what = {str(c.get("id")): str(c.get("what")) for c in due}
        return [
            Problem(
                code="consequence.missed",
                path="consequences",
                params={"id": v.id, "what": what[v.id], "missing": v.reason},
            )
            for v in out.verdicts
            if v.verdict == "missed" and v.id in what
        ]

    def _write_outputs(self, game_id: str, adj: Adjudication) -> bool:
        """各玩家的反馈并行撰写，各自过泄密检查；有公共事件时写广播。全部成功返回 True。

        写之前先给每个玩家本轮结果里提到的人建好代号并起好外号：反馈里用的就是之后一直用的外号，
        而不是临时的“某人”（发出去的反馈不会再改）。"""
        players = [o.player_id for o in adj.outcomes]
        for pid in players:
            self.engine.ensure_handles(game_id, pid, mentioned_entities(adj, pid))
        self.name_pending_handles(game_id)
        with ThreadPoolExecutor(max_workers=max(1, self.cfg.writer_concurrency)) as pool:

            def one(pid: str) -> bool:
                return self._feedback_one(game_id, pid, adj)

            results = list(pool.map(one, players))
        ok = all(results)
        if adj.public_events:
            try:
                text = self._text("broadcast", game_id, self.ctx.broadcast(game_id, adj))
                self.engine.set_broadcast_draft(game_id, text)
            except LLMError:
                ok = False
        return ok

    def _feedback_one(self, game_id: str, player_id: str, adj: Adjudication) -> bool:
        """写一份反馈并过泄密检查。命中就重写，最多写三次；还命中也照样发出（命中的句子记下来，
        管理台看得到），不停下来等人。写不出来（模型出错）才返回 False。"""
        try:
            leaks: list[str] = []
            text = ""
            for _attempt in range(3):
                text = self._text("feedback", game_id, self.ctx.feedback(game_id, player_id, adj))
                leaks = self.leak_check(game_id, player_id, adj, text)
                if not leaks:
                    break
            facts = self.ctx.feedback_facts(game_id, player_id, adj)
            self.engine.set_feedback_draft(game_id, player_id, text, facts)
            self.engine.set_feedback_leaks(game_id, player_id, leaks)
            return True
        except (LLMError, SmartKeeperError):
            return False

    def leak_check(self, game_id: str, player_id: str, adj: Adjudication, text: str) -> list[str]:
        """泄密检查：先做确定性的检查（实体 ID、未替换的记号），再让模型对照不该知道的内容找句子。"""
        raw = _RAW_ID.findall(text)
        if raw:
            return [f"raw id: {x}" for x in raw]
        if not self.cfg.leak_check:
            return []
        try:
            out = self._structured(
                "leak_check",
                game_id,
                self.ctx.leak(game_id, player_id, adj, text),
                LeakOut,
                lambda o: o,
                judge=False,
            )
        except (OutputError, ValidationFailed):
            return ["leak check failed to produce a verdict"]
        return [f"{x.sentence} — {x.reason}" for x in out.leaks]

    def rerun(self, game_id: str) -> None:
        """整轮重跑（裁定出错停下的一轮；自动重试和管理员修好代码后点“重跑”都走这里）。"""
        self.engine.rerun_round(game_id)
        self.run_round(game_id)

    def recover(self) -> list[str]:
        """进程启动时：停在“裁定中”的回合自动重跑；出错停下的回合排上自动重试；
        行动都交齐了却还没开始结算的（例如判断“交齐了没有”的规则改过）马上结算。"""
        games = self.engine.recover()
        for g in games:
            self.run_round(g)
        for game in self.engine.list_games():
            if self.engine.ready_to_close(game.id):
                self.on_action(game.id)
        for g in self.engine.failed_rounds():
            # 重启（多半是修好了代码）：出错停下的回合从头再给几次自动重试
            self._failures.pop(g, None)
            self._schedule(RETRY_DELAYS[0], lambda g=g: self.retry(g))
        return games


# 出错后自动重试的间隔（秒）：1 分钟、5 分钟、15 分钟，一共三次；还不行就停下，等管理员看日志
RETRY_DELAYS = (60, 300, 900)


def _later(delay: float, fn: Callable[[], None]) -> None:
    t = threading.Timer(delay, fn)
    t.daemon = True
    t.start()


def mentioned_entities(adj: Adjudication, player_id: str) -> set[str]:
    """裁定里这个玩家会读到的部分（结果、观察、看到的别人的行为、情报）提到的实体。"""
    texts: list[str] = []
    for o in adj.outcomes:
        if o.player_id == player_id:
            texts += [o.result, *o.observations]
    texts += [enc.observed_by[player_id] for enc in adj.encounters if player_id in enc.observed_by]
    texts += [x.text for x in adj.intel if x.player == player_id]
    texts += [x.text for x in adj.public_intel]
    about = {x.about for x in adj.intel if x.player == player_id}
    about |= {x.about for x in adj.public_intel}
    return about | {eid for t in texts for eid in entity_tokens(t)}


# 服务商说“到了输出上限才停”的几种写法
_CUT = frozenset({"length", "max_tokens", "max_output_tokens"})


def _obj(v: JsonValue) -> dict[str, JsonValue]:
    return v if isinstance(v, dict) else {}


def _list(v: JsonValue | None) -> list[JsonValue]:
    return list(v) if isinstance(v, list) else []
