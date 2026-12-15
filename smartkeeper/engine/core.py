"""Engine 门面：唯一的游戏逻辑入口。HTTP API 和 KP 只经由这里读写对局。"""

from __future__ import annotations

import bisect
import contextlib
import copy
import hashlib
import json
import math
import secrets
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import sqlalchemy as sa
from pydantic import JsonValue
from pydantic import ValidationError as PydanticError

from smartkeeper import lang as f
from smartkeeper.contracts import (
    ADMIN,
    COOLDOWN_TAG,
    DEAD_TAG,
    ENGINE,
    EYE_HEIGHT,
    KP,
    NAME_FIELD,
    USE_SEP,
    ActionItem,
    Activity,
    AdHocCheck,
    Adjudication,
    AimPreview,
    AllianceItem,
    AllianceView,
    Audience,
    BudgetUse,
    ChatMessage,
    CheckResult,
    Chronicle,
    ChronicleError,
    ComposedAction,
    Dice,
    DiceResult,
    Effect,
    Event,
    EventLog,
    EventType,
    FallView,
    Forbidden,
    Game,
    GameConfig,
    GameSettings,
    GroupDef,
    GroupEntry,
    Handle,
    HandleStore,
    IdentityRules,
    IllegalState,
    IntelFact,
    Intent,
    JsonDict,
    LedgerEntry,
    LibraryCharacter,
    LibraryCharacterFull,
    LoadResult,
    Location,
    MapChange,
    MapData,
    MapFeature,
    MapRow,
    MapStore,
    NameBook,
    NamedPlace,
    NewEvent,
    NewSeat,
    NotFound,
    Opening,
    OwnEntity,
    ParamDef,
    PatchOp,
    Peers,
    Persona,
    Place,
    Placement,
    PlacementSeen,
    PlaceNameIn,
    Player,
    Point,
    PresenceEntry,
    Problem,
    PublicIntelIn,
    QueryResult,
    ReactionChoice,
    ReactionParam,
    ReactionPrompt,
    ReactionSkill,
    RideView,
    Round,
    RoundMachine,
    RulePack,
    RulePackInfo,
    RulePackStore,
    Rules,
    SaveInfo,
    SavePlayer,
    Scene,
    ScriptStep,
    SeenEntry,
    Shape,
    SheetNote,
    SheetSubmission,
    SheetView,
    SkillConfig,
    SkillParam,
    SkillView,
    Spatial,
    SpatialQuery,
    SpatialQueryResult,
    State,
    Status,
    Step,
    SweepShape,
    Talk,
    TalkMessage,
    TargetRef,
    UseResult,
    ValidationFailed,
    VehicleSeen,
    ViewSlab,
    Visibility,
    World,
)
from smartkeeper.engine import adjudication as adjv
from smartkeeper.engine import (
    alliance,
    dicelog,
    falls,
    intel,
    inventory,
    ledger,
    library,
    places,
    scenario,
    sightings,
    vehicles,
)
from smartkeeper.engine import entries as entry_refs
from smartkeeper.engine.aim import rings
from smartkeeper.engine.applier import StepApplier, status_op
from smartkeeper.engine.contacts import (
    SIGHT,
    ChargeSeen,
    SearchChance,
    Span,
    perceived_spans,
    search_chances,
)
from smartkeeper.engine.contacts import tracks as round_tracks
from smartkeeper.engine.duel import Duel, Side, Strike
from smartkeeper.engine.duel import Result as DuelResult
from smartkeeper.engine.mentions import find_mentions, link_labels, replace_mentions
from smartkeeper.engine.placements import (
    inside_tags,
    perceived_placements,
    placements_of,
    triggers,
)
from smartkeeper.engine.repo import Repo
from smartkeeper.engine.saves import remap_players
from smartkeeper.engine.sheetview import build_sheet_views, status_of, visible_sheet
from smartkeeper.engine.space import (
    CLOCK_KEY,
    EMPTY_MAP,
    Space,
    clock_of,
    partners_of,
    peers_of,
    point_of,
)
from smartkeeper.engine.timeline import (
    activities_of,
    build_activities,
    charging,
    cut_time,
    fly_ceiling,
    keep_charge,
    location_at,
    plan_items,
    plan_route,
    total_seconds,
    track_of,
    travel_left,
    travel_seconds,
    walk_limits,
    waypoints,
)
from smartkeeper.engine.untokened import Looks, untokened

MAX_TEXT = 4000
# 离地多高算在空中（米）：楼外、比这高的位置要会飞才能停
AIR_TOL = 0.5
# 毁楼时被打到的最低处在这个高度以下（米）就算整栋毁掉（贴着地面）
WRECK_FLOOR = 0.5
# 以瞄准的地方为中心的范围形状：身后的人也打得到，没瞄也没选人时以自己为中心
CENTRED_SHAPES = ("sphere", "cube")


def _now() -> str:
    return datetime.now(UTC).isoformat()


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _text(text: str, field: str = "text") -> str:
    if not text.strip():
        raise ValidationFailed("text.empty", field=field)
    if len(text) > MAX_TEXT:
        raise ValidationFailed("text.too_long", field=field, max=MAX_TEXT)
    return text


def _obj(v: JsonValue) -> dict[str, JsonValue]:
    return cast(dict[str, JsonValue], v) if isinstance(v, dict) else {}


class Engine:
    def __init__(
        self,
        *,
        db: sa.Engine,
        events: EventLog,
        packs: RulePackStore,
        rules: Rules,
        world: World,
        rounds: RoundMachine,
        dice: Dice,
        maps: MapStore,
        spatial: Spatial,
        handles: HandleStore,
        chronicle: Chronicle,
    ) -> None:
        self._repo = Repo(db)
        self._maps = maps
        self._spatial = spatial
        self._handles = handles
        self._chronicle = chronicle
        self._events = events
        self._packs = packs
        self._rules = rules
        self._world = world
        self._rounds = rounds
        self._dice = dice
        self._lock = threading.RLock()
        self._state_cache: dict[str, tuple[int, State]] = {}
        # 本轮途中的察觉时间段：(局, 状态序号, 开始, 结束) -> 结果（同一份状态算一次）
        self._span_cache: dict[
            tuple[str, int, int, int, frozenset[tuple[tuple[str, str], float]]], list[Span]
        ] = {}
        self._view_cache: dict[tuple[str, int], State] = {}
        # 视野（看得到的地面）：(地图, 地图变化, 位置, 所在建筑, 视觉半径) -> 几块多边形
        self._viewshed_cache: dict[
            tuple[str, str, str, str | None, float], tuple[ViewSlab, ...]
        ] = {}

    # ================= 读取：局、玩家、规则包 =================

    def game(self, game_id: str) -> Game:
        return self._repo.get_game(game_id)

    def sheet_clock(self, game_id: str) -> dict[str, JsonValue | None]:
        """算角色卡用的钟点（公式里的 time / day）：开局以后是此刻，开局以前是剧本的起始时刻。
        建卡预览和提交时的初值按它算，和开局那一刻一致。剧本没写起始时刻时是空的（按求值器的默认）。"""
        g = self.game(game_id)
        if g.status in ("running", "ended"):
            return {CLOCK_KEY: clock_of(self._state(game_id))}
        start = scenario.start_clock(g.scenario_public)
        if start is None:
            return {}
        return {CLOCK_KEY: {"time": round(start / 3600, 6), "day": 1}}

    def list_games(self) -> list[Game]:
        return self._repo.list_games()

    def player(self, player_id: str) -> Player:
        return self._repo.get_player(player_id)

    def players(self, game_id: str) -> list[Player]:
        return self._repo.players(game_id)

    def player_by_token(self, token: str) -> Player | None:
        p = self._repo.player_by_token_hash(hash_token(token))
        return p if p is not None and p.active else None

    def rulepack(self, game_id: str) -> RulePack:
        g = self.game(game_id)
        return self._packs.get_version(g.rulepack_id, g.rulepack_version).pack

    def public_scenario(self, game_id: str) -> str:
        """剧本的公开部分（去掉 front matter 的正文）。"""
        return scenario.split_front_matter(self.game(game_id).scenario_public)[1]

    def rulebook(self, game_id: str) -> str:
        return self._rules.render(self.rulepack(game_id))

    def round(self, game_id: str, no: int | None = None) -> Round:
        g = self.game(game_id)
        n = g.current_round if no is None else no
        if n == 0:
            raise NotFound("round.not_started", game_id=game_id)
        return self._repo.get_round(game_id, n)

    def rounds(self, game_id: str) -> list[Round]:
        return self._repo.rounds(game_id)

    def identity_rules(self, game_id: str) -> IdentityRules:
        return scenario.public_meta(self.game(game_id).scenario_public).identities

    def delete_rulepack_version(self, pack_id: str, version: int) -> None:
        used = self._repo.games_using(pack_id, version)
        if used:
            raise IllegalState("rulepack.version_in_use", games=list(used))
        saved = self._repo.saves_using(pack_id, version)
        if saved:
            raise IllegalState("rulepack.version_in_saves", saves=list[JsonValue](saved))
        self._packs.delete_version(pack_id, version)

    # ================= 开局与建角 =================

    def create_game(self, config: GameConfig) -> Game:
        pack = self._packs.get_version(config.rulepack_id, config.rulepack_version).pack  # 必须存在
        meta = scenario.public_meta(config.scenario_public)
        # 剧本属于一套规则书：只能拿那套规则书开局
        if meta.rulebook and meta.rulebook != pack.world.name:
            raise ValidationFailed(
                "game.scenario_other_rulebook", rulebook=meta.rulebook, pack=pack.world.name
            )
        scenario.kp_meta(config.scenario_kp)
        g = Game(
            id="g_" + secrets.token_hex(4),
            name=config.name,
            status="characters",
            rulepack_id=config.rulepack_id,
            rulepack_version=config.rulepack_version,
            map_id=config.map_id,
            scenario_public=config.scenario_public,
            scenario_kp=config.scenario_kp,
            settings=config.settings,
            current_round=0,
            scenario=config.scenario,
        )
        self._repo.insert_game(g, _now())
        return g

    def set_scenario_name(self, game_id: str, name: str) -> None:
        """补记剧本的名字（很早建的局没记，管理台按剧本标题认出来后补上）。"""
        self._repo.update_game(game_id, scenario=name)

    def opening_event(self, game_id: str) -> Event | None:
        """开场写下的第一个事件（它之前是建角阶段）；还没开场是 None。"""
        for e in self._events.view_for(game_id, KP):
            if (
                e.round_no >= 1
                or e.type == "broadcast"
                or (e.type == "state_patch" and e.payload.get("cause") == "opening")
                or (e.type == "pm_kp" and e.payload.get("kind") == "opening")
            ):
                return e
        return None

    def restart_game(self, game_id: str) -> Game:
        """管理员重新开始整局：开场以后的一切（事件、回合、代号、记事）都删掉，回到建角阶段的末尾。
        玩家、邀请链接、审核通过的角色卡保留，管理员再点开始就重新开场。KP 正在裁定时不行。"""
        with self._lock:
            g = self.game(game_id)
            if g.status not in ("running", "ended"):
                raise IllegalState("game.not_started")
            if g.current_round and self.round(game_id).status == "adjudicating":
                raise IllegalState("game.round_in_progress")
            cut = self.opening_event(game_id)
            if cut is not None:
                self._events.truncate(game_id, cut.seq)
            self._repo.delete_rounds(game_id)
            self._handles.delete_players([p.id for p in self._repo.players(game_id)])
            self._repo.update_game(game_id, status="characters", current_round=0)
            self._state_cache.pop(game_id, None)
            self._view_cache.clear()
            return self.game(game_id)

    def delete_game(self, game_id: str) -> None:
        """管理员删除一局（只能删结束了的）：事件、回合、玩家、代号、记事一起删掉。"""
        with self._lock:
            g = self.game(game_id)
            if g.status != "ended":
                raise IllegalState("game.not_ended")
            self._handles.delete_players([p.id for p in self._repo.players(game_id)])
            self._events.delete_game(game_id)
            self._repo.delete_game(game_id)
            self._state_cache.pop(game_id, None)
            self._view_cache.clear()

    # ================= 存档（像虚拟机的快照） =================

    def save_game(
        self,
        game_id: str,
        name: str,
        chat: Sequence[ChatMessage] = (),
        before_load: str | None = None,
    ) -> SaveInfo:
        """把一局此刻的全部内容存下来：资料（规则版本、地图、剧本）、玩家、回合、事件、代号、记事，
        加上 web 递过来的闲聊。KP 正在裁定时不行（存下的会是半截）。"""
        with self._lock:
            g = self.game(game_id)
            if g.current_round and self.round(game_id).status == "adjudicating":
                raise IllegalState("game.round_in_progress")
            name = " ".join(name.split())[:80]
            if not name and before_load is None:
                raise ValidationFailed("save.empty_name")
            players = self._repo.player_rows(game_id)
            data: dict[str, Any] = {
                "scenario_public": g.scenario_public,
                "scenario_kp": g.scenario_kp,
                "players": players,
                "rounds": self._repo.round_rows(game_id),
                "events": [
                    e.model_dump(mode="json", exclude={"id", "game_id"})
                    for e in self._events.view_for(game_id, KP)
                ],
                "handles": [h.model_dump() for p in players for h in self._handles.list(p["id"])],
                "chat": [m.model_dump(exclude={"id", "game_id"}) for m in chat],
            }
            started = g.status in ("running", "ended")
            info = SaveInfo(
                id="s_" + secrets.token_hex(5),
                name=name,
                created_at=_now(),
                before_load=before_load,
                source_game_id=g.id,
                source_game_name=g.name,
                rulepack_id=g.rulepack_id,
                rulepack_version=g.rulepack_version,
                map_id=g.map_id,
                scenario=g.scenario,
                status=g.status,
                current_round=g.current_round,
                game_seconds=int(cast(int, self._state(game_id)["game_seconds"])) if started else 0,
                players=tuple(
                    SavePlayer(id=p["id"], display_name=p["display_name"], active=bool(p["active"]))
                    for p in players
                ),
            )
            self._repo.insert_save(info, json.dumps(data, ensure_ascii=False))
            return info

    def saves(self) -> list[SaveInfo]:
        return self._repo.saves()

    def save_info(self, save_id: str) -> SaveInfo:
        return self._repo.save_info(save_id)

    def delete_save(self, save_id: str) -> None:
        self._repo.save_info(save_id)
        self._repo.delete_save(save_id)

    def load_save(
        self,
        game_id: str,
        save_id: str,
        seats: Mapping[str, str | None],
        backup_chat: Sequence[ChatMessage] | None = None,
    ) -> LoadResult:
        """把存档加载到这一局，这一局原来的进度整个换掉（要留着就先存档）。

        只能加载同一套规则书、同一个剧本的存档；规则版本、地图、剧本文本都换成存档时的（同一份事件日志
        要在同一版规则、同一张地图上才还原得出同一个状态）。这一局的名字和设置不变。
        seats：存档里的玩家 -> 目标局里接手他的玩家；没给或给 None 的新建座位（返回一次性的 token）。
        目标局里没接手任何人的玩家停用。KP 正在裁定时不行。
        backup_chat 不是 None 时，覆盖之前先把这一局自动存一份（它是这一局的闲聊）；空的新局不存。"""
        with self._lock:
            g = self.game(game_id)
            info = self._repo.save_info(save_id)
            if info.rulepack_id != g.rulepack_id:
                raise ValidationFailed("save.other_rulepack")
            if info.scenario and g.scenario and info.scenario != g.scenario:
                raise ValidationFailed("save.other_scenario", save=info.scenario, game=g.scenario)
            if g.current_round and self.round(game_id).status == "adjudicating":
                raise IllegalState("game.round_in_progress")
            self._packs.get_version(info.rulepack_id, info.rulepack_version)  # 那一版还在
            data = cast(dict[str, Any], json.loads(self._repo.save_data(save_id)))
            saved = cast(list[dict[str, Any]], data["players"])
            targets = {p.id: p for p in self._repo.players(game_id)}
            if set(seats) - {p["id"] for p in saved}:
                raise ValidationFailed("save.unknown_player")
            mapping: dict[str, str] = {}
            taken: set[str] = set()
            for p in saved:
                want = seats.get(p["id"]) if p["active"] else None
                if want:
                    if want not in targets:
                        raise ValidationFailed("save.unknown_seat", player=want)
                    if want in taken:
                        raise ValidationFailed("save.seat_twice", player=targets[want].display_name)
                    taken.add(want)
                    mapping[p["id"]] = want
                else:
                    mapping[p["id"]] = "p" + secrets.token_hex(4)
            parts = (
                "rounds",
                "events",
                "handles",
                "chat",
            )  # 旧存档里的 memory 不再用：账本从事件推出来
            moved = cast(
                dict[str, Any],
                json.loads(
                    remap_players(
                        json.dumps({k: data[k] for k in parts}, ensure_ascii=False), mapping
                    )
                ),
            )
            # ---- 校验都过了：先给要被覆盖的这一局自动存一份，再开始写 ----
            if backup_chat is not None and (targets or self._events.view_for(game_id, KP)):
                self.save_game(
                    game_id, "", backup_chat, before_load=info.name or info.before_load or ""
                )
            seats_out: list[NewSeat] = []
            for pid in targets:
                if pid not in taken:
                    self._repo.update_player(pid, active=False)
            for p in saved:
                new_id = mapping[p["id"]]
                draft = {k: p.get(k) for k in ("character_draft", "character_draft_at")}
                if new_id in taken:
                    self._repo.update_player(new_id, active=True, **draft)
                    continue
                token = secrets.token_urlsafe(32)
                self._repo.insert_player_row(
                    {**p, "id": new_id, "game_id": game_id}, hash_token(token)
                )
                if p["active"]:
                    seats_out.append(
                        NewSeat(player_id=new_id, display_name=p["display_name"], token=token)
                    )
            self._handles.delete_players(list(targets))
            self._handles.restore([Handle.model_validate(h) for h in moved["handles"]])
            self._events.restore(
                game_id,
                [Event.model_validate({**e, "id": 0, "game_id": game_id}) for e in moved["events"]],
            )
            self._repo.restore_rounds(game_id, moved["rounds"])
            self._repo.update_game(
                game_id,
                status=info.status,
                current_round=info.current_round,
                rulepack_version=info.rulepack_version,
                map_id=info.map_id,
                scenario_public=data["scenario_public"],
                scenario_kp=data["scenario_kp"],
                scenario=info.scenario or g.scenario,
            )
            self._state_cache.pop(game_id, None)
            self._view_cache.clear()
            self._span_cache.clear()
            chat = tuple(
                ChatMessage.model_validate({**m, "id": 0, "game_id": game_id})
                for m in moved["chat"]
            )
            return LoadResult(game=self.game(game_id), seats=tuple(seats_out), chat=chat)

    def change_rulepack_version(self, game_id: str, version: int) -> Game:
        """管理员把这一局改用同一套规则书的另一个版本（例如读档以后用新规则接着玩）。
        角色卡按新版整理：删掉新版里没有的字段，补上新加字段的初值（和开场时一样），记进事件日志。
        KP 正在裁定时不行。"""
        with self._lock:
            g = self.game(game_id)
            if g.current_round and self.round(game_id).status == "adjudicating":
                raise IllegalState("game.round_in_progress")
            if version == g.rulepack_version:
                return g
            pack = self._packs.get_version(g.rulepack_id, version).pack  # 那一版要存在
            state = self._state(game_id)
            ops = self._sheet_upgrade_ops(pack, state)
            self._repo.update_game(game_id, rulepack_version=version)
            try:
                if ops:
                    self._validated(game_id, state, ops)
            except ValidationFailed:
                self._repo.update_game(game_id, rulepack_version=g.rulepack_version)
                raise
            evs = [
                NewEvent(
                    type="admin_override",
                    actor=ADMIN,
                    visibility=Visibility.kp_only(),
                    payload={
                        "ops": [o.model_dump(mode="json", by_alias=True) for o in ops],
                        "note": f"rulepack v{g.rulepack_version} -> v{version}",
                        "rulepack_version": [g.rulepack_version, version],
                    },
                )
            ]
            if ops:
                evs.append(self._patch_event(ops, cause="rulepack_upgrade", actor=ADMIN))
            self._events.append(game_id, g.current_round, evs)
            self._view_cache.clear()
            self._span_cache.clear()
            return self.game(game_id)

    def update_settings(self, game_id: str, settings: GameSettings) -> Game:
        self._repo.update_game(game_id, settings=settings)
        return self.game(game_id)

    def update_materials(
        self,
        game_id: str,
        *,
        scenario_public: str | None = None,
        scenario_kp: str | None = None,
        map_id: str | None = None,
    ) -> Game:
        """开场前可以替换剧本和地图；开场后它们是这一局的固定资料。"""
        g = self.game(game_id)
        if g.current_round != 0:
            raise IllegalState("game.already_started")
        values: dict[str, Any] = {}
        if scenario_public is not None:
            scenario.public_meta(scenario_public)
            values["scenario_public"] = scenario_public
        if scenario_kp is not None:
            scenario.kp_meta(scenario_kp)
            values["scenario_kp"] = scenario_kp
        if map_id is not None:
            values["map_id"] = map_id
        if values:
            self._repo.update_game(game_id, **values)
        return self.game(game_id)

    def add_player(self, game_id: str, display_name: str) -> tuple[Player, str]:
        """返回明文 token，仅此一次。库里只存哈希。"""
        g = self.game(game_id)
        if g.status == "ended":
            raise IllegalState("game.ended")
        name = display_name.strip()
        if not name or len(name) > 64:
            raise ValidationFailed("player.bad_name")
        token = secrets.token_urlsafe(32)
        p = Player(id="p" + secrets.token_hex(4), game_id=game_id, display_name=name)
        self._repo.insert_player(p, hash_token(token), _now())
        return p, token

    def lobby(self) -> list[tuple[Game, int]]:
        """房间列表：列在首页的局（没结束、打开了 lobby）和其中的玩家人数。"""
        return [
            (g, len(self._active_players(g.id)))
            for g in self.list_games()
            if g.settings.lobby and g.status != "ended"
        ]

    def join_open(self, game_id: str, display_name: str) -> tuple[Player, str]:
        """从房间列表直接加入：只在建角阶段、打开了 lobby 的局里；同一局里名字不能重复。"""
        with self._lock:
            g = self.game(game_id)
            if not g.settings.lobby or g.status == "ended":
                raise Forbidden("lobby.closed")
            if g.status != "characters":
                raise IllegalState("lobby.started")
            name = display_name.strip()
            if any(p.display_name == name for p in self._active_players(game_id)):
                raise ValidationFailed("lobby.name_taken", name=name)
            return self.add_player(game_id, name)

    def rename_player(self, player_id: str, display_name: str) -> Player:
        """玩家改自己的昵称（不是角色名）。同一局里不能和别的玩家重名。"""
        with self._lock:
            p = self.player(player_id)
            name = display_name.strip()
            if not name or len(name) > 64:
                raise ValidationFailed("player.bad_name")
            if any(
                q.display_name == name and q.id != p.id for q in self._active_players(p.game_id)
            ):
                raise ValidationFailed("lobby.name_taken", name=name)
            self._repo.update_player(player_id, display_name=name)
            return self.player(player_id)

    def revoke_player(self, player_id: str) -> None:
        self._repo.update_player(player_id, active=False)

    def set_ui_language(self, player_id: str, lang: str) -> None:
        if lang not in ("zh", "en"):
            raise ValidationFailed("player.bad_language")
        self._repo.update_player(player_id, ui_language=lang)

    def _active_players(self, game_id: str) -> list[Player]:
        return [p for p in self._repo.players(game_id) if p.active]

    def _identity_of(self, player_id: str, game_id: str) -> str | None:
        evs = self._events.view_for(game_id, KP, types=["identity_assigned"])
        mine = [e for e in evs if e.payload.get("player") == player_id]
        return str(mine[-1].payload["identity"]) if mine else None

    def assign_identity(self, player_id: str, choice: str | None = None) -> Event:
        """按剧本抽取或选择身份。抽取由引擎掷骰，记入日志；已被占用的身份不再出现。"""
        with self._lock:
            p = self.player(player_id)
            g = self.game(p.game_id)
            if g.status != "characters":
                raise IllegalState("game.not_in_character_phase")
            if self._identity_of(player_id, g.id) is not None:
                raise IllegalState("identity.already_assigned")
            rules = self.identity_rules(g.id)
            if not rules.options:
                raise IllegalState("identity.none_defined")
            taken = {
                str(e.payload["identity"])
                for e in self._events.view_for(g.id, KP, types=["identity_assigned"])
            }
            free = [o for o in rules.options if o.id not in taken]
            if not free:
                raise IllegalState("identity.exhausted")
            new: list[NewEvent] = []
            if rules.mode == "choose":
                if choice is None:
                    raise ValidationFailed("identity.choice_required")
                picked = next((o for o in free if o.id == choice), None)
                if picked is None:
                    raise ValidationFailed("identity.unavailable", choice=choice)
            else:
                if choice is not None:
                    raise ValidationFailed("identity.draw_only")
                face = self._dice.faces(1, len(free))
                roll = DiceResult(expr=f"1d{len(free)}", rolls=face, total=face[0])
                picked = free[face[0] - 1]
                new.append(
                    self._dice_event(roll, reason="identity_draw", extra={"player": player_id})
                )
            new.append(
                NewEvent(
                    type="identity_assigned",
                    actor=ENGINE,
                    visibility=Visibility.to(player_id),
                    payload={
                        "player": player_id,
                        "identity": picked.id,
                        "name": picked.name,
                        "description": picked.description,
                    },
                )
            )
            return self._events.append(g.id, 0, new)[-1]

    def character_status(self, player_id: str) -> str:
        """none / submitted / approved / rejected"""
        p = self.player(player_id)
        evs = self._events.view_for(
            p.game_id,
            player_id,
            types=["character_submitted", "character_approved", "character_rejected"],
        )
        if not evs:
            return "none"
        return {
            "character_submitted": "submitted",
            "character_approved": "approved",
            "character_rejected": "rejected",
        }[evs[-1].type]

    def submitted_character(self, player_id: str) -> list[SheetSubmission]:
        """交上来的卡；通过以后 KP 补上了标注的（见 annotate_character），是补上以后的样子。"""
        p = self.player(player_id)
        evs = self._events.view_for(
            p.game_id, player_id, types=["character_submitted", "character_annotated"]
        )
        if not evs:
            raise NotFound("character.not_submitted")
        raw = evs[-1].payload.get("sheets")
        assert isinstance(raw, list)
        return [SheetSubmission.model_validate(x) for x in raw]

    def auto_entries(
        self, game_id: str, sheet: SheetSubmission
    ) -> dict[str, list[dict[str, JsonValue]]]:
        """一张卡按现在的填写会自动获得的条目（规则书给的固定条目，玩家改过的是改过以后的样子）：
        分组 -> 条目的全部内容（说明、列、设置、脚本、常驻加成、用途）。审核时给 KP 看，好对照规则书的标准写法。"""
        raw = sheet.sheet.model_dump(mode="json")
        try:
            full = self._rules.full_sheet(self.rulepack(game_id), sheet.template, raw)
        except (ValidationFailed, NotFound):
            return {}
        own = sheet.sheet.groups
        out: dict[str, list[dict[str, JsonValue]]] = {}
        for g, entries in _obj(_obj(full).get("groups")).items():
            listed = _list(entries)
            n = len(listed) - len(own.get(g, ()))
            auto: list[dict[str, JsonValue]] = []
            for e in listed[:n]:
                kept: dict[str, JsonValue] = {
                    k: v for k, v in _obj(e).items() if v not in ("", [], {}, None)
                }
                auto.append(kept)
            if auto:
                out[g] = auto
        return out

    def sheet_budgets(self, game_id: str, sheet: SheetSubmission) -> list[BudgetUse]:
        """一张卡在各项合计上限（例如属性点）上用了多少、最多多少：引擎算的，审核时给 KP，免得它自己算错。"""
        return self._rules.budgets(
            self.rulepack(game_id), sheet.template, sheet.sheet.model_dump(mode="json")
        )

    def explain_entries(
        self, game_id: str, sheet: SheetSubmission, words: Mapping[str, str]
    ) -> list[dict[str, JsonValue]]:
        """玩家自己写的条目和改过的固定条目：技能设置、脚本、常驻加成由规则写成的句子（审核时给 KP 看，
        免得 KP 自己啃代码看错）。words 是界面翻译表里 ex.* 的字句。如果……下面的句子用缩进表示。"""
        pack = self.rulepack(game_id)
        raw = sheet.sheet.model_dump(mode="json")
        try:
            full = self._rules.full_sheet(pack, sheet.template, raw)
        except (ValidationFailed, NotFound):
            return []
        edited = sheet.sheet.preset_edits
        own = {g: {e.name for e in es} for g, es in sheet.sheet.groups.items()}

        def say(group: str, entry: JsonValue) -> list[JsonValue]:
            lines = self._rules.explain(pack, sheet.template, group, entry, words)
            return ["  " * ln.depth + ln.text for ln in lines]

        out: list[dict[str, JsonValue]] = []
        for g, entries in _obj(_obj(full).get("groups")).items():
            for raw_e in _list(entries):
                e = _obj(raw_e)
                name = str(e.get("name", ""))
                if name not in own.get(g, set()) and name not in edited.get(g, {}):
                    continue
                item: dict[str, JsonValue] = {"group": g, "entry": name, "effects": say(g, e)}
                uses: list[JsonValue] = []
                for raw_u in _list(e.get("uses")):
                    u = _obj(raw_u)
                    # 物品的参数所有用途共用
                    merged: dict[str, JsonValue] = {
                        **u,
                        "params": [*_list(e.get("params")), *_list(u.get("params"))],
                    }
                    uses.append({"use": str(u.get("name", "")), "effects": say(g, merged)})
                if uses:
                    item["uses"] = uses
                out.append(item)
        return out

    def character_draft(self, player_id: str) -> tuple[JsonValue, str] | None:
        """建角表单自动保存的草稿（原样的 JSON）和保存时间；没有是 None。"""
        return self._repo.character_draft(player_id)

    def save_character_draft(
        self, player_id: str, draft: JsonValue, base: str | None = None
    ) -> str:
        """存建角表单的草稿：只在建角阶段（通过了也能接着改，改完重新提交、重新审核）；不校验内容，只限大小。返回保存时间。
        base 是这一页打开时（或上次存时）草稿的保存时间（"" 是当时还没有草稿）：草稿在那之后被别的页面
        存过，就拒绝（character.draft_stale），免得开着的旧页面把新内容盖掉。None 是不查。"""
        p = self.player(player_id)
        if self.game(p.game_id).status != "characters":
            raise IllegalState("game.not_in_character_phase")
        if len(json.dumps(draft, ensure_ascii=False)) > 500_000:
            raise ValidationFailed("character.draft_too_big")
        with self._lock:
            now = self._repo.character_draft(player_id)
            if base is not None and (now[1] if now else "") != base:
                raise IllegalState("character.draft_stale")
            at = _now()
            if now and at <= now[1]:
                # 保存时间是这一版的标记：两次存得太快时也要不一样
                at = (datetime.fromisoformat(now[1]) + timedelta(microseconds=1)).isoformat()
            self._repo.set_character_draft(player_id, draft, at)
        return at

    # ================= 角色库 =================

    # ---- 角色库：按规则书（规则包）存，和局分开 ----

    def books(self) -> list[RulePackInfo]:
        """有已发布版本的规则书（规则包）。"""
        return [p for p in self._packs.list_packs() if p.versions]

    def book_pack(self, pack_id: str) -> RulePack:
        """规则书的最新版本（不在局里建卡、看规则书时用）。"""
        info = next((p for p in self.books() if p.pack_id == pack_id), None)
        if info is None:
            raise NotFound("book.not_found", id=pack_id)
        return self._packs.get_version(pack_id, max(info.versions)).pack

    def library_of(self, pack_id: str) -> list[LibraryCharacter]:
        """规则书下的角色（最近改过的在前）。"""
        return [library.summary_of(r) for r in self._repo.library_rows(pack_id)]

    def library(self, game_id: str) -> list[LibraryCharacter]:
        """这一局用的规则书下的角色。"""
        return self.library_of(self.game(game_id).rulepack_id)

    def _library_row(self, pack_id: str, char_id: str, password: str | None) -> dict[str, Any]:
        """规则书下的一个角色；设了密码的要密码。"""
        row = self._repo.library_row(char_id)
        if row["rulepack_id"] != pack_id:
            raise NotFound("library.not_found", id=char_id)
        if not library.check_password(row["password_hash"], password):
            raise ValidationFailed("library.bad_password")
        return row

    def open_library_character(
        self, pack_id: str, char_id: str, password: str | None
    ) -> LibraryCharacterFull:
        return library.full_of(self._library_row(pack_id, char_id, password))

    def library_character(
        self, game_id: str, char_id: str, password: str | None
    ) -> LibraryCharacterFull:
        """在局里打开一个角色：只能打开这一局规则书下的。规则书改版删掉的字段不带出来（再存就是新版）。"""
        got = self.open_library_character(self.game(game_id).rulepack_id, char_id, password)
        pack = self.rulepack(game_id)
        tidy: list[JsonValue] = []
        for x in got.sheets if isinstance(got.sheets, list) else []:
            o = _obj(x)
            tpl = o.get("template")
            tidy.append(
                {**o, "sheet": self._rules.tidy_sheet(pack, tpl, o.get("sheet"))}
                if isinstance(tpl, str)
                else x
            )
        return got.model_copy(update={"sheets": tidy}) if isinstance(got.sheets, list) else got

    def save_to_library(
        self,
        pack_id: str,
        author: str,
        sheets: JsonValue,
        *,
        name: str = "",
        summary: str = "",
        char_id: str | None = None,
        password: str | None = None,
        new_password: str | None = None,
    ) -> LibraryCharacter:
        """存进规则书的角色库：char_id 为空是新建（password 是要设的密码，可以不设；author 记为创建者）；
        否则更新那一个（要它原来的密码；new_password 不为 None 时改密码，空字符串是去掉密码）。"""
        library.check_size(sheets)
        now = _now()
        title = name.strip() or library.auto_name(sheets) or "?"
        body = json.dumps(sheets, ensure_ascii=False)
        if char_id is None:
            self.book_pack(pack_id)  # 规则书要存在
            new_id = f"ch_{secrets.token_hex(5)}"
            self._repo.insert_character(
                {
                    "id": new_id,
                    "rulepack_id": pack_id,
                    "name": title,
                    "summary": summary,
                    "sheets": body,
                    "password_hash": library.hash_password(password) if password else None,
                    "created_by": author.strip()[:40],
                    "created_at": now,
                    "updated_at": now,
                }
            )
            return library.summary_of(self._repo.library_row(new_id))
        self._library_row(pack_id, char_id, password)
        values: dict[str, Any] = {
            "name": title,
            "summary": summary,
            "sheets": body,
            "updated_at": now,
        }
        if new_password is not None:
            values["password_hash"] = library.hash_password(new_password) if new_password else None
        self._repo.update_character(char_id, **values)
        return library.summary_of(self._repo.library_row(char_id))

    def save_library_character(
        self,
        player_id: str,
        sheets: JsonValue,
        *,
        name: str = "",
        summary: str = "",
        char_id: str | None = None,
        password: str | None = None,
        new_password: str | None = None,
    ) -> LibraryCharacter:
        """在局里存进角色库：存到这一局的规则书下，创建者是玩家昵称。"""
        p = self.player(player_id)
        return self.save_to_library(
            self.game(p.game_id).rulepack_id,
            p.display_name,
            sheets,
            name=name,
            summary=summary,
            char_id=char_id,
            password=password,
            new_password=new_password,
        )

    def delete_library_character(self, pack_id: str, char_id: str, password: str | None) -> None:
        """从角色库删掉（设了密码的要密码）。已经拿进局里的是复制的，不受影响。"""
        self._library_row(pack_id, char_id, password)
        self._repo.delete_character(char_id)

    def submit_character(self, player_id: str, sheets: Sequence[SheetSubmission]) -> Event:
        with self._lock:
            p = self.player(player_id)
            g = self.game(p.game_id)
            if g.status != "characters":
                raise IllegalState("game.not_in_character_phase")
            # 通过了的也能在开局前改了重新提交：回到待审核，开局要等它再通过
            if self.identity_rules(g.id).options and self._identity_of(player_id, g.id) is None:
                raise IllegalState("identity.required_first")
            pack = self.rulepack(g.id)
            problems: list[Problem] = []
            counts: dict[str, int] = {}
            for s in sheets:
                counts[s.template] = counts.get(s.template, 0) + 1
            allowed = {pe.template for pe in pack.player_entities}
            for t in counts:
                if t not in allowed:
                    problems.append(
                        Problem(code="character.template_not_allowed", params={"template": t})
                    )
            for pe in pack.player_entities:
                n = counts.get(pe.template, 0)
                if not pe.min <= n <= pe.max:
                    problems.append(
                        Problem(
                            code="character.count",
                            params={
                                "template": pe.template,
                                "count": n,
                                "min": pe.min,
                                "max": pe.max,
                            },
                        )
                    )
            filled: list[JsonValue] = []
            # 旧版规则书下建的卡（角色库、导出的文件、草稿）：规则书删掉的字段直接丢掉，存下来的是新版
            raws = [
                self._rules.tidy_sheet(pack, x.template, x.sheet.model_dump(mode="json"))
                for x in sheets
            ]

            clock = self.sheet_clock(p.game_id)

            def peers_at(i: int) -> dict[str, JsonValue | None]:
                out: dict[str, JsonValue | None] = dict(clock)
                for j, other in enumerate(sheets):
                    if j != i:
                        out[other.template] = None if other.template in out else raws[j]
                return out

            for i, s in enumerate(sheets):
                raw = raws[i]
                try:
                    init = self._rules.init_sheet(pack, s.template, raw, peers_at(i))
                except ValidationFailed as e:
                    problems.append(Problem(code=e.code, path=f"sheets[{i}]", params=e.params))
                    continue
                for prob in self._rules.validate_sheet(
                    pack, s.template, init, peers_at(i), creation=True
                ):
                    problems.append(prob.model_copy(update={"path": f"sheets[{i}].{prob.path}"}))
                filled.append({"template": s.template, "sheet": init})
            if problems:
                raise ValidationFailed("character.invalid", problems)
            ev = NewEvent(
                type="character_submitted",
                actor=player_id,
                visibility=Visibility.to(player_id),
                payload={"sheets": filled},
            )
            submitted = self._events.append(g.id, 0, [ev])[0]
            # 一模一样的卡之前审核通过过（同一版规则书、同样的剧本公开部分和身份）：直接通过，不再让 KP 审
            comments = self._repo.approval(self._review_checksum(g, player_id, filled))
            if comments is not None:
                self._approve(player_id, comments, reused=True)
            return submitted

    def _review_checksum(self, g: Game, player_id: str, sheets: JsonValue) -> str:
        """审核结果取决于的全部东西的校验和：规则书版本、剧本公开部分（KP 审核时看的就是它）、身份、整套卡。"""
        body = {
            "rulepack": [g.rulepack_id, g.rulepack_version],
            "scenario": g.scenario_public,
            "identity": self._identity_of(player_id, g.id),
            "sheets": sheets,
        }
        raw = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def annotation_needed(self, player_id: str) -> bool:
        """卡通过了、这次通过以后还没标注过（由 KP 裁定的部分、别名、设定归属）。"""
        p = self.player(player_id)
        evs = self._events.view_for(
            p.game_id,
            player_id,
            types=["character_submitted", "character_approved", "character_annotated"],
        )
        return bool(evs) and evs[-1].type == "character_approved"

    def annotate_character(self, player_id: str, notes: Sequence[SheetNote]) -> Event:
        """KP 给通过了的卡补上标注：只填作者没写的栏（作者写了的不动），写进世界状态里的卡；整套卡另记一份给
        作者看（建角页面上能看到，开局前改了重交就是他确认过的）。找不到的卡和条目跳过。"""
        with self._lock:
            p = self.player(player_id)
            g = self.game(p.game_id)
            if not self.annotation_needed(player_id):
                raise IllegalState("character.not_annotatable")
            state = self._state(g.id)
            ids = [str(x) for x in _list(_obj(state.get("controls")).get(player_id))]
            subs = self.submitted_character(player_id)
            by_index = {n.index: n for n in notes}
            ops: list[PatchOp] = []
            sheets: list[JsonValue] = []
            for i, sub in enumerate(subs):
                note = by_index.get(i)
                eid = ids[i] if i < len(ids) else None
                ent = _obj(_obj(state.get("entities")).get(eid)) if eid else {}
                if note is not None and eid and ent:
                    merged = _annotated(_obj(ent.get("sheet")), note)
                    ops.append(PatchOp(op="replace", path=f"/entities/{eid}/sheet", value=merged))
                raw = sub.sheet.model_dump(mode="json")
                sheets.append(
                    {
                        "template": sub.template,
                        "sheet": _annotated(raw, note) if note is not None else raw,
                    }
                )
            evs: list[NewEvent] = []
            if ops:
                self._validated(g.id, state, ops)
                evs.append(self._patch_event(ops, cause="character_annotated", actor=KP))
            evs.append(
                NewEvent(
                    type="character_annotated",
                    actor=KP,
                    visibility=Visibility.to(player_id),
                    payload={"sheets": sheets},
                )
            )
            return self._events.append(g.id, 0, evs)[-1]

    def character_review_needed(self, player_id: str) -> bool:
        """交上来的卡还在等 KP 审（之前通过过的一模一样的卡已经直接通过了）。"""
        return self.character_status(player_id) == "submitted"

    def reject_character(self, player_id: str, comments: str) -> Event:
        with self._lock:
            p = self.player(player_id)
            if self.character_status(player_id) != "submitted":
                raise IllegalState("character.not_pending")
            ev = NewEvent(
                type="character_rejected",
                actor=KP,
                visibility=Visibility.to(player_id),
                payload={"comments": _text(comments, "comments")},
            )
            return self._events.append(p.game_id, 0, [ev])[0]

    def approve_character(self, player_id: str, comments: str = "") -> Event:
        """审核通过后实体进入世界状态（还没有位置，开场时确定）。这套卡记下来，以后原样再交就直接通过。"""
        return self._approve(player_id, comments)

    def _approve(self, player_id: str, comments: str, reused: bool = False) -> Event:
        with self._lock:
            p = self.player(player_id)
            g = self.game(p.game_id)
            if self.character_status(player_id) != "submitted":
                raise IllegalState("character.not_pending")
            subs = self.submitted_character(player_id)
            state = self._state(g.id)
            # 开局前改了卡重新通过的：换掉上次通过时建的那几个实体，不留下没人控制的旧角色
            old = [str(x) for x in _list(_obj(state.get("controls")).get(player_id))]
            ops: list[PatchOp] = [
                PatchOp(op="remove", path=f"/entities/{eid}")
                for eid in old
                if eid in _obj(state.get("entities"))
            ]
            ids = self._new_entity_ids(g.id, state, len(subs))
            for eid, s in zip(ids, subs, strict=True):
                ops.append(
                    PatchOp(
                        op="add",
                        path=f"/entities/{eid}",
                        value={
                            "template": s.template,
                            "pos": None,
                            "inside": None,
                            "sheet": s.sheet.model_dump(mode="json"),
                        },
                    )
                )
            ops.append(PatchOp(op="add", path=f"/controls/{player_id}", value=list(ids)))
            self._validated(g.id, state, ops)
            evs = [
                self._patch_event(ops, cause="character_approved", actor=ENGINE),
                NewEvent(
                    type="character_approved",
                    actor=KP,
                    visibility=Visibility.to(player_id),
                    payload={
                        "entities": list(ids),
                        "comments": comments,
                        **({"reused": True} if reused else {}),
                    },
                ),
            ]
            out = self._events.append(g.id, 0, evs)[-1]
            if not reused:
                sheets = self._events.view_for(g.id, player_id, types=["character_submitted"])
                checksum = self._review_checksum(g, player_id, sheets[-1].payload.get("sheets"))
                self._repo.remember_approval(checksum, comments, _now())
            return out

    def _new_entity_ids(self, game_id: str, state: State, n: int, prefix: str = "ent") -> list[str]:
        """新实体的编号：这一局从来没用过的（删掉的实体的编号也不复用，玩家手里它的代号不会安到新实体上）。"""
        used = set(_obj(state.get("entities")))
        for e in self._events.view_for(game_id, KP, types=["state_patch"]):
            for o in self._ops(e):
                parts = o.path.split("/")
                if o.op == "add" and len(parts) == 3 and parts[1] == "entities":
                    used.add(parts[2])
        out: list[str] = []
        i = 1
        while len(out) < n:
            cand = f"{prefix}_{i}"
            if cand not in used:
                out.append(cand)
                used.add(cand)
            i += 1
        return out

    def _sheet_upgrade_ops(self, pack: RulePack, state: State) -> list[PatchOp]:
        """按现在的规则书整理各实体的卡：去掉模板里已经没有的字段，补上新加的字段的初值。
        卡是审核通过时按当时的规则书存的；规则书改版后（加减了字段）开局，不整理就过不了状态校验。
        已有的字段原样保留。"""
        ops: list[PatchOp] = []
        for eid, raw in sorted(_obj(state.get("entities")).items()):
            ent = _obj(raw)
            tpl = pack.template(str(ent.get("template", "")))
            sheet = _obj(ent.get("sheet"))
            fields = _obj(sheet.get("fields"))
            if tpl is None or not sheet:
                continue
            known = {x.name for x in tpl.fields}
            kept = _obj(_obj(self._rules.tidy_sheet(pack, tpl.name, sheet)).get("fields"))
            try:
                filled = _obj(
                    _obj(self._rules.init_sheet(pack, tpl.name, {**sheet, "fields": kept})).get(
                        "fields"
                    )
                )
            except ValidationFailed:
                filled = kept
            base = f"/entities/{eid}/sheet/fields"
            ops += [
                PatchOp(op="remove", path=f"{base}/{k}") for k in sorted(fields) if k not in known
            ]
            ops += [
                PatchOp(op="add", path=f"{base}/{k}", value=v)
                for k, v in sorted(filled.items())
                if k not in fields
            ]
        return ops

    def start_game(self, game_id: str, opening: Opening) -> Round:
        """开场：KP 广播起始剧情，私发开场信息，确定初始位置；开启第 1 轮。"""
        with self._lock:
            g = self.game(game_id)
            if g.status != "characters":
                raise IllegalState("game.not_in_character_phase")
            players = self._active_players(game_id)
            if not players:
                raise IllegalState("game.no_players")
            pending = [p.id for p in players if self.character_status(p.id) != "approved"]
            if pending:
                raise IllegalState("game.characters_pending", players=list(pending))
            missing = [p.id for p in players if p.id not in opening.messages]
            if missing:
                raise ValidationFailed("opening.missing_message", players=list(missing))
            meta = scenario.kp_meta(g.scenario_kp)
            pack = self.rulepack(game_id)
            state = self._state(game_id)
            # 审核通过以后规则书改了版（例如重新开始整局时）：老卡先按现在的规则书整理
            ops: list[PatchOp] = self._sheet_upgrade_ops(pack, state)
            # 钟点：剧本的起始时刻是一天里的第几秒（公式里的 time / day 从这里算）
            start = scenario.start_clock(g.scenario_public)
            if start is not None:
                ops.append(PatchOp(op="replace", path="/clock", value=start))
            # 起了名字的地点先登记：NPC 和初始位置可以写这些名字
            place_ops, place_problems = self._place_ops(
                game_id, state, [*meta.places, *opening.places], "places"
            )
            if place_problems:
                raise ValidationFailed("opening.invalid_places", place_problems)
            ops += place_ops
            named = (
                places.of(self._world.apply(state, place_ops)) if place_ops else places.of(state)
            )
            named_state: State = {
                "places": {k: v.model_dump(mode="json") for k, v in named.items()}
            }
            for npc in meta.npcs:
                if npc.id in _obj(state.get("entities")):
                    raise ValidationFailed("opening.npc_id_taken", id=npc.id)
                sheet = self._rules.init_sheet(pack, npc.template, npc.sheet)
                if isinstance(sheet, dict):
                    sheet.setdefault("statuses", [])  # 和玩家的卡一样带着状态列表
                loc = self._resolve_place(game_id, npc.location, named)[0] if npc.location else None
                ops.append(
                    PatchOp(
                        op="add",
                        path=f"/entities/{npc.id}",
                        value={
                            "template": npc.template,
                            "pos": loc.pos.model_dump() if loc else None,
                            "inside": loc.inside if loc else None,
                            "sheet": sheet,
                        },
                    )
                )
            positions = self._initial_positions(game_id, state, meta, opening, named)
            # 玩家的角色开场时都要有位置（剧本指定的、KP 给的）：缺了就拒绝，KP 带着原因重写
            unplaced = sorted(
                str(eid)
                for p in players
                for eid in self.controlled(game_id, p.id)
                if eid not in positions
                and _obj(_obj(state.get("entities")).get(eid)).get("pos") is None
            )
            if unplaced:
                raise ValidationFailed(
                    "opening.missing_position", entities=cast(JsonValue, unplaced)
                )
            for eid, loc in sorted(positions.items()):
                ops.append(
                    PatchOp(op="replace", path=f"/entities/{eid}/pos", value=loc.pos.model_dump())
                )
                ops.append(PatchOp(op="replace", path=f"/entities/{eid}/inside", value=loc.inside))
            m = self._map(game_id)
            problems: list[Problem] = []
            npc_locs = {
                n.id: self._resolve_place(game_id, n.location, named)[0]
                for n in meta.npcs
                if n.location is not None
            }
            for eid, loc in sorted({**npc_locs, **positions}.items()):
                problems += self._check_location(m, eid, loc, f"positions.{eid}")
            if problems:
                raise ValidationFailed("opening.invalid_positions", problems)
            after = self._world.apply(state, ops) if ops else state
            # 公开的情报：剧本里写明公开的 NPC 字段，加上 KP 开场时公开说出的
            public = [
                *(PublicIntelIn(about=n.id, fields=n.public) for n in meta.npcs if n.public),
                *opening.public_intel,
            ]
            problems = adjv.check_public_intel(
                public,
                entities=set(_obj(after.get("entities"))),
                fields_of=lambda eid: self._field_names(pack, after, eid),
            )
            if problems:
                raise ValidationFailed("opening.invalid_intel", problems)
            self._validated(game_id, state, ops)
            evs: list[NewEvent] = (
                [self._patch_event(ops, cause="opening", actor=ENGINE)] if ops else []
            )
            evs.append(
                NewEvent(
                    type="broadcast",
                    actor=KP,
                    visibility=Visibility.public(),
                    payload={
                        "text": self._link_places(game_id, _text(opening.broadcast), named_state),
                        "anonymous": False,
                        "kind": "opening",
                    },
                )
            )
            for p in players:
                evs.append(
                    NewEvent(
                        type="pm_kp",
                        actor=KP,
                        visibility=Visibility.to(p.id),
                        payload={
                            "text": self._link_places(
                                game_id, _text(opening.messages[p.id]), named_state
                            ),
                            "from": "kp",
                            "kind": "opening",
                        },
                    )
                )
            evs.append(
                NewEvent(
                    type="round_opened",
                    actor=ENGINE,
                    visibility=Visibility.kp_only(),
                    payload={"round": 1, "game_seconds": 0},
                )
            )
            evs += self._public_intel_events(
                game_id, public, self._space_for(m, after, pack), 1, 0, named_state
            )
            self._events.append(game_id, 0, evs)
            self._repo.insert_round(
                Round(game_id=game_id, no=1, status="collecting", started_second=0)
            )
            self._repo.update_game(game_id, status="running", current_round=1)
            self._detect(game_id, 1)
            self._auras(game_id, 1)
            self._insights(game_id, 1)
            self._record_sightings(game_id, 1)
            self.refresh_handles(game_id)
            return self.round(game_id)

    def _initial_positions(
        self,
        game_id: str,
        state: State,
        meta: scenario.KpMeta,
        opening: Opening,
        named: Mapping[str, NamedPlace],
    ) -> dict[str, Location]:
        """剧本指定的初始位置优先（按身份 id 或玩家显示名），其余用 KP 在开场时给出的。"""
        controls = _obj(state.get("controls"))
        out: dict[str, Location] = {}
        for p in self._active_players(game_id):
            keys = [k for k in (self._identity_of(p.id, game_id), p.display_name) if k]
            spec = next(
                (meta.initial_positions[k] for k in keys if k in meta.initial_positions), None
            )
            loc = self._resolve_place(game_id, spec, named)[0] if spec is not None else None
            ents = controls.get(p.id)
            if loc is not None and isinstance(ents, list):
                for e in ents:
                    out[str(e)] = loc
        entities = set(_obj(state.get("entities"))) | {n.id for n in meta.npcs}
        for eid, loc in opening.positions.items():
            if eid not in entities:
                raise ValidationFailed("opening.unknown_entity", id=eid)
            out.setdefault(eid, loc)
        return out

    # ================= 行动期 =================

    def post_broadcast(self, game_id: str, actor: str, text: str, anonymous: bool = False) -> Event:
        g = self.game(game_id)
        if actor != KP:
            p = self.player(actor)
            if p.game_id != game_id or not p.active:
                raise Forbidden("player.not_in_game")
        if g.status == "ended" and actor != KP:
            raise IllegalState("game.ended")
        ev = NewEvent(
            type="broadcast",
            actor=actor,
            visibility=Visibility.public(),
            payload={"text": _text(text), "anonymous": bool(anonymous and actor != KP)},
        )
        return self._events.append(game_id, g.current_round, [ev])[0]

    def post_kp_chat(self, player_id: str, text: str, from_kp: bool = False) -> Event:
        """聊天框：写 pm_kp。它不是行动，不影响回合结算。"""
        p = self.player(player_id)
        g = self.game(p.game_id)
        ev = NewEvent(
            type="pm_kp",
            actor=KP if from_kp else player_id,
            visibility=Visibility.to(player_id),
            payload={
                "text": self._link_people(g.id, player_id, self._link_places(g.id, _text(text)))
                if from_kp
                else _text(text),
                "from": "kp" if from_kp else "player",
                "kind": "chat",
            },
        )
        return self._events.append(g.id, g.current_round, [ev])[0]

    def controlled(self, game_id: str, player_id: str) -> list[str]:
        ents = _obj(self._state(game_id).get("controls")).get(player_id)
        return [str(e) for e in ents] if isinstance(ents, list) else []

    def declare_action(self, player_id: str, text: str, intent: Intent) -> Event:
        """行动框：玩家已确认的行动声明。结算开始前可以重新提交来覆盖。"""
        with self._lock:
            p = self.player(player_id)
            g = self.game(p.game_id)
            if g.status != "running":
                raise IllegalState("game.not_running")
            r = self.round(g.id)
            self._rounds.transition(r.status, "declare")
            if intent.unresolved:
                raise ValidationFailed("action.unresolved_reference", refs=list(intent.unresolved))
            if not intent.items:
                raise ValidationFailed("action.empty")
            n = len(intent.items)
            if any(
                j < 0 or j >= n or j == k for k, it in enumerate(intent.items) for j in it.after
            ):
                raise ValidationFailed("action.bad_order")
            idle = set(self.free_entities(g.id, player_id))
            if not idle:
                raise IllegalState("action.busy")
            mine = set(self.controlled(g.id, player_id))
            # 玩家只能指代他认得的人（自己的、看见过的、此刻只感到气息的，见 names），不能凭实体 ID 猜
            entities = self.names(g.id, player_id).entities()
            m = self._map(g.id)
            problems: list[Problem] = []
            for i, item in enumerate(intent.items):
                for t in item.targets:
                    if t.kind == "feature" and (t.id is None or m.feature(t.id) is None):
                        problems.append(
                            Problem(
                                code="action.unknown_feature",
                                path=f"items[{i}]",
                                params={"id": t.id},
                            )
                        )
                if item.destination is not None:
                    problems += self._check_location(m, item.actor, item.destination, f"items[{i}]")
                    problems += self._check_air(
                        self._space(g.id), item.actor, item.destination, f"items[{i}]"
                    )
                    if item.actor in vehicles.table(self._state(g.id), "rides"):
                        # 坐在别人的车上：跟着驾驶者走，自己不能另外去哪（先下车）
                        problems.append(
                            Problem(
                                code="space.riding",
                                path=f"items[{i}]",
                                params={"entity": item.actor},
                            )
                        )
                    if item.actor in falls.falling(self._state(g.id)):
                        problems.append(
                            Problem(
                                code="space.falling",
                                path=f"items[{i}]",
                                params={"entity": item.actor},
                            )
                        )
            for i, item in enumerate(intent.items):
                if item.actor not in mine:
                    problems.append(
                        Problem(
                            code="action.actor_not_controlled",
                            path=f"items[{i}]",
                            params={"actor": item.actor},
                        )
                    )
                elif item.actor not in idle:
                    problems.append(
                        Problem(
                            code="action.actor_busy",
                            path=f"items[{i}]",
                            params={"actor": item.actor},
                        )
                    )
                for t in item.targets:
                    if t.kind == "entity" and t.id not in entities:
                        problems.append(
                            Problem(
                                code="action.unknown_target",
                                path=f"items[{i}]",
                                params={"id": t.id},
                            )
                        )
            visible = {e.seq for e in self._events.view_for(g.id, player_id)}
            for q in intent.quotes:
                if q not in visible:
                    problems.append(Problem(code="action.quote_not_visible", params={"seq": q}))
            if problems:
                raise ValidationFailed("action.invalid", problems)
            planned = plan_items(self._space(g.id), intent.items)
            items = [
                it.model_copy(update={"id": f"act_{r.no}_{player_id}_{i + 1}"})
                for i, it in enumerate(planned)
            ]
            stored = intent.model_copy(update={"items": tuple(items)})
            ev = NewEvent(
                type="action_declared",
                actor=player_id,
                visibility=Visibility.to(player_id),
                payload={
                    "text": _text(text),
                    "intent": stored.model_dump(mode="json", by_alias=True),
                },
            )
            return self._events.append(g.id, r.no, [ev])[0]

    def compose_intent(
        self, game_id: str, player_id: str, actions: Sequence[ComposedAction]
    ) -> Intent:
        """玩家在界面上点出来的行动直接变成意图，不经过 KP：移动（和他一起走的人同一组，耗时取最慢的）、
        用技能（耗时是施放时间，参数是玩家选的）。只能指挥自己的角色。"""
        own = set(self.controlled(game_id, player_id))
        state = self._state(game_id)
        pack = self.rulepack(game_id)
        m = self._map(game_id)
        items: list[ActionItem] = []
        for i, a in enumerate(actions):
            for who in (a.actor, *a.companions):
                if who not in own:
                    raise ValidationFailed("compose.not_yours", entity=who)
            if a.destination is not None:
                problems = self._check_location(m, a.actor, a.destination, f"actions[{i}]")
                space = self._space(game_id)
                rides = vehicles.table(space.state, "rides")
                for who in dict.fromkeys((a.actor, *a.companions)):
                    problems += self._check_air(space, who, a.destination, f"actions[{i}]")
                    if who in rides:
                        problems.append(
                            Problem(
                                code="space.riding", path=f"actions[{i}]", params={"entity": who}
                            )
                        )
                    if who in falls.falling(space.state):
                        problems.append(
                            Problem(
                                code="space.falling", path=f"actions[{i}]", params={"entity": who}
                            )
                        )
                if problems:
                    raise ValidationFailed("compose.bad_destination", problems)
                group = f"g{i}" if a.companions else None
                for who in dict.fromkeys((a.actor, *a.companions)):
                    items.append(
                        ActionItem(
                            actor=who,
                            verb="",
                            destination=a.destination,
                            roads=a.roads,
                            group=group,
                        )
                    )
            if a.entry:
                ent = self._entity(state, a.actor)
                template = str(ent.get("template", ""))
                sheet = _obj(
                    self._rules.full_sheet(
                        pack, template, ent.get("sheet"), peers_of(state, a.actor)
                    )
                )
                found = entry_refs.find(sheet, a.entry)
                if found is None:
                    raise NotFound("compose.unknown_entry", entity=a.actor, entry=a.entry)
                cfg = self._cfg(found[1])
                if cfg.reaction_only:
                    raise ValidationFailed("compose.reaction_only", entry=a.entry)
                if cfg.target == "single" and a.target is None:
                    raise ValidationFailed("use.needs_target", entity=a.actor, entry=a.entry)
                if a.target is not None and a.target.kind == "point" and cfg.shape is None:
                    # 对着地图上的一点用：只有范围技能可以（范围朝这一点展开）
                    raise ValidationFailed("use.not_area", entity=a.actor, entry=a.entry)
                targets = (a.target,) if a.target is not None and cfg.target == "single" else ()
                moving_first = any(
                    it.actor == a.actor and it.destination is not None for it in items
                )
                if targets and targets[0].kind == "entity" and targets[0].id and not moving_first:
                    # 不先移动就用：射程、看不看得见现在就查，玩家提交时就知道用不了（不用等到结算）
                    fields = dict(_obj(found[1].get("fields")))
                    peers = peers_of(state, a.actor)

                    def roll(text: str) -> DiceResult:
                        return self._rules.roll(
                            pack,
                            text,
                            self._dice.faces,
                            template,  # noqa: B023
                            sheet,  # noqa: B023
                            fields,  # noqa: B023
                            peers,  # noqa: B023
                        )

                    with contextlib.suppress(NotFound):
                        try:
                            self._reach_checks(
                                game_id, state, pack, a.actor, targets[0].id, cfg, roll, a.entry
                            )
                        except ValidationFailed as e:
                            if e.code in ("use.out_of_range", "use.not_perceived"):
                                raise
                items.append(
                    ActionItem(
                        actor=a.actor,
                        verb=a.entry,
                        targets=targets,
                        act_seconds=self.cast_seconds(game_id, a.actor, a.entry),
                        entry=a.entry,
                        params=dict(a.params),
                    )
                )
            if a.wait_seconds < 0:
                raise ValidationFailed("compose.bad_wait", seconds=a.wait_seconds)
            if a.wait_seconds > 0:
                # 没有动作、没有目的地、没有技能，只有耗时：原地待着（玩家写的那句话在声明原文里）
                items.append(ActionItem(actor=a.actor, verb="", act_seconds=a.wait_seconds))
        if not items:
            raise ValidationFailed("action.empty")
        return self.plan_intent(game_id, Intent(items=tuple(items)))

    def _kp_sets_params(self, game_id: str, entity_id: str, entry: str) -> bool:
        """这个技能有没有要 KP 按局面定的参数（这种由 KP 规划时自己用，引擎不自动用）。"""
        pack = self.rulepack(game_id)
        state = self._state(game_id)
        ent = self._entity(state, entity_id)
        template = str(ent.get("template", ""))
        sheet = _obj(
            self._rules.full_sheet(pack, template, ent.get("sheet"), peers_of(state, entity_id))
        )
        found = entry_refs.find(sheet, entry)
        if found is None:
            return False
        return any(p.by_kp for p in self._params_of(pack, found[0], found[1]))

    def _steps_due(self, game_id: str) -> list[tuple[str, Step, int]]:
        """本轮之内做完的、用了技能、这次规划里还没用掉的行动步骤（实体, 步骤, 做完的时刻）。"""
        r = self.round(game_id)
        now, end = self.round_window(game_id)
        done = {
            str(e.payload.get("item"))
            for e in self.current_attempt(game_id, r.no)
            if e.type == "entry_used" and e.payload.get("item")
        }
        out: list[tuple[str, Step, int]] = []
        for eid, act in sorted(self.activities(game_id).items()):
            t = act.start
            for st in act.steps:
                t += st.wait + st.move + st.act
                # 这一步在本轮里做完：结束时刻在本轮之内（本轮才开始的零耗时动作也算）
                in_round = now < t <= end or (t == now and act.start == now)
                if st.entry and in_round and st.item not in done:
                    out.append((eid, st, t))
        return out

    def _use_step(
        self, game_id: str, eid: str, st: Step, at: int, params: dict[str, float], reason: str
    ) -> dict[str, JsonValue] | None:
        """按玩家行动里的这一步用技能（对象、瞄的点是这一步的）；用不了返回原因。
        at 是这一步做完、技能放出去的时刻：射程、看不看得见、范围打到谁，都按那一刻各人所在的位置。"""
        assert st.entry is not None
        try:
            self.use_entry(
                game_id,
                eid,
                st.entry,
                st.targets[0] if st.targets else None,
                params,
                reason,
                item=st.item,
                aim=st.aim,
                at=at,
            )
        except (ValidationFailed, NotFound, IllegalState) as e:
            return {
                "source": eid,
                "entry": st.entry,
                "item": st.item,
                "code": e.code,
                "params": cast(JsonValue, dict(e.params)),
            }
        return None

    def _refused(self, game_id: str, refused: list[dict[str, JsonValue]]) -> None:
        if refused:
            ev = NewEvent(
                type="use_refused",
                actor=ENGINE,
                visibility=Visibility.kp_only(),
                payload={"refused": cast(JsonValue, refused)},
            )
            self._events.append(game_id, self.round(game_id).no, [ev])

    def auto_uses(self, game_id: str) -> list[dict[str, JsonValue]]:
        """结算开始时：本轮之内做完的、用了技能的行动步骤，由引擎执行这次使用（对象是这一步的第一个对象，
        参数是玩家选的），不用 KP 再声明。有要 KP 定的参数的技能留给 KP（见 use_declared）。用不了的（冷却、
        条件不满足、射程不够……）返回原因，给 KP 看。"""
        refused: list[dict[str, JsonValue]] = []
        for eid, st, at in self._steps_due(game_id):
            if st.entry is None or self._kp_sets_params(game_id, eid, st.entry):
                continue
            no = self._use_step(game_id, eid, st, at, dict(st.params), "玩家的行动")
            if no is not None:
                refused.append(no)
        self._refused(game_id, refused)
        return refused

    def use_declared(
        self,
        game_id: str,
        source: str,
        entry: str,
        kp_params: dict[str, float] | None,
        reason: str,
    ) -> bool:
        """KP 规划里声明的使用，正是玩家行动里点了、留给 KP 定参数的那一步：对象、瞄的点、玩家选的参数
        都照玩家的，KP 只补他定的参数。是这样的一步返回 True（用不了时记下原因给 KP 看）；不是返回 False。"""
        for eid, st, at in self._steps_due(game_id):
            if eid == source and st.entry == entry:
                no = self._use_step(
                    game_id, eid, st, at, {**(kp_params or {}), **st.params}, reason
                )
                self._refused(game_id, [no] if no is not None else [])
                return True
        return False

    def instant_ok(self, game_id: str, player_id: str, entity_id: str, entry: str) -> bool:
        """这个技能能不能当场生效：不耗时、只对自己、不掷骰、没有动静，此刻没有别的玩家察觉得到你。"""
        if entity_id not in self.controlled(game_id, player_id):
            return False
        if self.round(game_id).status != "collecting":
            return False
        pack = self.rulepack(game_id)
        state = self._state(game_id)
        ent = self._entity(state, entity_id)
        template = str(ent.get("template", ""))
        sheet = _obj(
            self._rules.full_sheet(pack, template, ent.get("sheet"), peers_of(state, entity_id))
        )
        found = entry_refs.find(sheet, entry)
        if found is None:
            return False
        cfg = self._cfg(found[1])
        if (
            cfg.target != "self"
            or cfg.rolls
            or cfg.noise.strip()
            or cfg.reaction_only
            or self.cast_seconds(game_id, entity_id, entry) > 0
        ):
            return False
        space = self._space(game_id)
        return not any(
            p.id != player_id and entity_id in space.player_perceived(p.id)
            for p in self._active_players(game_id)
        )

    def instant_use(
        self, game_id: str, player_id: str, entity_id: str, entry: str, params: dict[str, float]
    ) -> Event | None:
        """能当场生效的技能（见 instant_ok，例如开关灵体化）：现在就生效，不等本轮结算。
        不符合条件返回 None（照常作为行动交上去）。"""
        with self._lock:
            if not self.instant_ok(game_id, player_id, entity_id, entry):
                return None
            r = self.round(game_id)
            pack = self.rulepack(game_id)
            state = self._state(game_id)
            ent = self._entity(state, entity_id)
            template = str(ent.get("template", ""))
            sheet = _obj(
                self._rules.full_sheet(pack, template, ent.get("sheet"), peers_of(state, entity_id))
            )
            found = entry_refs.find(sheet, entry)
            if found is None:
                return None
            cfg = self._cfg(found[1])
            now = int(cast(int, state["game_seconds"]))
            used = self.use_entry(
                game_id, entity_id, entry, entity_id, params, "当场", instant=True
            )
            adj = Adjudication(outcomes=(), uses=(UseResult(seq=used.seq),))
            cur, ops, problems, _killers = self._use_ops(game_id, r.no, state, adj, now)
            if problems:
                raise ValidationFailed("use.instant_failed", problems)
            cur = self._validated(game_id, state, ops)
            for step in (vehicles.sync_ops, self._fall_sync):
                more = step(self._space_for(self._map(game_id), cur, pack))
                if more:
                    cur = self._validated(game_id, cur, more)
                    ops = [*ops, *more]
            after = self._entity(cur, entity_id)
            sheet_after = _obj(
                self._rules.full_sheet(pack, template, after.get("sheet"), peers_of(cur, entity_id))
            )
            on: bool | None = None
            hit = entry_refs.find(sheet_after, entry)
            if hit is not None and cfg.toggle.strip():
                v = self._value_on(
                    pack, cfg.toggle, template, sheet_after, hit[1], peers_of(cur, entity_id)
                )
                on = bool(v)
            evs: list[NewEvent] = []
            if ops:
                evs.append(self._patch_event(ops, cause="instant", actor=ENGINE))
            evs.append(
                NewEvent(
                    type="instant_used",
                    actor=ENGINE,
                    visibility=Visibility.to(player_id),
                    payload={
                        "name": self._entity_name(state, entity_id, pack),
                        "entry": entry,
                        "on": on,
                    },
                )
            )
            return self._events.append(game_id, r.no, evs)[-1]

    # ================= 交通工具：上车、下车、开车、停车 =================

    def _ride_space(self, game_id: str) -> Space:
        """上下车、开车停车只在收集行动的时候（当场生效，像开关灵体化一样）。"""
        g = self.game(game_id)
        if g.status != "running" or self.round(game_id).status != "collecting":
            raise IllegalState("ride.not_now")
        return self._space(game_id)

    def _ride_commit(self, game_id: str, space: Space, ops: list[PatchOp]) -> None:
        """写下上下车的修改，再让位置前后一致（乘客到驾驶者身边、车跟着驾驶者）。"""
        state = space.state
        ops = [*vehicles.ensure_tables(state), *ops]
        new = self._validated(game_id, state, ops)
        sync = vehicles.sync_ops(self._space_for(space.map, new, space.pack))
        if sync:
            new = self._validated(game_id, new, sync)
        fall = self._fall_sync(self._space_for(space.map, new, space.pack))
        if fall:
            self._validated(game_id, new, fall)
        r = self.round(game_id)
        self._events.append(
            game_id,
            r.no,
            [self._patch_event([*ops, *sync, *fall], cause="ride", actor=ENGINE)],
        )

    def _fall_sync(self, space: Space) -> list[PatchOp]:
        """在空中停不住的开始坠落，落了地、被接住的不再坠落（见 falls）。"""
        now = int(cast(int, space.state.get("game_seconds") or 0))
        return falls.sync_ops(space, now)[0]

    def respond_fall(self, game_id: str, player_id: str, entity_id: str, text: str) -> None:
        """坠落的角色的玩家写下怎么应对（KP 在下一次裁定里据此判）。收集行动时随时可以改。"""
        with self._lock:
            space = self._ride_space(game_id)
            if entity_id not in self.controlled(game_id, player_id):
                raise Forbidden("ride.not_yours")
            if entity_id not in falls.falling(space.state):
                raise IllegalState("fall.not_falling")
            text = text.strip()[:2000]
            op = PatchOp(op="add", path=f"/falling/{entity_id}/response", value=text)
            self._validated(game_id, space.state, [op])
            r = self.round(game_id)
            self._events.append(
                game_id, r.no, [self._patch_event([op], cause="fall", actor=ENGINE)]
            )

    def board(self, game_id: str, player_id: str, driver: str, passenger: str) -> None:
        """驾驶者带人上车（坐骑、车……）：自己的角色当场上来；盟友的角色先发邀请，那边点同意才上来。
        要离得够近、驾驶者此刻在开着什么、还有空位。"""
        with self._lock:
            space = self._ride_space(game_id)
            state = space.state
            mine = set(self.controlled(game_id, player_id))
            if driver not in mine:
                raise Forbidden("ride.not_yours")
            d = vehicles.driving(space, driver)
            if d is None:
                raise IllegalState("ride.not_driving")
            if passenger == driver or passenger not in space.entities:
                raise ValidationFailed("ride.bad_passenger")
            rides = vehicles.table(state, "rides")
            if passenger in rides or driver in rides:
                raise IllegalState("ride.already_riding")
            if vehicles.driving(space, passenger) is not None:
                raise IllegalState("ride.passenger_driving")
            if not vehicles.near(space, driver, passenger, vehicles.BOARD_RANGE):
                raise ValidationFailed("ride.too_far", reach=vehicles.BOARD_RANGE)
            offers = vehicles.table(state, "ride_offers")
            taken = len(vehicles.passengers(state, driver)) + sum(
                1 for p, x in offers.items() if x == driver and p != passenger
            )
            room = vehicles.seats(space, driver, d)
            if taken >= room:
                raise IllegalState("ride.full", seats=room)
            if passenger in mine:
                op = PatchOp(op="add", path=f"/rides/{passenger}", value=driver)
            else:
                other = space.owner.get(passenger)
                if other is None or not self.alliances(game_id).allied(player_id, other):
                    raise Forbidden("ride.not_ally")
                op = PatchOp(op="add", path=f"/ride_offers/{passenger}", value=driver)
            self._ride_commit(game_id, space, [op])

    def answer_ride(self, game_id: str, player_id: str, passenger: str, accept: bool) -> None:
        """盟友的上车邀请：同意就上车（再核对一遍距离和空位），不同意就作罢。"""
        with self._lock:
            space = self._ride_space(game_id)
            if passenger not in self.controlled(game_id, player_id):
                raise Forbidden("ride.not_yours")
            driver = vehicles.table(space.state, "ride_offers").get(passenger)
            if driver is None:
                raise NotFound("ride.no_offer")
            ops = [PatchOp(op="remove", path=f"/ride_offers/{passenger}")]
            if accept:
                d = vehicles.driving(space, driver)
                if d is None:
                    raise IllegalState("ride.not_driving")
                if not vehicles.near(space, driver, passenger, vehicles.BOARD_RANGE):
                    raise ValidationFailed("ride.too_far", reach=vehicles.BOARD_RANGE)
                if len(vehicles.passengers(space.state, driver)) >= vehicles.seats(
                    space, driver, d
                ):
                    raise IllegalState("ride.full", seats=vehicles.seats(space, driver, d))
                ops.append(PatchOp(op="add", path=f"/rides/{passenger}", value=driver))
            self._ride_commit(game_id, space, ops)

    def alight(self, game_id: str, player_id: str, passenger: str) -> None:
        """下车：乘客自己的玩家、或者驾驶者的玩家都可以让他下来，留在原地。在空中下车的开始坠落。"""
        with self._lock:
            space = self._ride_space(game_id)
            driver = vehicles.table(space.state, "rides").get(passenger)
            if driver is None:
                raise IllegalState("ride.not_riding")
            mine = set(self.controlled(game_id, player_id))
            if passenger not in mine and driver not in mine:
                raise Forbidden("ride.not_yours")
            self._ride_commit(game_id, space, [PatchOp(op="remove", path=f"/rides/{passenger}")])

    def drive(self, game_id: str, player_id: str, entity_id: str, vehicle_id: str) -> None:
        """坐进自己的一辆车的驾驶座：要在车旁边、会开这一种、车上没人在开、自己没在开别的或坐别人的车。"""
        with self._lock:
            space = self._ride_space(game_id)
            state = space.state
            if entity_id not in self.controlled(game_id, player_id):
                raise Forbidden("ride.not_yours")
            v = vehicles.vehicles_of(state).get(vehicle_id)
            if v is None or v.owner != player_id:
                raise NotFound("vehicle.not_found")
            if v.driver is not None:
                raise IllegalState("vehicle.taken")
            if entity_id in vehicles.table(state, "rides"):
                raise IllegalState("ride.already_riding")
            if vehicles.driving(space, entity_id) is not None:
                raise IllegalState("ride.passenger_driving")
            vdef = vehicles.kind_of(space, v.kind)
            if vdef is None:
                raise ValidationFailed("vehicle.unknown_kind", kind=v.kind)
            if not vehicles.can_drive(space, entity_id, vdef):
                raise IllegalState("vehicle.cannot_drive", kind=vdef.label or v.kind)
            ent = _obj(space.entities.get(entity_id))
            here = point_of(ent.get("pos"))
            inside = ent.get("inside")
            if (
                here is None
                or inside != v.inside
                or math.dist((here.x, here.y, here.z), (v.pos.x, v.pos.y, v.pos.z))
                > vehicles.DRIVE_RANGE
            ):
                raise ValidationFailed("ride.too_far", reach=vehicles.DRIVE_RANGE)
            ops = [
                PatchOp(op="add", path=f"/vehicles/{vehicle_id}/driver", value=entity_id),
                PatchOp(op="replace", path=f"/entities/{entity_id}/pos", value=v.pos.model_dump()),
            ]
            self._ride_commit(game_id, space, ops)

    def park(self, game_id: str, player_id: str, entity_id: str) -> None:
        """从驾驶座下来：车停在原地，车上的人也下来。在空中停不了车（车会掉下去）。"""
        with self._lock:
            space = self._ride_space(game_id)
            if entity_id not in self.controlled(game_id, player_id):
                raise Forbidden("ride.not_yours")
            vid = next(
                (k for k, v in vehicles.vehicles_of(space.state).items() if v.driver == entity_id),
                None,
            )
            if vid is None:
                raise IllegalState("ride.not_driving")
            if vehicles.airborne(space, entity_id):
                raise IllegalState("ride.in_air")
            ops = [PatchOp(op="add", path=f"/vehicles/{vid}/driver", value=None)]
            ops += [
                PatchOp(op="remove", path=f"/rides/{p}")
                for p in vehicles.passengers(space.state, entity_id)
            ]
            self._ride_commit(game_id, space, ops)

    def instant_ok_intent(self, game_id: str, player_id: str, intent: Intent) -> bool:
        """这份行动能不能当场出结果：KP 判断是几秒以内、只涉及自己的小事（intent.instant），
        引擎核对没有移动、对象只有自己的角色、用的技能都能当场生效，此刻没有别的玩家察觉得到他的角色。"""
        if not intent.instant or intent.conflict or intent.unresolved or not intent.items:
            return False
        if self.round(game_id).status != "collecting":
            return False
        own = set(self.controlled(game_id, player_id))
        for it in intent.items:
            if it.destination is not None or it.act_seconds > INSTANT_SECONDS:
                return False
            if it.actor not in own:
                return False
            if any(t.kind != "entity" or t.id not in own for t in it.targets):
                return False
            if it.entry and not self.instant_ok(game_id, player_id, it.actor, it.entry):
                return False
        actors = {it.actor for it in intent.items}
        space = self._space(game_id)
        return not any(
            p.id != player_id and actors & space.player_perceived(p.id)
            for p in self._active_players(game_id)
        )

    def apply_instant_result(
        self,
        game_id: str,
        player_id: str,
        intent: Intent,
        result: str,
        ops: Sequence[PatchOp],
        action_text: str = "",
    ) -> Event:
        """当场出结果：先执行行动里用的技能（按规则书的脚本），再写 KP 给的结果和状态变化。
        状态变化只能改这个玩家自己的角色，不能改位置，不推进时间。"""
        with self._lock:
            if not self.instant_ok_intent(game_id, player_id, intent):
                raise IllegalState("action.not_instant")
            own = set(self.controlled(game_id, player_id))
            state = self._state(game_id)
            problems = adjv.check_patch_paths(ops, set(_obj(state.get("entities"))), own)
            for i, op in enumerate(ops):
                for path in [op.path] + ([op.from_] if op.from_ else []):
                    parts = path.split("/")
                    if len(parts) < 3 or parts[1] != "entities" or parts[2] not in own:
                        problems.append(
                            Problem(
                                code="instant.not_own",
                                path=f"state_patch[{i}]",
                                params={"path": path},
                            )
                        )
            if problems:
                raise ValidationFailed("instant.invalid", problems)
            self._validated(game_id, state, ops)  # 先整体校验，再执行技能
            for it in intent.items:
                if it.entry:
                    self.instant_use(game_id, player_id, it.actor, it.entry, dict(it.params))
            r = self.round(game_id)
            state = self._state(game_id)
            evs: list[NewEvent] = []
            if ops:
                self._validated(game_id, state, ops)
                evs.append(self._patch_event(ops, cause="instant", actor=KP))
            evs.append(
                NewEvent(
                    type="instant_result",
                    actor=KP,
                    visibility=Visibility.to(player_id),
                    payload={
                        "text": self._link_people(
                            game_id, player_id, self._link_places(game_id, _text(result))
                        ),
                        "action": _text(action_text),
                    },
                )
            )
            return self._events.append(game_id, r.no, evs)[-1]

    def plan_intent(self, game_id: str, intent: Intent) -> Intent:
        """给解析出的意图算上移动耗时（确认框显示用）。"""
        items = plan_items(self._space(game_id), intent.items)
        return intent.model_copy(update={"items": tuple(items)})

    def activities(self, game_id: str) -> dict[str, Activity]:
        return activities_of(self._state(game_id).get("activities"))

    def round_window(self, game_id: str) -> tuple[int, int]:
        """本轮的时间段（秒）：开始时刻和引擎定下的结束时刻。"""
        now = int(cast(int, self._state(game_id)["game_seconds"]))
        end = self.round(game_id).ended_second
        return now, end if end is not None else now

    def outcome_required(self, game_id: str) -> list[str]:
        """本轮必须有结果的玩家：行动在本轮结束前做完了、或本轮没有行动的。"""
        _, end = self.round_window(game_id)
        acts = self.activities(game_id)
        out: list[str] = []
        for p in self._active_players(game_id):
            ents = self.controlled(game_id, p.id)
            if ents and any(e not in acts or acts[e].end <= end for e in ents):
                out.append(p.id)
        return out

    def overhearers(self, game_id: str) -> dict[str, list[str]]:
        """本轮说过话的对话，各被哪些旁人听到：离任一方的直线距离不超过旁人自己的 hear_distance。

        不管墙，不分清楚和模糊：听到的就是全部内容，由 KP 在反馈里转述。对话发生在本轮开始的时刻。
        """
        r = self.round(game_id)
        space = self._space(game_id)
        out: dict[str, list[str]] = {}
        for t in self.talks(game_id):
            if t.round_no != r.no or not t.messages:
                continue
            speakers = [space.bodies[e].pos for e in (t.a_entity, t.b_entity) if e in space.bodies]
            heard: list[str] = []
            for eid, body in sorted(space.bodies.items()):
                if eid in (t.a_entity, t.b_entity):
                    continue
                try:
                    reach = space.derived(eid, "hear_distance")
                except ValidationFailed:
                    continue
                if any(self._spatial.distance(body.pos, p) <= reach + 1e-6 for p in speakers):
                    heard.append(eid)
            if heard:
                out[t.id] = heard
        return out

    def outcome_reasons(self, game_id: str) -> dict[str, list[str]]:
        """给 KP：本轮哪些玩家必须有结果、为什么（裁定之前按进行中的行动推到本轮结束的位置预先算好，
        KP 不用自己猜）：action_done 行动做完了或没有行动；perception_changed 感知范围里的人变了；
        overheard 旁听到了对话；contact 途中新察觉到了某人（见 contacts）；charge 察觉到有人在蓄力
        （见 charges_seen，下一轮回合会等他决定怎么应对）。
        KP 另外移动别人、改了谁的角色卡时，引擎在校验时还会再要求。"""
        out: dict[str, list[str]] = {}
        for pid in self.outcome_required(game_id):
            out.setdefault(pid, []).append("action_done")
        start, end = self._round_spaces(game_id)
        heard = {e for ents in self.overhearers(game_id).values() for e in ents}
        met = self._contact_observers(game_id)
        charged = self._charge_observers(game_id)
        for p in self._active_players(game_id):
            mine = set(self.controlled(game_id, p.id))
            if mine & met:
                out.setdefault(p.id, []).append("contact")
            if mine & charged:
                out.setdefault(p.id, []).append("charge")
            if any(
                set(start.perceived_by(e)) != set(end.perceived_by(e))
                or perceived_placements(start, e) != perceived_placements(end, e)
                for e in mine
            ):
                out.setdefault(p.id, []).append("perception_changed")
            if mine & heard:
                out.setdefault(p.id, []).append("overheard")
        return out

    def _charge_observers(self, game_id: str) -> set[str]:
        """本轮察觉到有人在蓄力的实体。"""
        now, end = self.round_window(game_id)
        return {c.observer for c in self._charges_seen(game_id, now, end)}

    def _contact_observers(self, game_id: str) -> set[str]:
        """本轮途中新察觉到了某人的实体。"""
        now, end = self.round_window(game_id)
        return {s.observer for s in self._new_contacts(game_id, now, end)}

    def _met_during(self, game_id: str) -> set[tuple[str, str]]:
        """本轮途中任何时刻察觉得到过的（观察者, 对象）。"""
        now, end = self.round_window(game_id)
        return {(s.observer, s.target) for s in self._spans(game_id, now, end)}

    def _round_spaces(self, game_id: str) -> tuple[Space, Space]:
        """本轮开始时的空间，和按进行中的行动推到本轮结束位置的空间。"""
        state = self._state(game_id)
        pack = self.rulepack(game_id)
        m = self._map(game_id)
        after = self._state_at(game_id, state, self.round_window(game_id)[1])
        start = self._space_for(m, state, pack)
        end = self._space_for(m, after, pack) if after is not state else start
        return start, end

    def _round_found(self, game_id: str) -> dict[tuple[str, str], float]:
        """本轮途中补掷侦查成功的：(观察者, 目标) -> 发现的时刻（掷骰在定本轮结束时刻时就记进了日志）。"""
        r = self.round(game_id)
        out: dict[tuple[str, str], float] = {}
        for ev in self._events.view_for(game_id, KP, types=["dice_roll"], round_no=r.no):
            p = ev.payload
            if p.get("reason") != ROUTE_SEARCH or not p.get("level"):
                continue
            at = p.get("at")
            if isinstance(at, int | float):
                out[(str(p.get("entity")), str(p.get("against")))] = float(at)
        return out

    def _spans(self, game_id: str, now: int, end: int) -> list[Span]:
        """now 到 end 之间谁在什么时候、通过哪个通道察觉得到谁（按进行中的行动的路线连续地算，见 contacts）。"""
        state = self._state(game_id)
        found = self._round_found(game_id)
        key = (game_id, self._state_cache[game_id][0], now, end, frozenset(found.items()))
        hit = self._span_cache.get(key)
        if hit is None:
            space = self._space(game_id)
            acts = self._moving(state, self.activities(game_id))
            moving = {e for e, a in acts.items() if any(s.to is not None for s in a.steps)}
            trs = round_tracks(space, acts, now, end)
            hit = perceived_spans(space, trs, lambda e: self._dead(state, e), moving, found)
            if len(self._span_cache) > 64:
                self._span_cache.clear()
            self._span_cache[key] = hit
        return hit

    def _new_contacts(self, game_id: str, now: int, end: int) -> list[Span]:
        """途中新察觉到的（本轮开始时没察觉到）：至少一方是玩家的角色；这一方最近 CONTACT_COOLDOWN 秒里
        已经掌握过对方位置的不算（在感知范围边缘进进出出的，不一次次地切开回合）。"""
        state = self._state(game_id)
        owner = {
            str(e): pid
            for pid, ents in _obj(state.get("controls")).items()
            for e in (ents if isinstance(ents, list) else [])
        }
        out: list[Span] = []
        for s in self._spans(game_id, now, end):
            if s.start <= now + 1e-6 or (s.observer not in owner and s.target not in owner):
                continue
            last = sightings.stamps(state, s.target).get(sightings.side_of(state, s.observer))
            if last is not None and last >= s.start - CONTACT_COOLDOWN:
                continue
            out.append(s)
        return out

    def contacts(self, game_id: str) -> list[dict[str, JsonValue]]:
        """给 KP：本轮途中新察觉到的人：谁（observer）从第几秒到第几秒（游戏内秒）察觉得到谁（target）。
        玩家的角色看到了别人，也包括 NPC 看到了玩家的角色（NPC 可能因此做出反应）。"""
        now, end = self.round_window(game_id)
        return [
            {
                "observer": s.observer,
                "target": s.target,
                "channel": s.channel,
                "from": round(s.start, 1),
                "to": round(min(s.end, end), 1),
            }
            for s in self._new_contacts(game_id, now, end)
        ]

    def _charges_seen(self, game_id: str, now: int, end: int) -> list[ChargeSeen]:
        """now 到 end 之间察觉到别人开始蓄力的：行动里有施放时间、用在别人身上或范围的技能，施放的时候（还没放出去）
        被别人感知得到。至少一方是玩家的角色，同一个玩家的角色之间不算。每个观察者对每一次蓄力只算一次：
        以前的轮里已经察觉过的（charges_seen 记录）不再算。按时刻先后。"""
        state = self._state(game_id)
        pack = self.rulepack(game_id)
        owner = {
            str(e): pid
            for pid, ents in _obj(state.get("controls")).items()
            for e in (ents if isinstance(ents, list) else [])
        }
        told = {
            (str(_obj(x).get("observer")), str(_obj(x).get("item")))
            for ev in self._events.view_for(game_id, KP, types=["charges_seen"])
            for x in _list(ev.payload.get("seen"))
        }
        windows: list[tuple[str, Step, int, int]] = []
        for eid, act in sorted(self.activities(game_id).items()):
            t = act.start
            for st in act.steps:
                t0 = t + st.wait + st.move
                t = t0 + st.act
                if not st.entry or st.act <= 0 or t <= now or t0 > end:
                    continue
                found = self._entry_on(state, pack, eid, st.entry)
                cfg = self._cfg(found[4]) if found is not None else None
                if cfg is not None and (cfg.target == "single" or cfg.shape is not None):
                    windows.append((eid, st, t0, t))
        if not windows:
            return []
        best: dict[tuple[str, str], ChargeSeen] = {}
        for s in self._spans(game_id, now, end):
            for eid, st, t0, t1 in windows:
                if s.target != eid or s.observer == eid or (s.observer, st.item) in told:
                    continue
                mine, theirs = owner.get(s.observer), owner.get(eid)
                if (mine is None and theirs is None) or mine == theirs:
                    continue
                # 察觉的那一刻：蓄力已经开始、还没放出去，那时感知得到，在本轮之内（本轮可以长 0 秒）
                at = max(s.start, float(t0), float(now))
                if at >= t1 or at > s.end or at > end:
                    continue
                key = (s.observer, st.item)
                old = best.get(key)
                if old is None or at < old.at:
                    best[key] = ChargeSeen(s.observer, eid, st.item, st.entry or "", at, s.channel)
        return sorted(best.values(), key=lambda c: (c.at, c.observer, c.item))

    def charges_seen(self, game_id: str) -> list[dict[str, JsonValue]]:
        """给 KP：本轮察觉到有人在蓄力的：谁（observer）在第几秒察觉到谁（source）在为哪个技能蓄力。
        察觉到的人只知道对方在蓄力，不知道朝哪里、对谁；玩家的角色由引擎通知，NPC 由你决定他怎么反应。"""
        now, end = self.round_window(game_id)
        return [
            {"observer": c.observer, "source": c.source, "entry": c.entry, "at": round(c.at, 1)}
            for c in self._charges_seen(game_id, now, end)
        ]

    def _search_on_the_way(self, game_id: str, round_no: int, now: int, end: int) -> int:
        """途中补掷侦查（见 contacts.search_chances）：按最近点的时刻先后掷，成功就是一次碰面，回合切在那一刻；
        最近点落在切点之后的，这一轮不掷。掷骰记进日志（reason=route_search，at 是最近点的时刻）。返回本轮结束时刻。"""
        state = self._state(game_id)
        space = self._space(game_id)
        pack = self.rulepack(game_id)
        acts = self._moving(state, self.activities(game_id))
        moving = {e for e, a in acts.items() if any(s.to is not None for s in a.steps)}
        trs = round_tracks(space, acts, now, end)
        chances: list[SearchChance] = search_chances(
            space, trs, lambda e: self._dead(state, e), moving, now
        )
        evs: list[NewEvent] = []
        for c in chances:
            if c.at > end:
                break
            ent = _obj(space.entities.get(c.observer))
            tpl = pack.template(str(ent.get("template", "")))
            if tpl is None or not tpl.search.strip():
                continue
            try:
                roll = self._rules.roll(
                    pack,
                    tpl.search,
                    self._dice.faces,
                    tpl.name,
                    ent.get("sheet"),
                    None,
                    peers_of(state, c.observer),
                    None,
                    {"distance": c.distance},
                )
            except ValidationFailed:
                continue
            ok = roll.total >= c.need
            evs.append(
                self._dice_event(
                    roll,
                    ROUTE_SEARCH,
                    {
                        "check": "search",
                        "entity": c.observer,
                        "against": c.target,
                        "target": c.need,
                        "level": 1 if ok else 0,
                        "at": round(c.at, 3),
                        "distance": round(c.distance, 1),
                    },
                )
            )
            if ok:
                end = min(end, max(now + 1, math.ceil(c.at - 1e-6)))
        if evs:
            self._events.append(game_id, round_no, evs)
        return end

    def perceived_at_end(self, game_id: str) -> dict[str, dict[str, list[str]]]:
        """给 KP：本轮结束时每个角色察觉得到的别人（按进行中的行动推到的位置）：玩家的角色（同一个玩家的
        角色不列）和 NPC 都有。sight 是看得见的，presence 是只感到气息的（看不见），new 是本轮新察觉到的。
        KP 据此写谁见到了谁、谁只是感到了气息（只感到气息的不能写外观）；NPC 只能对他察觉得到的人
        做出反应（看不见的人他不知道在场）。不用 KP 自己从坐标和状态推。"""
        start, end = self._round_spaces(game_id)
        out: dict[str, dict[str, list[str]]] = {}

        def entry(e: str, skip: set[str]) -> dict[str, list[str]]:
            seen = set(end.sees(e)) - skip
            sensed = set(end.senses(e)) - skip - seen
            new = (seen | sensed) - set(start.perceived_by(e))
            return {"sight": sorted(seen), "presence": sorted(sensed), "new": sorted(new)}

        for p in self._active_players(game_id):
            mine = set(self.controlled(game_id, p.id))
            for e in sorted(mine):
                out[e] = entry(e, mine)
        for e in sorted(x for x in end.bodies if x not in end.owner):
            out[e] = entry(e, {e})
        return out

    def positions_at_end(self, game_id: str) -> dict[str, Location]:
        """进行中的行动在本轮结束时刻把各实体带到的位置（KP 没有另行安排时）。"""
        return self.positions_at(game_id, self.round_window(game_id)[1])

    def positions_at(self, game_id: str, t: float) -> dict[str, Location]:
        """进行中的行动在 t 时刻把各实体带到的位置（只列有行动的实体）。"""
        state = self._state(game_id)
        ents = _obj(state.get("entities"))
        out: dict[str, Location] = {}
        for eid, act in self._moving(state, self.activities(game_id)).items():
            ent = _obj(ents.get(eid))
            pos = point_of(ent.get("pos"))
            inside = ent.get("inside")
            here = (
                Location(pos=pos, inside=inside if isinstance(inside, str) else None)
                if pos
                else None
            )
            loc = location_at(act, t, here)
            if loc is not None:
                out[eid] = loc
        return out

    def _state_at(self, game_id: str, state: State, t: float) -> State:
        """state 里的各实体换到进行中的行动在 t 时刻把它们带到的位置（只用来算，不写回）。"""
        ops: list[PatchOp] = []
        for eid, loc in sorted(self.positions_at(game_id, t).items()):
            ops.append(
                PatchOp(op="replace", path=f"/entities/{eid}/pos", value=loc.pos.model_dump())
            )
            ops.append(PatchOp(op="replace", path=f"/entities/{eid}/inside", value=loc.inside))
        return self._world.apply(state, ops) if ops else state

    def scenery(self, game_id: str, player_id: str) -> list[str]:
        """写反馈用的景物素材，只作氛围：本轮结束时的钟点；这个玩家每个角色本轮沿途经过的、
        结束时身处或身旁的有名字的地物。全部取自地图（谁都看得到的街道和建筑），不含任何人。"""
        with self._lock:
            state = self._state(game_id)
            space = self._space(game_id)
            m = self._map(game_id)
            pack = self.rulepack(game_id)
            now, end = self.round_window(game_id)
            lines = [f"本轮结束时：{clock_text(state, end)}"]
            acts = self._moving(state, self.activities(game_id))

            def named(p: Point) -> list[MapFeature]:
                hit = self._spatial.within(m, space.changes, [], p, SCENERY_RADIUS)
                return [f for fid in hit.features if (f := m.feature(fid)) is not None and f.name]

            def pick(feats: list[MapFeature], skip: str = "") -> str:
                """街道、公园、水边、地标在前（按经过的顺序），建筑只取前几个：写字楼一多就成了噪声。"""
                names = list(dict.fromkeys(f.name for f in feats if f.name != skip))
                kinds = {f.name: f.kind for f in feats}
                open_ = [x for x in names if kinds[x] != "building"][:SCENERY_NAMES]
                built = [x for x in names if kinds[x] == "building"][:SCENERY_BUILDINGS]
                return "、".join(open_ + built)

            # 同一段路、同一个地方的几个角色合成一行
            rows: dict[str, list[str]] = {}
            for eid in self.controlled(game_id, player_id):
                ent = _obj(space.entities.get(eid))
                pos = point_of(ent.get("pos"))
                if pos is None:
                    continue
                inside = ent.get("inside")
                here = Location(pos=pos, inside=inside if isinstance(inside, str) else None)
                act = acts.get(eid)
                passed: list[MapFeature] = []
                last = here
                if act is not None:
                    last = location_at(act, end, here) or here
                    # 沿本轮走过的整条折线找两侧的地物（按经过的先后），不按时间取点
                    tr = track_of(act, here, now, end)
                    if tr is not None:
                        passed = [
                            f
                            for fid in self._spatial.along(m, tr.points, SCENERY_RADIUS)
                            if (f := m.feature(fid)) is not None and f.name
                        ]
                at = m.feature(last.inside) if last.inside else None
                who = self._entity_name(state, eid, pack)
                moved = act is not None and any(st.to for st in act.steps)
                if moved and (route := pick(passed)):
                    rows.setdefault(f"沿途经过：{route}", []).append(who)
                where = f"在{at.name or '一栋建筑'}里" if at is not None else "在户外"
                near = pick(named(last.pos), at.name if at else "")
                rows.setdefault(
                    f"本轮结束时{where}" + (f"，身旁有：{near}" if near else ""), []
                ).append(who)
            lines += [f"{'、'.join(who)} {text}" for text, who in rows.items()]
            return lines

    def intent_seconds(self, game_id: str, intent: Intent) -> int:
        """整份行动做完要多久（各角色里最长的；出发前做的、边走边做的按执行顺序算）。"""
        return total_seconds(self._space(game_id), intent.items)

    def travel_left(self, game_id: str) -> dict[str, tuple[float, int]]:
        """本轮结束时还在路上的实体：离这次行动最后的目的地还有多少米、还要走多少秒。"""
        _, end = self.round_window(game_id)
        out: dict[str, tuple[float, int]] = {}
        for eid, act in self._moving(self._state(game_id), self.activities(game_id)).items():
            left = travel_left(act, end)
            if left is not None:
                out[eid] = left
        return out

    def travel_times(
        self, game_id: str, player_id: str, to: Point, roads: bool = True
    ) -> dict[str, tuple[int | None, bool]]:
        """该玩家每个实体从现在的位置到 to（地面高度）要几秒、是不是飞过去。走不了的是 None。
        roads：走路时沿路走。坐在别人车上的按驾驶者算（跟着他走）。"""
        space = self._space(game_id)
        rides = vehicles.table(space.state, "rides")
        out: dict[str, tuple[int | None, bool]] = {}
        for who in self.controlled(game_id, player_id):
            eid = rides.get(who, who)
            body = space.bodies.get(eid)
            if body is None:
                out[who] = (None, False)
                continue
            try:
                out[who] = travel_seconds(
                    space, eid, Location(pos=body.pos, inside=body.inside), Location(pos=to), roads
                )
            except ValidationFailed:
                out[who] = (None, False)
        return out

    def routes(self, game_id: str, player_id: str) -> dict[str, list[Point]]:
        """该玩家每个正在移动的实体还要走的路线：从他的时间点所在的位置起，经过的拐点，到这次行动最后的目的地。"""
        state = self._state(game_id)
        t = self.player_seconds(game_id, player_id)
        out: dict[str, list[Point]] = {}
        acts = self._moving(state, self.activities(game_id))
        for eid in self.controlled(game_id, player_id):
            act = acts.get(eid)
            if act is None or not any(s.to is not None for s in act.steps):
                continue
            ent = _obj(_obj(state.get("entities")).get(eid))
            pos = point_of(ent.get("pos"))
            inside = ent.get("inside")
            here = (
                Location(pos=pos, inside=inside if isinstance(inside, str) else None)
                if pos
                else None
            )
            now = location_at(act, t, here)
            ahead = [loc.pos for wt, loc, _ in waypoints(act, here) if wt > t]
            pts = ([now.pos] if now is not None else []) + ahead
            if len(pts) >= 2:
                out[eid] = pts
        return out

    def preview_route(
        self,
        game_id: str,
        player_id: str,
        entity_id: str,
        to: Location,
        start: Location | None = None,
        roads: bool = True,
    ) -> tuple[list[Point], int, bool]:
        """还没提交的一段移动会怎么走：从 start（不给是现在的位置；计划里的上一个停靠点）到 to 的折线、
        耗时、飞不飞。roads：走路时沿路走。走不了的抛 ValidationFailed。"""
        if entity_id not in self.controlled(game_id, player_id):
            raise ValidationFailed("compose.not_yours", entity=entity_id)
        space = self._space(game_id)
        body = space.bodies.get(entity_id)
        if body is None:
            return [], 0, False
        start = start or Location(pos=body.pos, inside=body.inside)
        r = plan_route(space, entity_id, start, to, roads)
        return [start.pos, *r.path, to.pos], r.seconds, r.fly

    def fly_ceiling(self, game_id: str, entity_id: str) -> float:
        """此刻主动飞行能飞到的最高高度（米，相对地面）；0 是不能飞。"""
        return fly_ceiling(self._space(game_id), entity_id)

    def entity_name(self, game_id: str, entity_id: str) -> str:
        return self._entity_name(self._state(game_id), entity_id, self.rulepack(game_id))

    def idle_entities(self, game_id: str, player_id: str) -> list[str]:
        """该玩家控制的、没有进行中行动的实体。"""
        busy = self.activities(game_id)
        return [e for e in self.controlled(game_id, player_id) if e not in busy]

    def declarations(self, game_id: str, round_no: int | None = None) -> dict[str, Event]:
        """本轮每个玩家最新的一份已确认行动声明。"""
        n = round_no if round_no is not None else self.game(game_id).current_round
        out: dict[str, Event] = {}
        for e in self._events.view_for(game_id, KP, types=["action_declared"], round_no=n):
            if e.actor is not None:
                out[e.actor] = e
        return out

    def required_players(self, game_id: str) -> list[str]:
        """需要提交行动的玩家：有效，且至少一个实体没有进行中的行动；还有上一轮察觉到有人在蓄力的。
        没有这样的玩家（大家的行动都还在进行，只是有人收到了通知）时，回合等能改主意的玩家：
        他们重新安排，或者说一声“照原样继续”（carry_on）。"""
        active = self._active_players(game_id)
        idle = [p.id for p in active if self.idle_entities(game_id, p.id)]
        # 上一轮察觉到有人在蓄力的：回合一定等他决定（重新安排或照原样继续），不然他来不及应对
        alerted = [p.id for p in active if p.id not in idle and self._alerted(game_id, p.id)]
        if idle or alerted:
            return idle + alerted
        return [p.id for p in active if self.may_change(game_id, p.id)]

    def _alerted(self, game_id: str, player_id: str) -> bool:
        """上一轮察觉到有人在蓄力、这一轮能改主意的玩家。"""
        if not self.may_change(game_id, player_id):
            return False
        r = self.round(game_id)
        return any(
            e.payload.get("round") == r.no - 1
            for e in self._events.view_for(game_id, player_id, types=["charge_noticed"])
        )

    def carry_on(self, player_id: str) -> Event:
        """能改主意的玩家决定不改：行动照原样继续。记成一份没有条目的行动声明（结算时不替换任何行动），
        回合等他时就不用再等了。"""
        with self._lock:
            p = self.player(player_id)
            g = self.game(p.game_id)
            if g.status != "running":
                raise IllegalState("game.not_running")
            r = self.round(g.id)
            self._rounds.transition(r.status, "declare")
            if not self.may_change(g.id, player_id):
                raise IllegalState("action.cannot_carry_on")
            ev = NewEvent(
                type="action_declared",
                actor=player_id,
                visibility=Visibility.to(player_id),
                payload={
                    "text": "",
                    "intent": Intent(items=()).model_dump(mode="json", by_alias=True),
                    "carry_on": True,
                },
            )
            return self._events.append(g.id, r.no, [ev])[0]

    def submitted_count(self, game_id: str) -> tuple[int, int]:
        req = self.required_players(game_id)
        decl = self.declarations(game_id)
        return sum(1 for p in req if p in decl), len(req)

    def ready_to_close(self, game_id: str) -> bool:
        g = self.game(game_id)
        if g.status != "running" or self.round(game_id).status != "collecting":
            return False
        done, total = self.submitted_count(game_id)
        return total > 0 and done == total and not self.active_talks(game_id)

    # ================= 对话模式 =================

    _TALK_TYPES: tuple[EventType, ...] = (
        "talk_invited",
        "talk_accepted",
        "talk_declined",
        "talk_message",
        "talk_ended",
    )

    def npc_knowledge(
        self, game_id: str, npc: str, except_talk: str | None = None
    ) -> dict[str, JsonValue]:
        """扮演 NPC 时给它的“他自己知道的”，由引擎按实际发生过的事算出来（不靠剧本）：现在的钟点；
        他掌握过位置的人（亲眼见到或被人告知）的外观、最近一次的时刻、此刻在不在跟前；他之前和谁当面
        说过什么。不含名字和身份：别人自己说出口的，才在对话的原话里。"""
        with self._lock:
            state = self._state(game_id)
            space = self._space(game_id)
            pack = self.rulepack(game_id)
            now = int(cast(int, state.get("game_seconds", 0)))
            here = sightings.perceived(space, npc) if npc in space.bodies else set[str]()
            seen: list[JsonValue] = []
            for eid in sorted(space.entities):
                if eid == npc:
                    continue
                last = sightings.stamps(state, eid).get(npc)
                if last is None and eid not in here:
                    continue
                sensed_only = eid in here and npc in space.bodies and eid not in space.sees(npc)
                item: dict[str, JsonValue] = {
                    "looks": PRESENCE_ONLY if sensed_only else self._appearance(state, pack, eid),
                    "last_seen": clock_text(state, now if eid in here else cast(int, last)),
                    "here_now": eid in here,
                }
                if eid in here:
                    d = self._spatial.distance(space.bodies[npc].pos, space.bodies[eid].pos)
                    item["distance_m"] = round(d)
                seen.append(item)
            talks: list[JsonValue] = []
            for t in self.talks(game_id):
                if t.id == except_talk or npc not in (t.a_entity, t.b_entity) or not t.messages:
                    continue
                other = t.a_entity if t.b_entity == npc else t.b_entity
                talks.append(
                    {
                        "with": self._appearance(state, pack, other),
                        "lines": [
                            f"{'他自己' if m.speaker == npc else '对方'}: {m.text}"
                            for m in t.messages
                        ],
                    }
                )
            return {"now": clock_text(state, now), "seen": seen, "talks": talks}

    def npc_perception(self, game_id: str) -> dict[str, list[str]]:
        """每个活着的 NPC 此刻（回合开始时的位置）察觉得到的实体，看得见的和只感到气息的都算（什么也察觉
        不到的也列，是空的）。给 KP 挑这回合要先想一想的 NPC、按场景分组。"""
        with self._lock:
            state = self._state(game_id)
            space = self._space(game_id)
            return {
                e: sorted(sightings.perceived(space, e)) if e in space.bodies else []
                for e in sorted(space.entities)
                if e not in space.owner and not self._dead(state, e)
            }

    def record_minds(self, game_id: str, minds: Sequence[JsonValue]) -> Event:
        """NPC 这回合先想好的盘算（叙事内核 `deliberate` 收下的，kp_only），记在这一次规划里。"""
        with self._lock:
            r = self._require(game_id, "roll")
            ev = NewEvent(
                type="npc_minds",
                actor=KP,
                visibility=Visibility.kp_only(),
                payload={"minds": list(minds)},
            )
            return self._events.append(game_id, r.no, [ev])[0]

    def npc_minds(self, game_id: str) -> list[JsonValue]:
        """这一次规划里 NPC 先想好的盘算（没有就是空的）。"""
        r = self.round(game_id)
        evs = [x for x in self.current_attempt(game_id, r.no) if x.type == "npc_minds"]
        raw = evs[-1].payload.get("minds") if evs else None
        return list(raw) if isinstance(raw, list) else []

    def talks(self, game_id: str) -> list[Talk]:
        """全部对话，状态由对话事件推出来。"""
        out: dict[str, Talk] = {}
        for ev in self._events.view_for(game_id, KP, types=list(self._TALK_TYPES)):
            p = ev.payload
            tid = str(p.get("talk"))
            if ev.type == "talk_invited":
                b = p.get("b_player")
                out[tid] = Talk(
                    id=tid,
                    round_no=ev.round_no,
                    status="invited",
                    a_player=str(p["a_player"]),
                    a_entity=str(p["from"]),
                    b_entity=str(p["to"]),
                    b_player=b if isinstance(b, str) else None,
                )
                continue
            t = out.get(tid)
            if t is None:
                continue
            if ev.type == "talk_accepted":
                out[tid] = t.model_copy(update={"status": "active"})
            elif ev.type == "talk_declined":
                out[tid] = t.model_copy(update={"status": "declined"})
            elif ev.type == "talk_ended":
                out[tid] = t.model_copy(update={"status": "ended"})
            else:
                msg = TalkMessage(
                    seq=ev.seq, speaker=str(p.get("from")), text=str(p.get("text", ""))
                )
                out[tid] = t.model_copy(update={"messages": (*t.messages, msg)})
        return list(out.values())

    def talk(self, game_id: str, talk_id: str) -> Talk:
        t = next((x for x in self.talks(game_id) if x.id == talk_id), None)
        if t is None:
            raise NotFound("talk.not_found", id=talk_id)
        return t

    def active_talks(self, game_id: str) -> list[Talk]:
        return [t for t in self.talks(game_id) if t.status in ("invited", "active")]

    @staticmethod
    def _talk_audience(t: Talk) -> Visibility:
        return Visibility.to(t.a_player, *([t.b_player] if t.b_player else []))

    def _talk_event(
        self, game_id: str, t: Talk, type_: EventType, actor: str, payload: dict[str, JsonValue]
    ) -> Event:
        seconds = int(cast(int, self._state(game_id)["game_seconds"]))
        ev = NewEvent(
            type=type_,
            actor=actor,
            visibility=self._talk_audience(t),
            payload={"talk": t.id, "game_seconds": seconds, **payload},
        )
        return self._events.append(game_id, self.game(game_id).current_round, [ev])[0]

    def start_talk(self, player_id: str, from_entity: str, to_entity: str) -> Talk:
        """发起对话：只有需要行动的玩家能发起，对象必须此刻感知得到。对象是 NPC 时自动接受。"""
        with self._lock:
            p = self.player(player_id)
            g = self.game(p.game_id)
            if g.status != "running" or self.round(g.id).status != "collecting":
                raise IllegalState("talk.not_now")
            if from_entity not in self.free_entities(g.id, player_id):
                raise IllegalState("talk.busy")
            space = self._space(g.id)
            # 当面交谈要看得见对方（只感到气息不够）
            if to_entity not in space.sees(from_entity):
                raise ValidationFailed("talk.not_perceived")
            if self._dead(space.state, to_entity):
                raise ValidationFailed("talk.dead")
            for t in self.active_talks(g.id):
                if {t.a_entity, t.b_entity} & {from_entity, to_entity}:
                    raise IllegalState("talk.partner_busy")
            b_player = space.owner.get(to_entity)
            if b_player == player_id:
                raise ValidationFailed("talk.self")
            r = self.round(g.id)
            tid = f"talk_{r.no}_{len(self.talks(g.id)) + 1}"
            t = Talk(
                id=tid,
                round_no=r.no,
                status="invited",
                a_player=player_id,
                a_entity=from_entity,
                b_entity=to_entity,
                b_player=b_player,
            )
            self._talk_event(
                g.id,
                t,
                "talk_invited",
                player_id,
                {"from": from_entity, "to": to_entity, "a_player": player_id, "b_player": b_player},
            )
            if b_player is None:
                self._talk_event(g.id, t, "talk_accepted", KP, {})
                self._stamp_talk(g.id, t)
            return self.talk(g.id, tid)

    def _stamp_talk(self, game_id: str, t: Talk) -> None:
        """当面说上话了：双方互相记一次目击（每轮开始时的记录赶不上轮中途的见面）。"""
        state = self._state(game_id)
        now = int(cast(int, state.get("game_seconds", 0)))
        a, b = sightings.side_of(state, t.a_entity), sightings.side_of(state, t.b_entity)
        marks = sightings.sight_marks({a: {t.b_entity}, b: {t.a_entity}}, now)
        ops = sightings.stamp_ops(state, marks)
        if ops:
            self._events.append(
                game_id,
                self.game(game_id).current_round,
                [self._patch_event(ops, cause="sighting", actor=ENGINE)],
            )

    def answer_talk(self, player_id: str, talk_id: str, accept: bool) -> Talk:
        """被邀请的玩家接受或拒绝。接受了，他的行动就此停止，对话结束后要重新行动。"""
        with self._lock:
            game_id = self.player(player_id).game_id
            t = self.talk(game_id, talk_id)
            if t.status != "invited" or t.b_player != player_id:
                raise IllegalState("talk.not_invited")
            if accept:
                acts = self.activities(game_id)
                ops = [
                    PatchOp(op="remove", path=f"/activities/{e}")
                    for e in sorted(self.controlled(game_id, player_id))
                    if e in acts
                ]
                if ops:
                    self._validated(game_id, self._state(game_id), ops)
                    self._events.append(
                        game_id,
                        self.game(game_id).current_round,
                        [self._patch_event(ops, cause="talk", actor=ENGINE)],
                    )
            self._talk_event(
                game_id, t, "talk_accepted" if accept else "talk_declined", player_id, {}
            )
            if accept:
                self._stamp_talk(game_id, t)
            return self.talk(game_id, talk_id)

    def say(self, game_id: str, talk_id: str, speaker: str, text: str) -> Event:
        """对话里说一句。speaker 是玩家 id，或 KP（替 NPC 说）。"""
        with self._lock:
            t = self.talk(game_id, talk_id)
            if t.status != "active":
                raise IllegalState("talk.not_active")
            if speaker == KP:
                if t.b_player is not None:
                    raise IllegalState("talk.not_npc")
                entity = t.b_entity
            elif speaker == t.a_player:
                entity = t.a_entity
            elif speaker == t.b_player:
                entity = t.b_entity
            else:
                raise IllegalState("talk.not_participant")
            return self._talk_event(
                game_id,
                t,
                "talk_message",
                speaker,
                {
                    "from": entity,
                    "text": self._link_places(game_id, _text(text))
                    if speaker == KP
                    else _text(text),
                },
            )

    def end_talk(self, game_id: str, talk_id: str, by: str) -> Talk:
        """任何一方结束对话（发起方也可以撤回还没回应的邀请）。by 是玩家 id 或 KP。"""
        with self._lock:
            t = self.talk(game_id, talk_id)
            if t.status not in ("invited", "active"):
                raise IllegalState("talk.not_active")
            if by not in (t.a_player, t.b_player) and not (by == KP and t.b_player is None):
                raise IllegalState("talk.not_participant")
            self._talk_event(game_id, t, "talk_ended", by, {})
            return self.talk(game_id, talk_id)

    # ================= 结算 =================

    def close_round(self, game_id: str, forced: bool = False) -> Round:
        with self._lock:
            r = self.round(game_id)
            nxt = self._rounds.transition(r.status, "close")
            if not forced and not self.ready_to_close(game_id):
                raise IllegalState("round.not_ready")
            if self.active_talks(game_id):
                raise IllegalState("round.talk_in_progress")
            decl = self.declarations(game_id)
            submitted = sorted(decl)
            # 确认过的行动变成进行中的行动；回合结束时刻取最早结束的那个
            state = self._state(game_id)
            now = int(cast(int, state["game_seconds"]))
            space = self._space(game_id)
            before = self.activities(game_id)
            ops: list[PatchOp] = []
            for pid in submitted:
                intent = Intent.model_validate(decl[pid].payload["intent"])
                for eid, act in sorted(build_activities(space, pid, now, intent.items).items()):
                    # 改主意时正在蓄力：新的安排一开始就接着用同一个技能的，已经蓄的时间不作废
                    old = before.get(eid)
                    going = charging(old, now) if old is not None else None
                    if going is not None:
                        act = keep_charge(act, *going)
                    ops.append(
                        PatchOp(
                            op="add", path=f"/activities/{eid}", value=act.model_dump(mode="json")
                        )
                    )
            if ops:
                state = self._validated(game_id, state, ops)
                self._events.append(
                    game_id, r.no, [self._patch_event(ops, cause="activities", actor=ENGINE)]
                )
            min_round = self.game(game_id).settings.min_round_seconds
            end = cut_time(activities_of(state.get("activities")), now, min_round)
            # 途中第一次碰到新的人（玩家的角色看到别人、感到别人的气息，或被别人察觉）：回合切在那一刻，
            # 由 KP 裁定对方的反应。途中补掷侦查在那之前成功的，也是一次碰面
            met = [s.start for s in self._new_contacts(game_id, now, end)]
            if met:
                end = max(now + min_round, min(end, math.ceil(min(met) - 1e-6)), now + 1)
            # 察觉到有人开始蓄力：回合切在那一刻（可以就在本轮开始的时候），察觉到的人在放出去之前有机会应对
            charged = self._charges_seen(game_id, now, end)
            if charged:
                end = max(now + min_round, min(end, math.ceil(charged[0].at - 1e-6)))
            end = max(now + min_round, self._search_on_the_way(game_id, r.no, now, end))
            self._repo.update_round(
                game_id, r.no, status=nxt, forced=forced, submitted=submitted, ended_second=end
            )
            return self.round(game_id)

    def _require(self, game_id: str, action: str) -> Round:
        r = self.round(game_id)
        self._rounds.transition(r.status, action)
        return r

    def _dice_event(
        self, roll: DiceResult, reason: str, extra: dict[str, JsonValue] | None = None
    ) -> NewEvent:
        return NewEvent(
            type="dice_roll",
            actor=ENGINE,
            visibility=Visibility.kp_only(),
            payload={
                "expr": roll.expr,
                "rolls": list(roll.rolls),
                "total": roll.total,
                "reason": reason,
                **(extra or {}),
            },
        )

    def roll(self, game_id: str, expr: str, reason: str) -> DiceResult:
        with self._lock:
            r = self._require(game_id, "roll")
            res = self._rules.roll(self.rulepack(game_id), expr, self._dice.faces)
            ev = self._events.append(game_id, r.no, [self._dice_event(res, reason)])[0]
            return res.model_copy(update={"seq": ev.seq})

    def begin_plan(self, game_id: str) -> Event:
        """KP 开始一次检定规划（含重跑）。之后的掷骰和查询才算这一次裁定的，之前的作废。"""
        with self._lock:
            r = self._require(game_id, "roll")
            ev = NewEvent(
                type="plan_started", actor=ENGINE, visibility=Visibility.kp_only(), payload={}
            )
            return self._events.append(game_id, r.no, [ev])[0]

    def current_attempt(self, game_id: str, round_no: int) -> list[Event]:
        """本轮最近一次规划开始以后的 KP 视图事件（重跑之前的掷骰和查询不算）。"""
        evs = self._events.view_for(game_id, KP, round_no=round_no)
        starts = [i for i, e in enumerate(evs) if e.type == "plan_started"]
        return evs[starts[-1] :] if starts else evs

    def roll_formula(
        self,
        game_id: str,
        entity: str,
        field: str,
        entry: str | None,
        reason: str,
        params: dict[str, float] | None = None,
    ) -> DiceResult:
        """掷某个实体角色卡上的掷骰公式字段（例如技能“攻击魔术”的 damage）。

        entry 是条目名（在分组里找，含生效的固定条目）；不给时是模板本身的字段。
        params 是这个条目的“使用时填写”的列这次填的数（例如消耗多少魔力）：检查范围和资源够不够，
        掷骰公式里用 this.<列名> 引用；要扣的资源在这一轮结算时扣掉。
        """
        params = params or {}
        with self._lock:
            r = self._require(game_id, "roll")
            pack = self.rulepack(game_id)
            ent = self._entity(self._state(game_id), entity)
            template = str(ent.get("template", ""))
            state = self._state(game_id)
            peers = peers_of(state, entity)
            sheet = _obj(self._rules.full_sheet(pack, template, ent.get("sheet"), peers))
            fields: dict[str, JsonValue] | None = None
            spends: dict[str, JsonValue] = {}
            if entry is None:
                expr = _obj(sheet.get("fields")).get(field)
            else:
                hit = entry_refs.find(sheet, entry)
                if hit is None:
                    raise NotFound("roll.unknown_entry", entity=entity, entry=entry)
                gname, row, _owner = hit
                fields = dict(_obj(row.get("fields")))
                prms = self._params_of(pack, gname, row)
                spends = self._use_params(
                    pack, template, sheet, prms, fields, params, entry, peers, self._cfg(row).fixed
                )
                expr = fields.get(field)
            if not isinstance(expr, str) or not expr.strip():
                raise ValidationFailed("roll.not_a_formula", field=field)
            res = self._rules.roll(pack, expr, self._dice.faces, template, sheet, fields, peers)
            extra: dict[str, JsonValue] = {
                "entity": entity,
                "field": field,
                "entry": entry,
                "params": cast(JsonValue, dict(params)),
                "spends": spends,
            }
            ev = self._events.append(game_id, r.no, [self._dice_event(res, reason, extra)])[0]
            return res.model_copy(update={"seq": ev.seq})

    def _placement_ops(
        self,
        game_id: str,
        adj: Adjudication,
        cur: State,
        fired: dict[str, list[str]],
        end: int,
        items: dict[str, adjv.ItemInfo],
        controls: dict[str, set[str]],
    ) -> tuple[list[PatchOp], list[Problem]]:
        """设置物的变更：触发扣次数、KP 拆除、KP 放下新的、到期移除。"""
        pack = self.rulepack(game_id)
        m = self._map(game_id)
        places = placements_of(cur.get("placements"))
        owner_of = {e: pid for pid, ents in controls.items() for e in ents}
        ops: list[PatchOp] = []
        problems: list[Problem] = []
        gone: set[str] = set()
        for i, plid in enumerate(adj.remove_placements):
            if plid not in places:
                problems.append(
                    Problem(
                        code="adj.unknown_placement",
                        path=f"remove_placements[{i}]",
                        params={"id": plid},
                    )
                )
            elif plid not in gone:
                gone.add(plid)
                ops.append(PatchOp(op="remove", path=f"/placements/{plid}"))
        for plid, ents in sorted(fired.items()):
            p = places.get(plid)
            if p is None or plid in gone:
                continue
            if p.charges is not None and p.charges - len(ents) <= 0:
                gone.add(plid)
                ops.append(PatchOp(op="remove", path=f"/placements/{plid}"))
                continue
            if p.charges is not None:
                ops.append(
                    PatchOp(
                        op="replace",
                        path=f"/placements/{plid}/charges",
                        value=p.charges - len(ents),
                    )
                )
            known: list[JsonValue] = [*sorted({*p.known_by, *ents})]
            ops.append(PatchOp(op="replace", path=f"/placements/{plid}/known_by", value=known))
        for plid, p in sorted(places.items()):
            if plid not in gone and p.expires_at is not None and p.expires_at <= end:
                gone.add(plid)
                ops.append(PatchOp(op="remove", path=f"/placements/{plid}"))
        ents = _obj(cur.get("entities"))
        r = self.round(game_id)
        for i, pin in enumerate(adj.placements):
            path = f"placements[{i}]"
            ent = _obj(ents.get(pin.owner))
            if not ent:
                problems.append(
                    Problem(code="adj.unknown_entity", path=path, params={"id": pin.owner})
                )
                continue
            if pin.because.startswith("npc:"):
                if pin.because[4:] != pin.owner or pin.owner in owner_of:
                    problems.append(
                        Problem(code="adj.because_not_npc", path=path, params={"id": pin.owner})
                    )
                    continue
            else:
                info = items.get(pin.because)
                if info is None or info.actor != pin.owner:
                    problems.append(
                        Problem(
                            code="adj.because_unknown_item", path=path, params={"item": pin.because}
                        )
                    )
                    continue
            template = str(ent.get("template", ""))
            peers = peers_of(cur, pin.owner)
            sheet = _obj(self._rules.full_sheet(pack, template, ent.get("sheet"), peers))
            found = entry_refs.find(sheet, pin.entry)
            if found is not None and not self._cfg(found[1]).placement:
                found = None
            if found is None:
                problems.append(
                    Problem(code="adj.not_a_placement", path=path, params={"entry": pin.entry})
                )
                continue
            gname, row, _owner = found
            spec_cfg = self._cfg(row)
            spec = spec_cfg.placement
            assert spec is not None
            fields = dict(_obj(row.get("fields")))
            try:
                spent = self._use_params(
                    pack,
                    template,
                    sheet,
                    self._params_of(pack, gname, row),
                    fields,
                    dict(pin.params),
                    pin.entry,
                    peers,
                    spec_cfg.fixed,
                )
            except ValidationFailed as e:
                problems.append(Problem(code=e.code, path=path, params=dict(e.params)))
                continue

            def val(
                text: str,
                t: str = template,
                sh: JsonValue = sheet,
                fl: dict[str, JsonValue] = fields,
                pe: dict[str, JsonValue | None] = peers,
            ) -> float:
                return self._rules.roll(pack, text, self._dice.faces, t, sh, fl, pe).total

            building: str | None = None
            at, at_inside = pin.at, pin.inside
            try:
                whole = bool(spec.building.strip()) and val(spec.building) != 0
            except ValidationFailed as e:
                problems.append(Problem(code=e.code, path=path, params=dict(e.params)))
                continue
            if whole:
                # 整栋建筑：设置者所在的那栋，放置点就是设置者的位置
                here_in = ent.get("inside")
                here_at = point_of(ent.get("pos"))
                if not isinstance(here_in, str) or here_at is None:
                    problems.append(
                        Problem(
                            code="adj.placement_needs_building",
                            path=path,
                            params={"entry": pin.entry},
                        )
                    )
                    continue
                building, at, at_inside = here_in, here_at, here_in
            try:
                radius = val(spec.radius) if not whole else 0.0
                mult = val(spec.perceive_multiplier) if spec.perceive_multiplier.strip() else 1.0
                charges = int(val(spec.charges)) if spec.charges.strip() else None
                duration = int(val(spec.duration)) if spec.duration.strip() else None
            except ValidationFailed as e:
                problems.append(Problem(code=e.code, path=path, params=dict(e.params)))
                continue
            if (radius <= 0 and not whole) or mult < 0 or (charges is not None and charges < 1):
                problems.append(
                    Problem(code="adj.bad_placement", path=path, params={"entry": pin.entry})
                )
                continue
            # 技能设置：冷却、使用条件，射程是放置点离设置者的距离
            cfg = self._cfg(row)
            tags = {str(_obj(x).get("tag")) for x in _list(_obj(ent.get("sheet")).get("statuses"))}
            if COOLDOWN_TAG + pin.entry in tags:
                problems.append(
                    Problem(code="use.cooling_down", path=path, params={"entry": pin.entry})
                )
                continue
            try:
                if cfg.requires.strip() and val(cfg.requires) == 0:
                    problems.append(
                        Problem(
                            code="use.requires",
                            path=path,
                            params={"entry": pin.entry, "formula": cfg.requires},
                        )
                    )
                    continue
                reach = val(cfg.range) if cfg.range.strip() else None
                cd = int(val(cfg.cooldown) * 60) if cfg.cooldown.strip() else 0
            except ValidationFailed as e:
                problems.append(Problem(code=e.code, path=path, params=dict(e.params)))
                continue
            here = point_of(ent.get("pos"))
            if reach is not None:
                dist = self._spatial.distance(here, at) if here is not None else None
                if dist is None or dist > reach:
                    problems.append(
                        Problem(
                            code="use.out_of_range",
                            path=path,
                            params={
                                "entry": pin.entry,
                                "distance": round(dist, 1) if dist is not None else -1,
                                "range": round(reach, 1),
                            },
                        )
                    )
                    continue
            if cfg.visible:
                changes = [MapChange.model_validate(c) for c in _list(cur.get("map_changes"))]
                # 从设置者的眼睛看放置点（地上的一点）
                eye = None if here is None else here.model_copy(update={"z": here.z + EYE_HEIGHT})
                if eye is None or not self._spatial.line_of_sight(m, changes, eye, at).visible:
                    problems.append(
                        Problem(code="use.not_in_sight", path=path, params={"entry": pin.entry})
                    )
                    continue
            if cd > 0:
                ops.append(
                    status_op(
                        ent.get("sheet"),
                        pin.owner,
                        Status(tag=COOLDOWN_TAG + pin.entry, source=pin.owner, expires_at=end + cd),
                        ops,
                    )
                )
            problems += self._check_location(m, pin.owner, Location(pos=at, inside=at_inside), path)
            placed = Placement(
                owner=pin.owner,
                entry=pin.entry,
                description=str(row.get("description", "")),
                pos=at,
                inside=at_inside,
                radius=radius,
                building=building,
                perceive_multiplier=mult,
                charges=charges,
                expires_at=end + duration if duration is not None else None,
                notify_owner=spec.notify_owner,
                present=spec.present,
                created_at=end,
            )
            ops.append(
                PatchOp(
                    op="add",
                    path=f"/placements/pl_{r.no}_{i + 1}",
                    value=placed.model_dump(mode="json"),
                )
            )
            own = _obj(_obj(ent.get("sheet")).get("fields"))
            for res, amount in sorted(spent.items()):
                have = own.get(res)
                if isinstance(have, int | float) and isinstance(amount, int | float):
                    left = float(have) - float(amount)
                    value: JsonValue = int(left) if left.is_integer() else left
                    ops.append(
                        PatchOp(
                            op="replace",
                            path=f"/entities/{pin.owner}/sheet/fields/{res}",
                            value=value,
                        )
                    )
        return ops, problems

    def placement_report(self, game_id: str) -> dict[str, JsonValue]:
        """给 KP：地图上全部设置物，以及按进行中的行动推算本轮会被触发的（KP 另行安排移动时以引擎重算为准）。"""
        state = self._state(game_id)
        now, end = self.round_window(game_id)
        fired = triggers(
            self._space(game_id),
            self._moving(self._state(game_id), self.activities(game_id)),
            {},
            now,
            end,
        )
        return {
            "placements": _obj(state.get("placements")),
            "triggered_this_round": cast(JsonValue, fired),
        }

    @staticmethod
    def _params_of(pack: RulePack, group: str, row: dict[str, JsonValue]) -> list[ParamDef]:
        """一次使用实际有的参数：规则包的默认参数（适用于这个分组的）+ 条目上加的 + 用途上加的。
        同名的后者覆盖前者，但只覆盖写了的项：没写的（例如从哪个资源里扣）沿用前面的。"""
        out: dict[str, ParamDef] = {}
        for p in pack.params:
            if group in p.groups:
                out[p.name] = ParamDef.model_validate(p.model_dump(exclude={"groups"}))
        for raw in _list(row.get("params")):
            try:
                prm = ParamDef.model_validate(raw)
            except PydanticError:
                continue
            base = out.pop(prm.name, None)
            if base is not None:
                given = {k: v for k, v in prm.model_dump().items() if v not in ("", None, [], ())}
                prm = base.model_copy(update=given)
            out[prm.name] = prm
        return list(out.values())

    def _use_params(
        self,
        pack: RulePack,
        template: str,
        sheet: dict[str, JsonValue],
        prms: Sequence[ParamDef],
        fields: dict[str, JsonValue],
        params: dict[str, float],
        entry: str,
        peers: dict[str, JsonValue | None] | None = None,
        fixed: Mapping[str, str] | None = None,
    ) -> dict[str, JsonValue]:
        """这次使用的参数：检查选的数在范围内、能选、资源够，写进 fields（公式里 this.<参数>）。
        fixed 是技能设置里写定的参数（不管这次选了什么，都用写定的值）。
        返回要扣的资源：资源字段名 -> 数量。"""
        spends: dict[str, JsonValue] = {}
        fixed = fixed or {}
        for pf in prms:
            given = params.get(pf.name)
            if pf.name in fixed:
                given = self._rules.roll(
                    pack, fixed[pf.name], self._dice.faces, template, sheet, fields, peers
                ).total
            if given is None and pf.choices:
                given = self._rules.first_choice(pf.choices)  # 有可选值的没给时取第一个
            if given is None and pf.min is not None:
                # 没给的取下限（玩家没说多少，就按规则允许的最少）
                given = self._rules.roll(
                    pack, pf.min, self._dice.faces, template, sheet, fields, peers
                ).total
            if given is None:
                given = 0.0  # 既没有可选值也没有下限：没给就是 0
            v = float(given)
            if pf.choices and not self._rules.choice_allowed(pf.choices, v):
                raise ValidationFailed(
                    "roll.param_not_a_choice", name=pf.name, value=v, choices=", ".join(pf.choices)
                )
            for bound, op in ((pf.min, "min"), (pf.max, "max")):
                if bound is None:
                    continue
                lim = self._rules.roll(
                    pack, bound, self._dice.faces, template, sheet, fields, peers
                ).total
                if (op == "min" and v < lim) or (op == "max" and v > lim):
                    raise ValidationFailed(
                        "roll.param_out_of_range", name=pf.name, value=v, **{op: lim}
                    )
            if pf.spends:
                have = _obj(sheet.get("fields")).get(pf.spends)
                if not isinstance(have, int | float) or v > float(have):
                    raise ValidationFailed("roll.not_enough", name=pf.spends, need=v, have=have)
                spends[pf.spends] = float(cast(float, spends.get(pf.spends, 0))) + v
            fields[pf.name] = v
        for pf in prms:
            v = fields.get(pf.name)
            if not pf.requires.strip() or not isinstance(v, int | float) or v == 0:
                continue
            ok = self._rules.roll(
                pack, pf.requires, self._dice.faces, template, sheet, fields, peers
            ).total
            if ok == 0:
                raise ValidationFailed(
                    "use.param_requires", entry=entry, name=pf.name, formula=pf.requires
                )
        return spends

    def _regen_ops(self, pack: RulePack, state: State, seconds: int) -> list[PatchOp]:
        """运行值的自然变化（例如每分钟回复的 HP、魔力），按这段时间算，截断在上下限之内。

        这是时间流逝本身，不算“受到影响”，不会因此通知玩家。"""
        if seconds <= 0:
            return []
        ops: list[PatchOp] = []
        for eid, raw in sorted(_obj(state.get("entities")).items()):
            ent = _obj(raw)
            template = str(ent.get("template", ""))
            tpl = pack.template(template)
            if tpl is None:
                continue
            if any(
                _obj(s).get("tag") == DEAD_TAG
                for s in _list(_obj(ent.get("sheet")).get("statuses"))
            ):
                continue  # 死了不再自然变化
            peers = peers_of(state, eid)
            sheet = _obj(self._rules.full_sheet(pack, template, ent.get("sheet"), peers))
            fields = _obj(sheet.get("fields"))
            for fd in tpl.fields:
                cur = fields.get(fd.name)
                if (
                    fd.per_minute is None
                    or not isinstance(cur, int | float)
                    or isinstance(cur, bool)
                ):
                    continue

                def num(
                    text: str,
                    t: str = template,
                    sh: JsonValue = sheet,
                    pe: dict[str, JsonValue | None] = peers,
                ) -> float:
                    return self._rules.roll(pack, text, self._dice.faces, t, sh, None, pe).total

                try:
                    value = float(cur) + num(fd.per_minute) * seconds / 60
                    if fd.min is not None:
                        value = max(value, num(fd.min))
                    if fd.max is not None:
                        value = min(value, num(fd.max))
                except ValidationFailed:
                    continue
                value = round(value, 2)
                if value != float(cur):
                    v: JsonValue = int(value) if value.is_integer() else value
                    ops.append(
                        PatchOp(
                            op="replace", path=f"/entities/{eid}/sheet/fields/{fd.name}", value=v
                        )
                    )
        return ops

    # ================= 技能的使用：技能脚本 =================

    def use_entry(
        self,
        game_id: str,
        source: str,
        entry: str,
        target: str | None,
        params: dict[str, float] | None,
        reason: str,
        item: str | None = None,
        instant: bool = False,
        aim: Point | None = None,
        at: int | None = None,
    ) -> Event:
        """KP 规划时声明“谁对谁用了哪个技能”：引擎现在就把数值算好（掷骰、冻结施法者的值），
        记一条 entry_used 事件。裁定时 KP 在 uses 里写它生效了没有，发布时才改世界状态。

        item：这是哪个行动条目的使用（行动里用了技能，引擎在结算时自动用的）。
        instant：当场生效的使用（见 instant_use），在收集行动的时候用，不在结算里。
        aim：范围技能瞄准的那一点（玩家在地图上瞄的），范围朝它展开；这时可以没有对象。
        at：技能放出去的时刻（行动里的一步做完的那一刻）。射程、感知、动静、范围都按那一刻各人的位置；
        没有时按现在（本轮开始时）的位置。"""
        params = params or {}
        with self._lock:
            if instant:
                r = self.round(game_id)
                if r.status != "collecting":
                    raise IllegalState("use.not_now")
            else:
                r = self._require(game_id, "roll")
            pack = self.rulepack(game_id)
            state = self._state(game_id)
            if at is not None:
                state = self._state_at(game_id, state, at)
            ent = self._entity(state, source)
            template = str(ent.get("template", ""))
            tpl = pack.template(template)
            peers = peers_of(state, source)
            sheet = _obj(self._rules.full_sheet(pack, template, ent.get("sheet"), peers))
            found = entry_refs.find(sheet, entry)
            if found is None:
                raise NotFound("roll.unknown_entry", entity=source, entry=entry)
            gname, row, owner = found  # owner：用途属于的那个条目
            parsed = entry_refs.as_entry(row)
            tags = {str(_obj(s).get("tag")) for s in _list(_obj(ent.get("sheet")).get("statuses"))}
            if DEAD_TAG in tags:
                raise ValidationFailed("use.dead", entity=source)
            if COOLDOWN_TAG + parsed.name in tags:
                raise ValidationFailed("use.cooling_down", entity=source, entry=parsed.name)
            cfg = self._cfg(row)
            gdef = next((g for g in tpl.groups if g.name == gname), None) if tpl else None
            if gdef is not None and gdef.uses and not row.get("is_use"):
                # 物品本身不能直接用，只能用它的用途
                raise ValidationFailed("use.item_needs_use", entity=source, entry=parsed.name)
            # 没有设置也没有脚本的条目：由 KP 按说明裁定，对象由 KP 给（可以没有）；
            # 也可以是被动的条目，用参数让它限时变强（放大的句子落在自己身上）
            passive = not parsed.script.strip() and not parsed.config.strip()
            # 对象由技能设置决定：只能对自己用的没有选择，没有对象的不要对象
            if cfg.target == "self":
                target = source
            elif cfg.target == "none":
                target = None
            elif passive:
                pass
            elif target is None and (cfg.shape is None or aim is None):
                raise ValidationFailed("use.needs_target", entity=source, entry=parsed.name)
            fields = dict(parsed.fields)
            prms = self._params_of(pack, gname, row)
            # 开关类用途：这一次是打开还是关上。关上不算“用”这个效果：不带参数（不选、写定的也不算）
            toggle: dict[str, JsonValue] | None = None
            turning_on = False
            if row.get("toggle"):
                key = f"{owner}{USE_SEP}{row.get('use_name')}"
                was = _obj(_obj(ent.get("sheet")).get("toggles")).get(key, row.get("default_on"))
                turning_on = not bool(was)
                toggle = {"key": key, "on": turning_on}
            closing = toggle is not None and not turning_on
            spends = self._use_params(
                pack,
                template,
                sheet,
                prms,
                fields,
                {} if closing else params,
                entry,
                peers,
                {} if closing else cfg.fixed,
            )
            tgt: tuple[str, JsonValue, Peers | None] | None = None
            if target is not None:
                tent = self._entity(state, target)
                t_tpl = str(tent.get("template", ""))
                t_peers = peers_of(state, target)
                tgt = (
                    t_tpl,
                    self._rules.full_sheet(pack, t_tpl, tent.get("sheet"), t_peers),
                    t_peers,
                )

            def roll(text: str) -> DiceResult:
                return self._rules.roll(
                    pack, text, self._dice.faces, template, sheet, fields, peers, tgt
                )

            if cfg.requires.strip() and roll(cfg.requires).total == 0:
                raise ValidationFailed(
                    "use.requires", entity=source, entry=parsed.name, formula=cfg.requires
                )
            me = Side(source, template, sheet, peers, partners_of(state, source))
            duel = Duel(self._rules, pack, self._dice.faces)
            param_checks, param_cds = self._param_options(
                me, duel, prms, fields, tags, owner, parsed.name, roll
            )
            # 选了的参数（过了检定的）：总效果倍数、选了就执行的句子、被动条目的限时放大
            chosen = [
                pf for pf in prms if isinstance(v := fields.get(pf.name), int | float) and v != 0
            ]
            boost = 1.0
            for pf in chosen:
                if pf.multiplier.strip():
                    boost *= roll(pf.multiplier).total
            costs = self._param_costs(pack, me, chosen, fields)
            minutes = max(
                (roll(pf.duration).total for pf in chosen if pf.duration.strip()), default=0
            )
            if passive and boost != 1 and minutes > 0:
                parsed = parsed.model_copy(
                    update={"script": self._passive_boost(gdef, fields, boost, minutes)}
                )
            extra_vars = {"boost": boost, "turning_on": 1.0 if turning_on else 0.0}
            heard = self._reach_checks(
                game_id, state, pack, source, target, cfg, roll, parsed.name, aim
            )
            space = self._space_for(self._map(game_id), state, pack)
            sight = (
                space if instant else self._after_own_toggles(game_id, r.no, source, state, space)
            )
            # 范围技能（设置了 shape）：形状里的每个人各算一次（各自应对）；消耗、冷却、对自己的那几步只算在第一个上
            area, victims = (
                self._victims(space, source, target, cfg, aim) if cfg.shape else (None, [target])
            )
            # 能毁楼的范围技能：范围里够比例的楼（用了才毁，见 _use_ops）
            wrecked = (
                self._wrecked(space, area, pack.destroy_share)
                if cfg.destroys_buildings and area is not None
                else []
            )
            pacts = self.alliances(game_id)

            def ally_of(v: str | None) -> bool:
                return v is not None and self._allied(state, pacts, source, v)

            # 光环的 affects 管的是圈里谁受影响，不管这一下对谁用（例如对自己打开的开关）
            if cfg.affects != "all" and cfg.aura is None:
                if (
                    not cfg.shape
                    and cfg.target == "single"
                    and target is not None
                    and not _affects(cfg.affects, source, target, ally_of(target))
                ):
                    raise ValidationFailed(
                        "use.wrong_side", entity=source, entry=parsed.name, affects=cfg.affects
                    )
                if cfg.shape:
                    victims = [
                        v
                        for v in victims
                        if v is not None and _affects(cfg.affects, source, v, ally_of(v))
                    ] or [None]
            # 守护：敌人对受守护的人用技能，落到守护者身上（范围里几个受守护的也只落到守护者身上一次）
            guarded_from: dict[str, str] = {}
            redirected: list[str | None] = []
            for v in victims:
                g = self._guardian(state, source, v) if v is not None and not ally_of(v) else None
                if g is not None and v is not None:
                    guarded_from.setdefault(g, v)
                    v = g
                if v not in redirected:
                    redirected.append(v)
            victims = redirected
            used_params = {pf.name: fields[pf.name] for pf in prms if pf.name in fields}
            # 察觉到的人知不知道用的是什么：规则包在分组上定（玩家写条目时改不了）
            revealed = (
                roll(gdef.reveal).total != 0 if gdef is not None and gdef.reveal.strip() else True
            )
            rolls: tuple[tuple[str, DiceResult], ...] | None = None
            first: Event | None = None
            for victim in victims:
                extra = first is not None
                them: Side | None = None
                distance, unseen = 0.0, False
                if victim is not None:
                    v_ent = self._entity(state, victim)
                    v_tpl = str(v_ent.get("template", ""))
                    v_peers = peers_of(state, victim)
                    them = Side(
                        victim,
                        v_tpl,
                        _obj(self._rules.full_sheet(pack, v_tpl, v_ent.get("sheet"), v_peers)),
                        v_peers,
                        partners_of(state, victim),
                    )
                    a, b = space.bodies.get(source), space.bodies.get(victim)
                    if victim != source and a is not None and b is not None:
                        distance = self._spatial.distance(a.pos, b.pos)
                        # 对象没发现使用者（看不见、被隐匿）：躲不开，也不能应对。
                        # 使用者本轮先用过的开关（例如先现身再出手）算进去
                        unseen = source not in sight.perceived_by(victim)
                # 一次使用只掷一次（范围技能对每个人用同一个点数，距离和难度各算各的）
                strike = duel.strike(me, cfg, fields, them, distance, unseen, rolls)
                rolls = strike.rolls
                # 打没打中由引擎判。对象能应对时（玩家选、NPC 由引擎挑最有利的），等应对之后再判、再算脚本。
                # 能应对：这次攻击允许的应对里，对象此刻至少有一样（检定，或手上能当应对的技能）
                defends = (
                    them is not None
                    and victim != source
                    and cfg.affects not in ("allies", "other_allies")  # 只对友军的技能不用抵抗
                    and not unseen
                    and not self._dead(state, them.entity)
                    and any(
                        self._allowed(pack, cfg, self._reaction_skills(state, pack, them.entity))
                    )
                )
                waiting = self._owner(state, victim) if defends else None
                hit: bool | None = None
                checked: JsonValue = None
                saved: JsonValue = None
                actions: list[JsonValue] = []
                if not defends:
                    res = duel.settle(me, cfg, fields, strike, them, None)
                    hit = res.hit
                    checked = (
                        cast(JsonValue, res.attack.model_dump(mode="json")) if res.attack else None
                    )
                    if hit:
                        saved, actions = self._strike_effects(
                            duel,
                            me,
                            them,
                            parsed,
                            cfg,
                            fields,
                            res,
                            strike,
                            gdef,
                            extra,
                            {**extra_vars, "ally": 1.0 if ally_of(victim) else 0.0},
                        )
                cooldown = int(roll(cfg.cooldown).total * 60) if cfg.cooldown.strip() else 0
                ev = NewEvent(
                    type="entry_used",
                    actor=ENGINE,
                    visibility=Visibility.kp_only(),
                    payload={
                        "source": source,
                        "entry": str(parsed.name),
                        "target": victim,
                        "group": gname,
                        "owner_entry": owner,
                        # 范围技能的其他对象：跟着第一条生效（第一条的 seq）
                        "area_of": first.seq if first is not None else None,
                        # 被守护：原来的对象是谁（落到了守护者身上）
                        "guarded_from": guarded_from.get(victim) if victim is not None else None,
                        "params": cast(JsonValue, used_params),
                        "boost": boost,
                        "turning_on": turning_on,
                        "ally": ally_of(victim),
                        "param_costs": [] if extra else costs,
                        "toggle": None if extra else cast(JsonValue, toggle),
                        "param_checks": {} if extra else param_checks,
                        "param_cooldowns": {} if extra else param_cds,
                        "spends": {} if extra else spends,
                        "buildings": [] if extra else wrecked,
                        "actions": actions,
                        "cooldown": 0 if extra else cooldown,
                        "heard_by": [] if extra else cast(JsonValue, heard),
                        # 察觉到动静的人知不知道用的是什么
                        "reveal": revealed,
                        # 命中由引擎定，裁定里的 hit 不用；None 表示在等对象应对
                        "hit": hit,
                        "check": checked,
                        "save": saved,
                        "waiting_for": waiting,
                        **strike.dump(),
                        "reason": reason,
                        "item": item,
                    },
                )
                used = self._events.append(game_id, r.no, [ev])[0]
                first = first or used
                if defends and waiting is None:
                    # NPC 对象：引擎替它挑最有利的应对，和玩家选的一样结算
                    self._events.append(game_id, r.no, [self._npc_reaction(state, pack, used)])
                elif waiting is not None and victim is not None:
                    # 只告诉被攻击的玩家（看得见攻击者的话也告诉他是谁）；技能的动静另按 noise 通知
                    seen = source in space.player_sees(waiting)
                    self._events.append(
                        game_id,
                        r.no,
                        [
                            NewEvent(
                                type="reaction_requested",
                                actor=ENGINE,
                                visibility=Visibility.to(waiting),
                                payload={
                                    "use_seq": used.seq,
                                    "entry": str(parsed.name) if revealed else "",
                                    "defender": victim,
                                    "who": self._who(state, pack, source) if seen else None,
                                },
                            )
                        ],
                    )
            assert first is not None
            return first

    def _victims(
        self,
        space: Space,
        source: str,
        target: str | None,
        cfg: SkillConfig,
        aim: Point | None = None,
    ) -> tuple[SweepShape | None, list[str | None]]:
        """范围技能落到地图上的形状，和打到的人：形状里除了使用者自己的每个实体，选了的对象排第一个。
        一个都没有时是 [None]。

        瞄准的地方是 aim（玩家在地图上瞄的那一点），没有时是选的对象所在的地方。球、立方体以它为中心
        （都没有时以自己为中心）；其他形状从使用者朝它展开，身后的人不算。"""
        shape = cfg.shape
        me = space.bodies.get(source)
        if shape is None or me is None:
            return None, [target]
        body = space.bodies.get(target) if target is not None and target != source else None
        toward = aim if aim is not None else (body.pos if body is not None else None)
        if toward is None and shape.kind not in CENTRED_SHAPES:
            raise ValidationFailed("use.needs_target", entity=source)
        sweep, found = self._in_shape(space, source, me.pos, toward or me.pos, shape)
        found.sort(key=lambda e: (e != target, e))
        return sweep, list[str | None](found) or [None]

    def _wrecked(self, space: Space, area: SweepShape, share: float) -> list[JsonValue]:
        """范围毁掉的楼：从被打到的最低处往上那一截被扫掉的体积够 share 的，从那里往上毁掉（贴着地面是整栋）。"""
        out: list[JsonValue] = []
        for d in self._spatial.damage(space.map, space.changes, area):
            if d.share + 1e-9 >= share:
                above: JsonValue = d.z_from if d.z_from > WRECK_FLOOR else None
                out.append({"feature": d.feature, "above_z": above, "share": d.share})
        return out

    def _wreck(self, cur: State, raw: JsonValue, ops: list[PatchOp]) -> State:
        """把毁掉的楼记进世界状态的 map_changes：同一栋楼已经毁过的，取毁得多的（整栋，或者更低的高度）。
        谁知道由感知决定（_map_knowledge_ops）。"""
        wrecks = [_obj(x) for x in _list(raw)]
        if not wrecks:
            return cur
        changes = [_obj(x) for x in _list(cur.get("map_changes"))]
        for w in wrecks:
            fid = str(w.get("feature"))
            above = w.get("above_z")
            old = next((c for c in changes if c.get("feature") == fid), None)
            if old is None:
                changes.append(
                    {
                        "feature": fid,
                        "status": "destroyed",
                        "above_z": above,
                        "known_by": [],
                        "public": False,
                    }
                )
                continue
            was = old.get("above_z")
            if was is None:
                continue
            if above is None or float(cast(float, above)) < float(cast(float, was)):
                old["above_z"] = above
        op = PatchOp(op="replace", path="/map_changes", value=cast(JsonValue, changes))
        ops.append(op)
        return self._world.apply(cur, [op])

    def _in_shape(
        self, space: Space, source: str, origin: Point, toward: Point, shape: Shape
    ) -> tuple[SweepShape, list[str]]:
        """范围从 origin 朝 toward 展开（球、立方体以 toward 为中心）落到地图上的样子，和里面除了使用者以外的实体。
        从使用者展开的形状打不到使用者身后的人。"""
        sweep = self._sweep_shape(shape, origin, toward)
        hit = self._spatial.sweep(space.map, space.changes, list(space.bodies.values()), sweep)
        found = [e for e in hit.entities if e != source and e in space.bodies]
        if shape.kind not in CENTRED_SHAPES:
            dx, dy, dz = toward.x - origin.x, toward.y - origin.y, toward.z - origin.z

            def ahead(eid: str) -> bool:
                b = space.bodies[eid].pos
                return (b.x - origin.x) * dx + (b.y - origin.y) * dy + (b.z - origin.z) * dz >= 0

            found = [e for e in found if ahead(e)]
        return sweep, found

    def aim_preview(
        self,
        game_id: str,
        player_id: str,
        entity_id: str,
        entry: str,
        aim: Point,
        start: Point | None = None,
    ) -> AimPreview:
        """玩家在地图上瞄自己角色的范围技能：范围的轮廓、范围里会受影响的人（技能设置的 affects 筛过的，
        只列这个玩家此刻感知得到的，包括自己的角色）、射程够不够。start 是计划里这个角色出手前的最后一个停靠点
        （没有是现在的位置）。和结算时的算法是同一个（_in_shape）。"""
        with self._lock:
            space = self._player_space(game_id, player_id)
            mine = space.controls.get(player_id, [])
            if entity_id not in mine:
                raise NotFound("handle.not_found")
            # 位置和感知按这个玩家的时间点（space）；技能设置、敌我按现在的（结算时用的就是现在的角色卡）
            state, pack = self._state(game_id), space.pack
            ent = self._entity(state, entity_id)
            template = str(ent.get("template", ""))
            peers = peers_of(state, entity_id)
            sheet = _obj(self._rules.full_sheet(pack, template, ent.get("sheet"), peers))
            found = entry_refs.find(sheet, entry)
            if found is None:
                raise NotFound("roll.unknown_entry", entity=entity_id, entry=entry)
            row = found[1]
            cfg = self._cfg(row)
            if cfg.shape is None:
                raise ValidationFailed("use.not_area", entity=entity_id, entry=entry)
            me = space.bodies.get(entity_id)
            origin = start or (me.pos if me is not None else None)
            if origin is None:
                raise ValidationFailed("use.no_position", entity=entity_id, entry=entry)
            sweep, hit = self._in_shape(space, entity_id, origin, aim, cfg.shape)
            if cfg.affects != "all" and cfg.aura is None:
                pacts = self.alliances(game_id)
                hit = [
                    v
                    for v in hit
                    if _affects(cfg.affects, entity_id, v, self._allied(state, pacts, entity_id, v))
                ]
            known = set(mine) | {o for e in mine for o in space.perceived_by(e)}
            reach = (
                self._value_on(pack, cfg.range, template, sheet, row, peers)
                if cfg.range.strip()
                else None
            )
            doomed = (
                self._wrecked(space, sweep, pack.destroy_share) if cfg.destroys_buildings else []
            )
            return AimPreview(
                rings=rings(sweep),
                hits=tuple(v for v in hit if v in known),
                in_range=reach is None or self._spatial.distance(origin, aim) <= reach + 1e-6,
                buildings=tuple(str(_obj(x).get("feature")) for x in doomed),
            )

    def _param_options(
        self,
        me: Side,
        duel: Duel,
        prms: Sequence[ParamDef],
        fields: dict[str, JsonValue],
        tags: set[str],
        owner: str,
        entry: str,
        roll: Callable[[str], DiceResult],
    ) -> tuple[dict[str, JsonValue], dict[str, JsonValue]]:
        """填了非 0 的参数：要过的检定（没过按 0 算，写回 fields）和它的冷却（条目本身算，不分用途）。
        返回 (参数 -> 检定结果, 冷却状态名 -> 秒数)。还在冷却时拒绝这次使用。"""
        checked: dict[str, JsonValue] = {}
        cools: dict[str, JsonValue] = {}
        for pf in prms:
            v = fields.get(pf.name)
            if not isinstance(v, int | float) or v == 0:
                continue
            tag = f"{COOLDOWN_TAG}{owner}#{pf.name}"
            if pf.cooldown and tag in tags:
                raise ValidationFailed(
                    "use.param_cooling_down", entity=me.entity, entry=entry, name=pf.name
                )
            if pf.check:
                res = duel.solo(me, pf.check)
                checked[pf.name] = cast(JsonValue, res.model_dump(mode="json")) if res else None
                if res is None or not res.success:
                    fields[pf.name] = 0  # 没过：当作没选
            if pf.cooldown and pf.cooldown.strip():
                cools[tag] = int(roll(pf.cooldown).total * 60)
        return checked, cools

    def _dead(self, state: State, eid: str) -> bool:
        tags = {
            str(_obj(x).get("tag"))
            for x in _list(_obj(self._entity(state, eid).get("sheet")).get("statuses"))
        }
        return DEAD_TAG in tags

    def _param_costs(
        self, pack: RulePack, me: Side, chosen: Sequence[ParamDef], fields: dict[str, JsonValue]
    ) -> list[JsonValue]:
        """选了的参数“选了就执行的句子”（例如扣同伴身上的资源），算好每一步。"""
        out: list[JsonValue] = []
        for pf in chosen:
            if not pf.script.strip():
                continue
            steps = self._rules.plan_script(
                pack, pf.script, self._dice.faces, me.template, me.sheet, fields, me.peers
            )
            out += self._step_actions(me, None, steps)
        return out

    @staticmethod
    def _passive_boost(
        gdef: GroupDef | None, fields: dict[str, JsonValue], boost: float, minutes: float
    ) -> str:
        """被动的条目用参数放大：接下来 minutes 分钟里，它的每个数值列乘上倍数（例如技能等级）。"""
        cols = [
            fd.name
            for fd in (gdef.fields if gdef else ())
            if fd.cls == "player"
            and fd.kind in ("number", "resource")
            and isinstance(fields.get(fd.name), int | float)
        ]
        return "\n".join(f"self.modify(this.{c}, this.{c} * {boost:g}, {minutes:g})" for c in cols)

    def _flip_toggle(self, state: State, who: str, key: str, on: bool, ops: list[PatchOp]) -> State:
        """开关类用途切换：记在角色卡的 toggles 里。"""
        sheet = _obj(self._entity(state, who).get("sheet"))
        now = {**_obj(sheet.get("toggles")), key: on}
        op = PatchOp(op="add", path=f"/entities/{who}/sheet/toggles", value=cast(JsonValue, now))
        ops.append(op)
        return self._world.apply(state, [op])

    def _strike_effects(
        self,
        duel: Duel,
        me: Side,
        them: Side | None,
        row: GroupEntry,
        cfg: SkillConfig,
        fields: dict[str, JsonValue],
        res: DuelResult,
        strike: Strike,
        gdef: GroupDef | None,
        only_target: bool = False,
        extra_vars: Mapping[str, float] | None = None,
    ) -> tuple[JsonValue, list[JsonValue]]:
        """命中之后：对象做豁免（技能设置了 save 时），再算技能脚本的每一步。返回 (豁免结果, 每一步)。
        only_target：范围技能的其他对象，只留作用在对象身上的步骤（对自己的已经算在第一个对象上）。
        extra_vars：这次使用的效果倍数 boost（乘在伤害和增加的数值上）、开关这次是不是打开 turning_on。"""
        outcome = res.outcome(strike)
        outcome.update(extra_vars or {})
        saved: JsonValue = None
        if cfg.save and them is not None:
            sres = duel.save(them, cfg.save, me, strike)
            if sres is not None:
                outcome["saved"] = 1.0 if sres.success else 0.0
                saved = cast(JsonValue, sres.model_dump(mode="json"))
        steps = self._rules.plan_script(
            duel.pack,
            row.script,
            duel.faces,
            me.template,
            me.sheet,
            fields,
            me.peers,
            them.as_target() if them else None,
            row.config,
            outcome,
            gdef.damage_kind if gdef else "",
            float(outcome.get("boost", 1.0)),
        )
        if only_target:
            steps = tuple(st for st in steps if st.who == "target")
        return saved, self._step_actions(me, them, steps)

    @staticmethod
    def _step_actions(me: Side, them: Side | None, steps: Sequence[ScriptStep]) -> list[JsonValue]:
        """脚本的每一步落在哪个实体身上。"""
        return [
            {
                "entity": me.who(st.who, them),
                **st.model_dump(mode="json"),
                **({"to_entity": me.who(st.to, them)} if st.to else {}),
            }
            for st in steps
            if me.who(st.who, them) is not None
        ]

    def _cfg(self, row: dict[str, JsonValue]) -> SkillConfig:
        """角色卡上一个条目的技能设置；写错的（校验会报）当作默认设置。"""
        try:
            return self._rules.skill_config(
                str(row.get("config") or ""), str(row.get("script") or "")
            )
        except ValidationFailed:
            return SkillConfig()

    def _reach_checks(
        self,
        game_id: str,
        state: State,
        pack: RulePack,
        source: str,
        target: str | None,
        cfg: SkillConfig,
        roll: Callable[[str], DiceResult],
        entry: str,
        aim: Point | None = None,
    ) -> list[str]:
        """射程、对象要在感知里：不满足就不能用。返回会察觉到动静的玩家（不含使用者自己的玩家）。
        范围技能瞄的是一点（aim）、没有对象时，射程量到那一点。"""
        need_space = (
            (
                target is not None
                and target != source
                and (cfg.range.strip() or cfg.visible or cfg.seen_within.strip())
            )
            or cfg.noise.strip()
            or (aim is not None and target is None and cfg.range.strip())
        )
        if not need_space:
            return []
        space = self._space_for(self._map(game_id), state, pack)
        me = space.bodies.get(source)
        if target is not None and target != source:
            other = space.bodies.get(target)
            if cfg.range.strip():
                reach = roll(cfg.range).total
                if me is None or other is None:
                    raise ValidationFailed("use.no_position", entity=source, entry=entry)
                dist = self._spatial.distance(me.pos, other.pos)
                if dist > reach:
                    raise ValidationFailed(
                        "use.out_of_range",
                        entity=source,
                        entry=entry,
                        distance=round(dist, 1),
                        range=round(reach, 1),
                    )
            if cfg.visible and target not in space.perceived_by(source):
                raise ValidationFailed(
                    "use.not_perceived", entity=source, target=target, entry=entry
                )
            if cfg.sight and target not in space.sees(source):
                # 只感到气息不够：这个技能要看得见对象（例如远程射击、魔眼）
                raise ValidationFailed("use.not_seen", entity=source, target=target, entry=entry)
            if cfg.seen_within.strip():
                within = roll(cfg.seen_within).total
                ago = sightings.minutes_since(
                    state,
                    space,
                    sightings.side_of(state, source),
                    target,
                    int(cast(int, state.get("game_seconds", 0))),
                )
                if ago is None or ago > within + 1e-9:
                    raise ValidationFailed(
                        "use.not_seen_recently",
                        entity=source,
                        target=target,
                        entry=entry,
                        minutes=round(within, 1),
                    )
        if aim is not None and target is None and cfg.range.strip():
            reach = roll(cfg.range).total
            if me is None:
                raise ValidationFailed("use.no_position", entity=source, entry=entry)
            dist = self._spatial.distance(me.pos, aim)
            if dist > reach:
                raise ValidationFailed(
                    "use.out_of_range",
                    entity=source,
                    entry=entry,
                    distance=round(dist, 1),
                    range=round(reach, 1),
                )
        if not cfg.noise.strip() or me is None:
            return []
        return self._heard(space, source, roll(cfg.noise).total)

    def _heard(self, space: Space, source: str, radius: float) -> list[str]:
        """动静范围内有实体的其他玩家（不含使用者自己的玩家）。"""
        me = space.bodies.get(source)
        if me is None or radius <= 0:
            return []
        mine = space.owner.get(source)
        out: set[str] = set()
        for eid, body in space.bodies.items():
            pid = space.owner.get(eid)
            if pid is None or pid == mine or eid == source:
                continue
            if self._spatial.distance(me.pos, body.pos) <= radius:
                out.add(pid)
        return sorted(out)

    # ================= 应对：被攻击的玩家选怎么应对 =================

    def _owner(self, state: State, entity_id: str | None) -> str | None:
        """控制这个实体的玩家；NPC 是 None。"""
        for pid, ents in _obj(state.get("controls")).items():
            if isinstance(ents, list) and entity_id in ents:
                return str(pid)
        return None

    def mark_plan_done(self, game_id: str) -> None:
        """这一次规划的声明（检定、掷骰、技能使用、查询）都做完了。等应对之后接着裁定时不再重新规划。"""
        with self._lock:
            r = self._require(game_id, "roll")
            ev = NewEvent(
                type="plan_done", actor=ENGINE, visibility=Visibility.kp_only(), payload={}
            )
            self._events.append(game_id, r.no, [ev])

    def plan_done(self, game_id: str) -> bool:
        r = self.round(game_id)
        return r.status == "adjudicating" and any(
            e.type == "plan_done" for e in self.current_attempt(game_id, r.no)
        )

    def pending_reactions(self, game_id: str) -> list[Event]:
        """这一次规划里还在等对象应对的技能使用（entry_used 事件）。"""
        r = self.round(game_id)
        if r.status != "adjudicating":
            return []
        attempt = self.current_attempt(game_id, r.no)
        done = {
            int(cast(int, e.payload.get("use_seq")))
            for e in attempt
            if e.type == "reaction_resolved"
        }
        return [
            e
            for e in attempt
            if e.type == "entry_used"
            and e.payload.get("waiting_for") is not None
            and e.seq not in done
        ]

    def _entry_on(
        self, state: State, pack: RulePack, eid: str, entry: str
    ) -> (
        tuple[str, dict[str, JsonValue], dict[str, JsonValue | None], str, dict[str, JsonValue]]
        | None
    ):
        """实体卡上的一个条目：模板、完整角色卡、同伴、分组名、这一条。"""
        ent = self._entity(state, eid)
        template = str(ent.get("template", ""))
        peers = peers_of(state, eid)
        sheet = _obj(self._rules.full_sheet(pack, template, ent.get("sheet"), peers))
        hit = entry_refs.find(sheet, entry)
        if hit is None:
            return None
        return template, sheet, peers, hit[0], hit[1]

    def _allowed(
        self,
        pack: RulePack,
        cfg: SkillConfig,
        skills: list[tuple[str, dict[str, JsonValue], GroupDef]],
    ) -> tuple[list[str], list[tuple[str, dict[str, JsonValue], GroupDef]]]:
        """这次攻击允许的应对：reactions 里的检定（攻击要掷骰才有意义），和列出来的（或 True 时全部）应对技能：
        列了它的名字、ID，或它的标签（tags）之一。设置里没写 reactions 的用规则包的 default_reactions。"""
        listed = cfg.reactions if cfg.reactions is not None else pack.default_reactions
        checks = [x for x in listed if pack.check(x) is not None] if cfg.rolls else []
        ok = [
            (n, row, g)
            for n, row, g in skills
            if cfg.reactions_any
            or n in listed
            or row.get("id") in listed
            or any(tag in listed for tag in self._cfg(row).tags)
        ]
        return checks, ok

    def _reaction_skills(
        self, state: State, pack: RulePack, defender: str
    ) -> list[tuple[str, dict[str, JsonValue], GroupDef]]:
        """能当反应的技能：所在分组打开了“可以当反应”、瞬发（没有施放时间）、不在冷却。"""
        ent = self._entity(state, defender)
        template = str(ent.get("template", ""))
        tpl = pack.template(template)
        if tpl is None:
            return []
        tags = {str(_obj(s).get("tag")) for s in _list(_obj(ent.get("sheet")).get("statuses"))}
        if DEAD_TAG in tags:
            return []
        peers = peers_of(state, defender)
        sheet = _obj(self._rules.full_sheet(pack, template, ent.get("sheet"), peers))
        out: list[tuple[str, dict[str, JsonValue], GroupDef]] = []
        allowed = {g.name: g for g in tpl.groups if g.reactions}
        for gname, row, _owner in entry_refs.usable(sheet):
            g = allowed.get(gname)
            if g is None:
                continue
            name = str(row.get("name", ""))
            if not name or COOLDOWN_TAG + name in tags:
                continue
            cast_text = self._cfg(row).cast_time
            if cast_text.strip():
                try:
                    minutes = self._rules.roll(
                        pack,
                        cast_text,
                        self._dice.faces,
                        template,
                        sheet,
                        _obj(row.get("fields")),
                        peers,
                    ).total
                except ValidationFailed:
                    continue
                if minutes > 0:
                    continue
            out.append((name, row, g))
        return out

    def reaction_prompts(self, game_id: str, player_id: str) -> list[ReactionPrompt]:
        """给被攻击的玩家：本轮等他应对的攻击，和每次能选的应对。"""
        state = self._state(game_id)
        pack = self.rulepack(game_id)
        attempt = self.current_attempt(game_id, self.round(game_id).no)
        who = {
            e.payload.get("use_seq"): e.payload.get("who")
            for e in attempt
            if e.type == "reaction_requested"
        }
        out: list[ReactionPrompt] = []
        for ev in self.pending_reactions(game_id):
            p = ev.payload
            if p.get("waiting_for") != player_id:
                continue
            source, defender = str(p.get("source")), str(p.get("target"))
            found = self._entry_on(state, pack, source, str(p.get("entry")))
            cfg = self._cfg(found[4]) if found else SkillConfig()
            checks, allowed = self._allowed(pack, cfg, self._reaction_skills(state, pack, defender))
            skills: list[ReactionSkill] = []
            for name, row, g in allowed:
                params = tuple(
                    ReactionParam(name=x.name, label=x.label or "")
                    for x in self._params_of(pack, g.name, row)
                )
                skills.append(
                    ReactionSkill(
                        entry=name, description=str(row.get("description", "")), params=params
                    )
                )
            w = who.get(ev.seq)
            out.append(
                ReactionPrompt(
                    seq=ev.seq,
                    # 不暴露名字的技能：被攻击的人也只知道挨了一下
                    entry=str(p.get("entry")) if p.get("reveal") is not False else "",
                    defender=defender,
                    who=w if isinstance(w, str) else None,
                    checks=tuple(checks),
                    labels={c: self._check_label(pack, c) for c in checks},
                    skills=tuple(skills),
                )
            )
        return out

    def _check_label(self, pack: RulePack, name: str) -> str:
        try:
            return self._rules.check_spec(pack, name).label or name
        except (NotFound, ValidationFailed):
            return name

    def react(self, game_id: str, player_id: str, choices: list[ReactionChoice]) -> list[Event]:
        """被攻击的玩家一次交齐本轮对每次攻击的应对。引擎按顺序结算：先应对的技能，再判攻击打没打中、算攻击的效果。
        结果记在 reaction_resolved 事件里，发布时照着执行。"""
        with self._lock:
            r = self._require(game_id, "roll")
            state = self._state(game_id)
            pack = self.rulepack(game_id)
            waiting = {
                e.seq: e
                for e in self.pending_reactions(game_id)
                if e.payload.get("waiting_for") == player_id
            }
            if not waiting:
                raise IllegalState("react.nothing_pending")
            by_seq = {c.seq: c for c in choices}
            missing = sorted(s for s in waiting if s not in by_seq)
            unknown = sorted(s for s in by_seq if s not in waiting)
            if missing or unknown:
                raise ValidationFailed(
                    "react.choices_mismatch",
                    missing=cast(JsonValue, missing),
                    unknown=cast(JsonValue, unknown),
                )
            new = [
                self._resolve_reaction(state, pack, waiting[seq], by_seq[seq])
                for seq in sorted(waiting)
            ]
            return self._events.append(game_id, r.no, new)

    def _npc_reaction(self, state: State, pack: RulePack, ev: Event) -> NewEvent:
        """NPC 被攻击：把能选的应对（不抵抗、检定、不用填数的应对技能）都试一遍，取对它最有利的：
        没被打中优先，其次自己的等级高。"""
        p = ev.payload
        source, defender = str(p.get("source")), str(p.get("target"))
        found = self._entry_on(state, pack, source, str(p.get("entry")))
        cfg = self._cfg(found[4]) if found else SkillConfig()
        checks, skills = self._allowed(pack, cfg, self._reaction_skills(state, pack, defender))
        options = [ReactionChoice(seq=ev.seq)]
        options += [ReactionChoice(seq=ev.seq, kind="check", check=c) for c in checks]
        options += [
            ReactionChoice(seq=ev.seq, kind="skill", entry=n)
            for n, row, g in skills
            if not self._params_of(pack, g.name, row)
        ]
        best: tuple[tuple[int, int], NewEvent] | None = None
        for choice in options:
            try:
                out = self._resolve_reaction(state, pack, ev, choice)
            except (ValidationFailed, NotFound):
                continue  # 对象的卡上缺这个检定要的字段之类：这个应对用不了
            q = out.payload
            mine = _obj(q.get("defense")).get("level")
            key = (0 if q.get("hit") else 1, int(mine) if isinstance(mine, int | float) else -99)
            if best is None or key > best[0]:
                best = (key, out)
        assert best is not None  # 不抵抗总是可以
        return best[1]

    def _resolve_reaction(
        self, state: State, pack: RulePack, ev: Event, choice: ReactionChoice
    ) -> NewEvent:
        """对象的应对定了之后：先结算应对技能（它的检定、脚本，可以作废这次使用），再判攻击命中、算攻击的脚本。"""
        p = ev.payload
        source, defender, entry = str(p.get("source")), str(p.get("target")), str(p.get("entry"))
        found = self._entry_on(state, pack, source, entry)
        if found is None:
            raise NotFound("roll.unknown_entry", entity=source, entry=entry)
        s_tpl, s_sheet, s_peers, s_group, row = found
        cfg = self._cfg(row)
        parsed = entry_refs.as_entry(row)
        fields = {**_obj(row.get("fields")), **_obj(p.get("params"))}  # params：这次实际的值
        me = Side(source, s_tpl, s_sheet, s_peers, partners_of(state, source))
        d_ent = self._entity(state, defender)
        d_tpl = str(d_ent.get("template", ""))
        d_peers = peers_of(state, defender)
        them = Side(
            defender,
            d_tpl,
            _obj(self._rules.full_sheet(pack, d_tpl, d_ent.get("sheet"), d_peers)),
            d_peers,
            partners_of(state, defender),
        )
        duel = Duel(self._rules, pack, self._dice.faces)
        strike = Strike.load(p)
        checks, skills = self._allowed(pack, cfg, self._reaction_skills(state, pack, defender))
        defense: tuple[str, DiceResult] | None = None
        reaction: dict[str, JsonValue] = {}
        negated = False
        if choice.kind == "check":
            if choice.check not in checks:
                raise ValidationFailed("react.bad_check", check=choice.check, entry=entry)
            defense = (choice.check, duel.roll_check(them, choice.check))
        elif choice.kind == "skill":
            pick = next(
                ((n, rrow, g) for n, rrow, g in skills if choice.entry in (n, rrow.get("id"))),
                None,
            )
            if pick is None:
                raise ValidationFailed("react.bad_skill", entry=choice.entry)
            rname, rrow, g = pick
            rcfg = self._cfg(rrow)
            rparsed = entry_refs.as_entry(rrow)
            rfields = dict(_obj(rrow.get("fields")))
            spends = self._use_params(
                pack,
                d_tpl,
                them.sheet,
                self._params_of(pack, g.name, rrow),
                rfields,
                dict(choice.params),
                rname,
                d_peers,
                rcfg.fixed,
            )
            if rcfg.check:
                # 应对技能自己的检定（几个时取自己等级最高的）
                tries = [(c, duel.roll_check(them, c)) for c in rcfg.check]
                defense = max(
                    tries,
                    key=lambda t: (duel.defend(them, t[0], t[1], me, strike).level, t[1].total),
                )
            pre = duel.settle(me, cfg, fields, strike, them, defense)
            rsteps = self._rules.plan_script(
                pack,
                rparsed.script,
                duel.faces,
                d_tpl,
                them.sheet,
                rfields,
                d_peers,
                me.as_target(),
                rparsed.config,
                pre.flipped(strike),
                g.damage_kind,
            )
            negated = any(st.op == "negate" and st.who == "self" for st in rsteps)
            cd = rcfg.cooldown
            reaction = {
                "entry": rname,
                "params": cast(JsonValue, dict(choice.params)),
                "spends": spends,
                "cooldown": int(duel.evaluate(them, cd, rfields, me, {}) * 60) if cd.strip() else 0,
                "check": cast(JsonValue, pre.defense.model_dump(mode="json"))
                if pre.defense
                else None,
                "negated": negated,
                "actions": self._step_actions(them, me, rsteps),
            }
        res = duel.settle(me, cfg, fields, strike, them, defense, negated)
        s_def = pack.template(s_tpl)
        gdef = next((x for x in s_def.groups if x.name == s_group), None) if s_def else None
        saved: JsonValue = None
        actions: list[JsonValue] = []
        if res.hit:
            boost = p.get("boost")
            saved, actions = self._strike_effects(
                duel,
                me,
                them,
                parsed,
                cfg,
                fields,
                res,
                strike,
                gdef,
                p.get("area_of") is not None,
                {
                    "boost": float(boost) if isinstance(boost, int | float) else 1.0,
                    "turning_on": 1.0 if p.get("turning_on") else 0.0,
                    "ally": 1.0 if p.get("ally") else 0.0,
                },
            )
        return NewEvent(
            type="reaction_resolved",
            actor=ENGINE,
            visibility=Visibility.kp_only(),
            payload={
                "use_seq": ev.seq,
                "attacker": source,
                "defender": defender,
                "entry": entry,
                "choice": cast(JsonValue, choice.model_dump(mode="json")),
                "hit": res.hit,
                "check": cast(JsonValue, res.attack.model_dump(mode="json"))
                if res.attack
                else None,
                "defense": cast(JsonValue, res.defense.model_dump(mode="json"))
                if res.defense
                else None,
                "save": saved,
                "reaction": cast(JsonValue, reaction) if reaction else None,
                "actions": actions,
            },
        )

    def cast_seconds(self, game_id: str, entity_id: str, entry: str) -> int:
        """技能的施放时间（秒）：设置里的 cast_time 按分钟写（seconds(3) 是 3 秒），没写或没有这个技能是 0。"""
        pack = self.rulepack(game_id)
        state = self._state(game_id)
        ent = _obj(_obj(state.get("entities")).get(entity_id))
        if not ent:
            return 0
        template = str(ent.get("template", ""))
        peers = peers_of(state, entity_id)
        sheet = _obj(self._rules.full_sheet(pack, template, ent.get("sheet"), peers))
        hit = entry_refs.find(sheet, entry)
        if hit is None:
            return 0
        gname, row = hit[0], hit[1]
        text = self._cfg(row).cast_time
        if not text.strip():
            return 0
        fields = dict(_obj(row.get("fields")))
        # 解析行动时还不知道这次选多少：参数先按下限（没有下限按 0）
        for fd in self._params_of(pack, gname, row):
            if fd.name in fields:
                continue
            low = 0.0
            if fd.min:
                try:
                    low = self._rules.roll(
                        pack, fd.min, self._dice.faces, template, sheet, fields, peers
                    ).total
                except ValidationFailed:
                    low = 0.0
            fields[fd.name] = low
        try:
            minutes = self._rules.roll(
                pack, text, self._dice.faces, template, sheet, fields, peers
            ).total
        except ValidationFailed:
            return 0
        return max(0, round(minutes * 60))

    def _vital_ops(self, pack: RulePack, state: State) -> list[PatchOp]:
        """致命运行值（vital）降到 0 或以下的角色：加上死亡状态。"""
        ops: list[PatchOp] = []
        for eid, raw in sorted(_obj(state.get("entities")).items()):
            ent = _obj(raw)
            tpl = pack.template(str(ent.get("template", "")))
            if tpl is None:
                continue
            sheet = _obj(ent.get("sheet"))
            if any(_obj(s).get("tag") == DEAD_TAG for s in _list(sheet.get("statuses"))):
                continue
            fields = _obj(sheet.get("fields"))
            for fd in tpl.fields:
                v = fields.get(fd.name)
                if fd.vital and isinstance(v, int | float) and not isinstance(v, bool) and v <= 0:
                    ops.append(status_op(sheet, eid, Status(tag=DEAD_TAG, source=fd.name), ops))
                    break
        return ops

    def _settle_deaths(
        self,
        pack: RulePack,
        cur: State,
        killers: dict[str, str],
        end: int,
        groups: list[tuple[str, list[PatchOp]]],
    ) -> State:
        """致命运行值到 0 的角色死亡，执行死亡时的脚本；脚本可能又害死别的角色，接着结算，最多几层。"""
        death_ops = self._vital_ops(pack, cur)
        for _ in range(5):
            if not death_ops:
                break
            cur = self._world.apply(cur, death_ops)
            groups.append(("death", death_ops))
            cur, last = self._on_death(pack, cur, death_ops, killers, end)
            if last:
                groups.append(("on_death", last))
            death_ops = self._vital_ops(pack, cur)
        return cur

    def _on_death(
        self,
        pack: RulePack,
        state: State,
        death_ops: Sequence[PatchOp],
        killers: dict[str, str],
        end: int,
    ) -> tuple[State, list[PatchOp]]:
        """刚死的角色：执行它模板的“死亡时”脚本。self 是死者，target 是最后伤到它的角色（知道时），
        也可以用同伴的模板名。脚本写错（规则包检查会报）就跳过。"""
        ap = StepApplier(self._world, self._rules, self._dice.faces, pack, end)
        ents = _obj(state.get("entities"))
        for op in death_ops:
            eid = op.path.split("/")[2]
            ent = _obj(ents.get(eid))
            tpl = pack.template(str(ent.get("template", "")))
            if tpl is None or not tpl.on_death.strip():
                continue
            peers = peers_of(state, eid)
            me = Side(eid, tpl.name, _obj(ent.get("sheet")), peers, partners_of(state, eid))
            killer = killers.get(eid)
            them: Side | None = None
            if killer is not None and killer in ents:
                k = _obj(ents.get(killer))
                them = Side(
                    killer,
                    str(k.get("template", "")),
                    _obj(k.get("sheet")),
                    peers_of(state, killer),
                    partners_of(state, killer),
                )
            try:
                steps = self._rules.plan_script(
                    pack,
                    tpl.on_death,
                    self._dice.faces,
                    tpl.name,
                    me.sheet,
                    {},
                    peers,
                    them.as_target() if them else None,
                )
            except ValidationFailed:
                continue
            state = ap.apply_actions(
                state, self._step_actions(me, them, steps), eid, DEAD_TAG, f"on_death.{eid}"
            )
        return state, ap.ops

    def _use_ops(
        self, game_id: str, round_no: int, cur: State, adj: Adjudication, end: int
    ) -> tuple[State, list[PatchOp], list[Problem], dict[str, str]]:
        """执行裁定里列出的技能使用：先扣消耗、开始冷却；命中的再执行技能脚本算好的每一步。
        被应对过的使用：先结算应对的技能（消耗、冷却、效果），再按应对之后的结果结算攻击。"""
        pack = self.rulepack(game_id)
        attempt = self.current_attempt(game_id, round_no)
        used = {e.seq: e for e in attempt if e.type == "entry_used"}
        resolved = {
            int(cast(int, e.payload.get("use_seq"))): e.payload
            for e in attempt
            if e.type == "reaction_resolved"
        }
        ap = StepApplier(self._world, self._rules, self._dice.faces, pack, end)
        ops, problems = ap.ops, ap.problems
        spend_and_cool, apply_actions = ap.spend_and_cool, ap.apply_actions
        seen: set[int] = set()

        # 范围技能：列了第一条，同一次使用的其他对象跟着生效
        listed_uses: list[tuple[str, UseResult]] = []
        for i, u in enumerate(adj.uses):
            listed_uses.append((f"uses[{i}]", u))
            listed_uses += [
                (f"uses[{i}]", UseResult(seq=e.seq))
                for e in attempt
                if e.type == "entry_used" and e.payload.get("area_of") == u.seq
            ]
        for path, u in listed_uses:
            ev = used.get(u.seq)
            if ev is not None and u.seq in seen and ev.payload.get("area_of") is not None:
                continue  # 范围技能的其他对象，KP 又单独列了一次
            if ev is None or u.seq in seen:
                problems.append(Problem(code="adj.unknown_use", path=path, params={"seq": u.seq}))
                continue
            seen.add(u.seq)
            p = ev.payload
            source = str(p.get("source"))
            entry = str(p.get("entry"))
            answer = resolved.get(u.seq)
            if p.get("waiting_for") is not None and answer is None:
                problems.append(
                    Problem(code="adj.reaction_pending", path=path, params={"seq": u.seq})
                )
                continue
            listed: JsonValue = p.get("actions")
            hit = p.get("hit")
            if answer is not None:
                rx = _obj(answer.get("reaction"))
                if rx:
                    defender = str(answer.get("defender"))
                    rentry = str(rx.get("entry"))
                    cur = spend_and_cool(
                        cur, defender, rx.get("spends"), rentry, rx.get("cooldown")
                    )
                    cur = apply_actions(cur, rx.get("actions"), defender, rentry, path)
                listed = answer.get("actions")
                hit = answer.get("hit")
            cur = spend_and_cool(cur, source, p.get("spends"), entry, p.get("cooldown"))
            cur = ap.cool_tags(cur, source, p.get("param_cooldowns"))
            # 毁掉的楼：用了就算（打没打中人都一样，范围扫过去了）
            cur = self._wreck(cur, p.get("buildings"), ops)
            group, owner = str(p.get("group") or ""), str(p.get("owner_entry") or entry)
            # 参数选了就执行的句子（例如扣同伴身上的资源）：打没打中都算
            cur = apply_actions(cur, p.get("param_costs"), source, entry, path, group, owner)
            # 旧数据（引擎还没判命中的）按裁定里的 hit
            if hit is True or (hit is None and p.get("waiting_for") is None and u.hit):
                cur = apply_actions(cur, listed, source, entry, path, group, owner)
                tog = _obj(p.get("toggle"))
                if tog:
                    cur = self._flip_toggle(
                        cur, source, str(tog.get("key")), bool(tog.get("on")), ops
                    )
            # 对别人用了技能：对方当时没发现的使用者暴露给对象（本来就看得见的不用记，
            # 不然他之后再隐匿起来，对方也一直“发现”着他）
            target = p.get("target")
            if isinstance(target, str) and target != source and p.get("unseen") is True:
                ent = _obj(_obj(cur.get("entities")).get(source))
                seen_by = [str(x) for x in _list(ent.get("detected_by"))]
                if ent and target not in seen_by:
                    rop = PatchOp(
                        op="add",
                        path=f"/entities/{source}/detected_by",
                        value=list[JsonValue]([*seen_by, target]),
                    )
                    ops.append(rop)
                    cur = self._world.apply(cur, [rop])
        return cur, ops, problems, ap.hurt_by

    @staticmethod
    def _inside_ops(space: Space) -> list[PatchOp]:
        """站在自己放的设置物里的角色带着 in:<条目名> 状态（公式里 inside("条目名")，例如在自己的据点里回复得快）。
        按这一轮结束时的位置更新。"""
        want = inside_tags(space)
        ops: list[PatchOp] = []
        for eid, raw in sorted(space.entities.items()):
            sts = _list(_obj(_obj(raw).get("sheet")).get("statuses"))
            have = {
                str(_obj(x).get("tag")) for x in sts if str(_obj(x).get("tag")).startswith("in:")
            }
            mine = want.get(eid, set())
            for i in sorted(
                (i for i, x in enumerate(sts) if str(_obj(x).get("tag")) in have - mine),
                reverse=True,
            ):
                ops.append(PatchOp(op="remove", path=f"/entities/{eid}/sheet/statuses/{i}"))
            for tag in sorted(mine - have):
                ops.append(
                    status_op(_obj(raw).get("sheet"), eid, Status(tag=tag, source="placement"), ops)
                )
        return ops

    @staticmethod
    def _summon_expiry_ops(state: State, end: int) -> list[PatchOp]:
        """限时的召唤物到期：从世界里移除（也从玩家控制的角色里去掉）。"""
        ents = _obj(state.get("entities"))
        gone = sorted(
            eid
            for eid, raw in ents.items()
            if isinstance(until := _obj(_obj(raw).get("summoned")).get("until"), int | float)
            and until <= end
        )
        if not gone:
            return []
        ops: list[PatchOp] = []
        for pid, ctl in sorted(_obj(state.get("controls")).items()):
            mine = [str(x) for x in ctl] if isinstance(ctl, list) else []
            for i in sorted((i for i, e in enumerate(mine) if e in gone), reverse=True):
                ops.append(PatchOp(op="remove", path=f"/controls/{pid}/{i}"))
        acts = _obj(state.get("activities"))
        ops += [PatchOp(op="remove", path=f"/activities/{eid}") for eid in gone if eid in acts]
        ops += [PatchOp(op="remove", path=f"/entities/{eid}") for eid in gone]
        return ops

    def _grant_expiry_ops(self, pack: RulePack, state: State, end: int) -> list[PatchOp]:
        """到期的限时加值（例如护盾）：扣回加上去还剩下的部分。状态本身由 World.expire 移除。"""
        ops: list[PatchOp] = []
        for eid, raw in sorted(_obj(state.get("entities")).items()):
            sheet = _obj(_obj(raw).get("sheet"))
            fields = _obj(sheet.get("fields"))
            statuses = sheet.get("statuses")
            back: dict[str, float] = {}
            for st in statuses if isinstance(statuses, list) else []:
                s = _obj(st)
                exp = s.get("expires_at")
                g = _obj(s.get("grant"))
                if isinstance(exp, int | float) and exp <= end and g:
                    back[str(g.get("field"))] = back.get(str(g.get("field")), 0.0) + float(
                        cast(float, g.get("amount", 0))
                    )
            for name, amount in sorted(back.items()):
                have = fields.get(name)
                if isinstance(have, int | float) and not isinstance(have, bool):
                    left = round(float(have) - min(amount, max(0.0, float(have))), 2)
                    v: JsonValue = int(left) if left.is_integer() else left
                    ops.append(
                        PatchOp(op="replace", path=f"/entities/{eid}/sheet/fields/{name}", value=v)
                    )
        return ops

    def planned_uses(self, game_id: str) -> list[JsonValue]:
        """给 KP：本轮（最近一次规划里）声明的技能使用和引擎算好的数值，按 seq 在裁定的 uses 里处理。"""
        r = self.round(game_id)
        attempt = self.current_attempt(game_id, r.no)
        answers = {
            e.payload.get("use_seq"): e.payload for e in attempt if e.type == "reaction_resolved"
        }
        out: list[JsonValue] = []
        for e in attempt:
            if e.type == "use_refused":
                # 行动里点了技能、引擎没用成的：没发生，KP 按原因描写（例如还在冷却）
                out += [{"refused": True, **_obj(x)} for x in _list(e.payload.get("refused"))]
                continue
            if e.type != "entry_used":
                continue
            item: dict[str, JsonValue] = {"seq": e.seq, **e.payload}
            answer = answers.get(e.seq)
            if answer is not None:
                # 对象应对过：命中、检定、效果以应对之后的为准
                item.update(
                    {
                        "hit": answer.get("hit"),
                        "check": answer.get("check"),
                        "defense": answer.get("defense"),
                        "save": answer.get("save"),
                        "actions": answer.get("actions"),
                        "reaction": answer.get("reaction"),
                        "choice": answer.get("choice"),
                    }
                )
            out.append(item)
        return out

    def kp_judged_uses(self, game_id: str) -> list[JsonValue]:
        """本轮用了的条目里由 KP 判断的部分（代码认得出来的）：没有脚本（检定以外的结果全由 KP 定）、交给 KP 的
        参数（by_kp）、只有说明的修正，以及条目上写的“由 KP 裁定的部分”。都没有的不列。"""
        pack = self.rulepack(game_id)
        state = self._state(game_id)
        out: list[JsonValue] = []
        for u in self.planned_uses(game_id):
            use = _obj(u)
            source, entry = use.get("source"), use.get("entry")
            if use.get("refused") or not isinstance(source, str) or not isinstance(entry, str):
                continue
            ent = _obj(_obj(state.get("entities")).get(source))
            if not ent:
                continue
            template = str(ent.get("template", ""))
            try:
                sheet = _obj(
                    self._rules.full_sheet(
                        pack, template, ent.get("sheet"), peers_of(state, source)
                    )
                )
            except (ValidationFailed, NotFound):
                continue
            found = entry_refs.find(sheet, entry)
            if found is None:
                continue
            gname, row, _ = found
            by_kp = [
                str(_obj(p).get("label") or _obj(p).get("name"))
                for p in _list(row.get("params"))
                if _obj(p).get("by_kp")
            ] + [p.label or p.name for p in pack.params if p.by_kp and gname in p.groups]
            conceptual = [
                str(_obj(x).get("description"))
                for x in _list(row.get("effects"))
                if _obj(x).get("description")
                and not (_obj(x).get("target") and _obj(x).get("formula"))
            ]
            item: dict[str, JsonValue] = {"seq": use.get("seq"), "source": source, "entry": entry}
            if not str(row.get("script") or "").strip():
                item["no_script"] = True
            if by_kp:
                item["by_kp_params"] = list[JsonValue](by_kp)
            if conceptual:
                item["conceptual_effects"] = list[JsonValue](conceptual)
            if str(row.get("kp_part") or "").strip():
                item["kp_part"] = str(row.get("kp_part")).strip()
            if len(item) > 3:
                out.append(item)
        return out

    def record_setting_read(
        self, game_id: str, round_no: int, given: Sequence[JsonValue], carried: Sequence[JsonValue]
    ) -> Event:
        """一回合给裁定的设定节点（叙事内核 inPlay 取到的，带为什么在场）和下一回合还算数的节点（inPlayAfter），
        kp_only。下一回合的“延续”从这里接着算；也是“给了哪些设定”的记录。"""
        ev = NewEvent(
            type="setting_read",
            actor=KP,
            visibility=Visibility.kp_only(),
            payload={"round": round_no, "given": list(given), "carried": list(carried)},
        )
        return self._events.append(game_id, round_no, [ev])[0]

    def record_setting_touch(
        self, game_id: str, key: str, touched: Sequence[JsonValue], unmeant: Sequence[str]
    ) -> Event:
        """叙事内核 touch 读一段文字的结果（kp_only）：key 是文字的摘要（同一段文字只读一次），touched 是文字牵涉到
        却没写名字的节点 [{node, words}]，unmeant 是名字出现在文字里、却是别的意思的节点。"""
        ev = NewEvent(
            type="setting_touched",
            actor=KP,
            visibility=Visibility.kp_only(),
            payload={"key": key, "touched": list(touched), "unmeant": list(unmeant)},
        )
        return self._events.append(game_id, self.game(game_id).current_round, [ev])[0]

    def setting_touches(self, game_id: str) -> dict[str, tuple[list[JsonValue], list[str]]]:
        """记下的 touch 结果：文字的摘要 → (touched, unmeant)。只留现在设定里还有的节点（规则包换了版本、角色卡的
        条目改了，以前读到的节点可能已经没有了）。"""
        evs = self._events.view_for(game_id, KP, types=["setting_touched"])
        if not evs:
            return {}
        pack = self.rulepack(game_id)
        _, aspects = self._setting_world(game_id, pack, self._state(game_id))
        nodes: list[Mapping[str, JsonValue]] = list(pack.setting.nodes) if pack.setting else []
        ids = {str(n.get("id")) for n in nodes}
        ids |= {str(_obj(a).get("id")) for x in aspects.values() for a in _list(x.get("abilities"))}
        out: dict[str, tuple[list[JsonValue], list[str]]] = {}
        for e in evs:
            touched = [
                t for t in _list(e.payload.get("touched")) if str(_obj(t).get("node")) in ids
            ]
            unmeant = [str(x) for x in _list(e.payload.get("unmeant")) if str(x) in ids]
            out[str(e.payload.get("key"))] = (touched, unmeant)
        return out

    def setting_carried(self, game_id: str) -> list[JsonValue]:
        """上一回合（之前最近记下的）留下的、这回合还算数的设定节点 [{node, idle}]。"""
        r = self.round(game_id)
        evs = [
            e
            for e in self._events.view_for(game_id, KP, types=["setting_read"])
            if e.round_no < r.no
        ]
        raw = evs[-1].payload.get("carried") if evs else None
        return list(raw) if isinstance(raw, list) else []

    def _spend_ops(self, game_id: str, round_no: int, state: State) -> list[PatchOp]:
        """本轮（最近一次规划里）掷骰时用掉的资源：从角色卡上扣掉。"""
        total: dict[tuple[str, str], float] = {}
        for e in self.current_attempt(game_id, round_no):
            if e.type != "dice_roll":
                continue
            ent = e.payload.get("entity")
            for res, amount in _obj(e.payload.get("spends")).items():
                if isinstance(ent, str) and isinstance(amount, int | float):
                    total[(ent, res)] = total.get((ent, res), 0.0) + float(amount)
        ops: list[PatchOp] = []
        ents = _obj(state.get("entities"))
        for (eid, res), amount in sorted(total.items()):
            have = _obj(_obj(_obj(ents.get(eid)).get("sheet")).get("fields")).get(res)
            if isinstance(have, int | float):
                left = float(have) - amount
                value: JsonValue = int(left) if float(left).is_integer() else left
                ops.append(
                    PatchOp(op="replace", path=f"/entities/{eid}/sheet/fields/{res}", value=value)
                )
        return ops

    def _after_own_toggles(
        self, game_id: str, round_no: int, source: str, state: State, space: Space
    ) -> Space:
        """本轮这次结算里 source 已经用过的开关（现身、隐身之类）生效以后的样子：判断别人看不看得见他用。
        开关的效果发布时才写进世界状态，同一轮里先现身再出手，出手那一刻已经现身了。"""
        flips = [
            e
            for e in self.current_attempt(game_id, round_no)
            if e.type == "entry_used"
            and e.payload.get("source") == source
            and e.payload.get("toggle") is not None
        ]
        if not flips:
            return space
        pack = self.rulepack(game_id)
        now = int(cast(int, state["game_seconds"]))
        ap = StepApplier(self._world, self._rules, self._dice.faces, pack, now)
        after = state
        scratch: list[PatchOp] = []
        for e in flips:
            p = e.payload
            # 和发布时一样：执行算好的每一步，再记下开关的开/关（开着时的修正跟着生效）
            after = ap.apply_actions(
                after,
                p.get("actions"),
                source,
                str(p.get("entry")),
                "toggle",
                str(p.get("group") or ""),
                str(p.get("owner_entry") or ""),
            )
            tog = _obj(p.get("toggle"))
            after = self._flip_toggle(
                after, source, str(tog.get("key")), bool(tog.get("on")), scratch
            )
        return self._space_for(self._map(game_id), after, pack)

    @staticmethod
    def _moving(state: State, acts: Mapping[str, Activity]) -> dict[str, Activity]:
        """推算位置、轨迹用的行动：乘客自己没有移动，就用驾驶者的（坐在车上跟着走）。
        只用在位置和轨迹上：行动条目、谁必须有结果这些还是按各人自己的行动。"""
        out = dict(acts)
        for p, d in vehicles.table(state, "rides").items():
            own = acts.get(p)
            if d in acts and (own is None or not any(st.to is not None for st in own.steps)):
                out[p] = acts[d]
        return out

    def _entity(self, state: State, entity_id: str) -> dict[str, JsonValue]:
        ent = _obj(state.get("entities")).get(entity_id)
        if not isinstance(ent, dict):
            raise NotFound("entity.not_found", id=entity_id)
        return cast(dict[str, JsonValue], ent)

    def run_check(
        self,
        game_id: str,
        entity_id: str,
        check: str,
        against: float | str | None = None,
        reason: str = "",
    ) -> CheckResult:
        """命名检定。against 为难度（数）或对抗对象（实体 id）。引擎掷骰并按成功条件算结果等级。"""
        with self._lock:
            r = self._require(game_id, "roll")
            pack = self.rulepack(game_id)
            state = self._state(game_id)
            ent = self._entity(state, entity_id)
            faces = self._dice.faces
            peers = peers_of(state, entity_id)
            roll = self._rules.roll(
                pack,
                self._rules.check_dice(pack, check),
                faces,
                str(ent["template"]),
                ent["sheet"],
                None,
                peers,
            )
            opponent = None
            opp_roll = None
            if isinstance(against, str):
                opp = self._entity(state, against)
                cdef = self._rules.check_spec(pack, check)
                opp_expr = self._rules.check_dice(pack, cdef.opposed_by or check)
                opp_roll = self._rules.roll(
                    pack,
                    opp_expr,
                    faces,
                    str(opp["template"]),
                    opp["sheet"],
                    None,
                    peers_of(state, against),
                )
                opponent = (against, str(opp["template"]), opp["sheet"], opp_roll)
            res = self._rules.resolve_check(
                pack,
                entity=entity_id,
                template=str(ent["template"]),
                sheet=ent["sheet"],
                check=check,
                roll=roll,
                difficulty=float(against) if isinstance(against, int | float) else None,
                opponent=opponent,
                peers=peers,
            )
            payload: dict[str, JsonValue] = {
                "expr": roll.expr,
                "rolls": list(roll.rolls),
                "total": roll.total,
                "reason": reason or "check",
                "check": check,
                "entity": entity_id,
                "level": res.level,
                "level_name": res.level_name,
                "opp_level": res.opp_level,
                "target": res.target,
                "difficulty": res.difficulty,
                "opponent": res.opponent,
                "opp_total": opp_roll.total if opp_roll else None,
                "opp_rolls": list(opp_roll.rolls) if opp_roll else None,
            }
            ev = self._events.append(
                game_id,
                r.no,
                [
                    NewEvent(
                        type="dice_roll",
                        actor=ENGINE,
                        visibility=Visibility.kp_only(),
                        payload=payload,
                    )
                ],
            )[0]
            return res.model_copy(update={"roll": roll.model_copy(update={"seq": ev.seq})})

    def run_adhoc_check(
        self, game_id: str, entity_id: str, spec: AdHocCheck, reason: str = ""
    ) -> CheckResult:
        with self._lock:
            r = self._require(game_id, "roll")
            state = self._state(game_id)
            ent = self._entity(state, entity_id)
            roll = self._rules.roll(
                self.rulepack(game_id),
                spec.dice,
                self._dice.faces,
                str(ent["template"]),
                ent["sheet"],
                None,
                peers_of(state, entity_id),
            )
            res = self._rules.resolve_adhoc(entity_id, spec, roll)
            payload: dict[str, JsonValue] = {
                "expr": roll.expr,
                "rolls": list(roll.rolls),
                "total": roll.total,
                "reason": reason or "adhoc",
                "check": "adhoc",
                "entity": entity_id,
                "level": res.level,
                "target": spec.target,
                "success_when": spec.success_when,
            }
            ev = self._events.append(
                game_id,
                r.no,
                [
                    NewEvent(
                        type="dice_roll",
                        actor=ENGINE,
                        visibility=Visibility.kp_only(),
                        payload=payload,
                    )
                ],
            )[0]
            return res.model_copy(update={"roll": roll.model_copy(update={"seq": ev.seq})})

    def _rolls_shown(
        self, game_id: str, round_no: int, adj: Adjudication, state: State
    ) -> list[NewEvent]:
        """发布时告诉每个玩家他的角色本轮掷了什么骰、结果如何（见 dicelog）。"""
        pack = self.rulepack(game_id)
        attempt = self.current_attempt(game_id, round_no)
        listed = {u.seq for u in adj.uses}

        def label(check: str) -> str:
            try:
                return self._rules.check_spec(pack, check).label or check
            except (ValidationFailed, NotFound):
                return check

        out: list[NewEvent] = []
        for p in self._active_players(game_id):
            mine = {e: self._entity_name(state, e, pack) for e in self.controlled(game_id, p.id)}
            shown = dicelog.own_rolls(attempt, listed, mine, label)
            if shown:
                out.append(
                    NewEvent(
                        type="rolls_shown",
                        actor=ENGINE,
                        visibility=Visibility.to(p.id),
                        payload={"rolls": cast(JsonValue, shown), "round": round_no},
                    )
                )
        return out

    def round_rolls(
        self, game_id: str, round_no: int
    ) -> list[tuple[str | None, dict[str, JsonValue]]]:
        """管理员看的：发布了的这一轮谁掷了什么骰（和玩家看到的同样写法，见 dicelog）。
        返回 (玩家 id, 一行)，NPC 掷的玩家 id 是 None。没发布的轮次没有（还会重跑）。"""
        adjs = self._events.view_for(game_id, KP, types=["adjudication"], round_no=round_no)
        if not adjs:
            return []
        adj = Adjudication.model_validate(adjs[-1].payload["adjudication"])
        pack = self.rulepack(game_id)
        snap = self._repo.get_round(game_id, round_no).snapshot
        state = snap if snap is not None else self._state(game_id)
        attempt = self.current_attempt(game_id, round_no)
        listed = {u.seq for u in adj.uses}

        def label(check: str) -> str:
            try:
                return self._rules.check_spec(pack, check).label or check
            except (ValidationFailed, NotFound):
                return check

        controls = _obj(state.get("controls"))
        owned: dict[str, list[str]] = {
            pid: [str(x) for x in _list(ents)] for pid, ents in controls.items()
        }
        taken = {e for ents in owned.values() for e in ents}
        out: list[tuple[str | None, dict[str, JsonValue]]] = []
        groups: list[tuple[str | None, list[str]]] = [*owned.items()]
        groups.append((None, [e for e in _obj(state.get("entities")) if e not in taken]))
        for pid, ents in groups:
            mine = {e: self._entity_name(state, e, pack) for e in ents}
            out += [(pid, row) for row in dicelog.own_rolls(attempt, listed, mine, label)]
        return out

    def _remote_sensing(
        self, game_id: str, round_no: int, adj: Adjudication, controls: Mapping[str, set[str]]
    ) -> set[str]:
        """本轮成功用了不选对象、带检定的技能（占卜、千里眼这类）的玩家：可以得到关于没见过的人的情报。
        要裁定里列了这次使用（真的发生了）、引擎掷的检定成功。"""
        listed = {u.seq for u in adj.uses}
        owner = {eid: pid for pid, ents in controls.items() for eid in ents}
        out: set[str] = set()
        for e in self.current_attempt(game_id, round_no):
            p = e.payload
            if (
                e.type == "entry_used"
                and e.seq in listed
                and p.get("target") is None
                and p.get("check") is not None
                and p.get("hit") is True
            ):
                pid = owner.get(str(p.get("source")))
                if pid is not None:
                    out.add(pid)
        return out

    def _stopped_players(
        self,
        game_id: str,
        round_no: int,
        adj: Adjudication,
        controls: Mapping[str, set[str]],
        moved: set[str],
        fired: Mapping[str, Sequence[str]],
        changed_ops: Sequence[PatchOp],
    ) -> set[str]:
        """收到结果的玩家里，行动要到此结束的：KP 说他得停下来应对，或者他的角色被别人用了技能
        （打中没打中都算）、被移动、角色卡被改、死了、踩到了设置物。其余的只是通知，行动照常继续。"""
        listed = {u.seq for u in adj.uses}
        mine_of = {e: pid for pid, ents in controls.items() for e in ents}
        hit: set[str] = set()
        for e in self.current_attempt(game_id, round_no):
            p = e.payload
            if e.type != "entry_used" or e.seq not in listed:
                continue
            target, source = p.get("target"), p.get("source")
            if isinstance(target, str) and mine_of.get(target) != mine_of.get(str(source)):
                hit.add(target)
        hit |= moved | adjv.touched_entities(changed_ops)
        hit |= {e for ents in fired.values() for e in ents}
        out: set[str] = set()
        for o in adj.outcomes:
            mine = controls.get(o.player_id, set())
            if o.interrupt or mine & hit:
                out.add(o.player_id)
        return out

    def may_change(self, game_id: str, player_id: str) -> bool:
        """上一轮收到了只是通知的结果、行动照常继续的玩家：这一轮可以改主意，新的安排替换还没做完的行动。"""
        r = self.round(game_id)
        acts = self.activities(game_id)
        if r.status != "collecting" or not any(
            e in acts for e in self.controlled(game_id, player_id)
        ):
            return False
        fb = self._events.view_for(game_id, player_id, types=["feedback"])
        return bool(fb) and fb[-1].payload.get("round") == r.no - 1

    def free_entities(self, game_id: str, player_id: str) -> list[str]:
        """这一轮能安排行动的实体：没有进行中行动的；能改主意的玩家是他的全部实体。"""
        if self.may_change(game_id, player_id):
            return list(self.controlled(game_id, player_id))
        return self.idle_entities(game_id, player_id)

    @staticmethod
    def _items(acts: dict[str, Activity]) -> dict[str, adjv.ItemInfo]:
        """进行中的行动里的全部条目（包括前几轮确认、还没做完的）。"""
        out: dict[str, adjv.ItemInfo] = {}
        for eid, act in acts.items():
            for s in act.steps:
                out[s.item] = adjv.ItemInfo(
                    player=act.player, actor=eid, targets=frozenset(s.targets)
                )
        return out

    def plan_adjudication(
        self, game_id: str, adj: Adjudication
    ) -> tuple[list[tuple[str, list[PatchOp]]], State]:
        """校验裁定并算出发布时要写入的各组 patch 和结果状态。不写入任何东西。"""
        r = self.round(game_id)
        pack = self.rulepack(game_id)
        m = self._map(game_id)
        state = self._state(game_id)
        entities = set(_obj(state.get("entities")))
        controls = {
            pid: set(map(str, v))
            for pid, v in _obj(state.get("controls")).items()
            if isinstance(v, list)
        }
        now = int(cast(int, state["game_seconds"]))
        end = r.ended_second if r.ended_second is not None else now
        acts = activities_of(state.get("activities"))
        items = self._items(acts)
        players = [p.id for p in self._active_players(game_id) if self.controlled(game_id, p.id)]
        # 必须有结果：行动在本轮结束前做完了的、本轮没有行动的玩家
        required = {
            pid
            for pid in players
            if any(e not in acts or acts[e].end <= end for e in controls.get(pid, set()))
        }
        problems = adjv.check_sources(
            adj,
            required=required,
            allowed=set(players),
            items=items,
            controls=controls,
            entities=entities,
        )
        problems += adjv.check_patch_paths(
            adj.state_patch, entities, {e for ents in controls.values() for e in ents}
        )
        groups: list[tuple[str, list[PatchOp]]] = []
        cur = state
        if not problems and adj.state_patch:
            try:
                cur = self._world.apply(cur, adj.state_patch)
                groups.append(("adjudication", list(adj.state_patch)))
            except ValidationFailed as e:
                problems += e.problems
        if not problems:
            spend = self._spend_ops(game_id, r.no, cur)
            if spend:
                try:
                    cur = self._world.apply(cur, spend)
                    groups.append(("costs", spend))
                except ValidationFailed as e:
                    problems += e.problems
        use_ops: list[PatchOp] = []
        killers: dict[str, str] = {}
        if not problems:
            try:
                cur, use_ops, use_problems, killers = self._use_ops(game_id, r.no, cur, adj, end)
                problems += use_problems
                if use_ops:
                    groups.append(("uses", use_ops))
            except ValidationFailed as e:
                problems += e.problems or [Problem(code=e.code, params=dict(e.params))]
        problems += adjv.check_tells(adj, players=set(players), entities=entities)
        if not problems and adj.tells:
            # 转告：告诉的一方关于对象的目击复制给听的玩家（时间不变；没有就没有效果）
            marks: dict[str, dict[str, int]] = {}
            for x in adj.tells:
                for about, by in sightings.told_marks(cur, x.source, x.player, x.about).items():
                    for side, sec in by.items():
                        have = marks.setdefault(about, {})
                        have[side] = max(sec, have.get(side, sec))
            tell_ops = sightings.stamp_ops(cur, marks)
            if tell_ops:
                cur = self._world.apply(cur, tell_ops)
                groups.append(("tells", tell_ops))
        if not problems and adj.places:
            place_ops, place_problems = self._place_ops(game_id, cur, adj.places, "places")
            problems += place_problems
            if place_ops and not place_problems:
                cur = self._world.apply(cur, place_ops)
                groups.append(("places", place_ops))
        if not problems:
            # 先结算这一轮的伤害造成的死亡（死了的不再自然回复），再算时间流逝（回复、消耗），
            # 时间流逝也可能致死（例如魔力耗尽），所以之后再结算一次
            cur = self._settle_deaths(pack, cur, killers, end, groups)
            regen = self._regen_ops(pack, cur, end - now)
            if regen:
                cur = self._world.apply(cur, regen)
                groups.append(("regen", regen))
            cur = self._settle_deaths(pack, cur, killers, end, groups)
            # 这一轮死了的（伤害、死亡时的脚本、KP 直接加的死亡状态）：记下死讯，谁知道
            gone = [
                e
                for e in _obj(cur.get("entities"))
                if self._dead(cur, e) and not (e in entities and self._dead(state, e))
            ]
            obit = sightings.death_ops(cur, gone, killers, end)
            if obit:
                cur = self._world.apply(cur, obit)
                groups.append(("death_known", obit))
        # 死亡和死亡时的脚本碰到的角色：它们的玩家要收到结果
        death_ops = [op for name, ops in groups if name in ("death", "on_death") for op in ops]
        after_entities = set(_obj(cur.get("entities")))
        before = self._space_for(m, cur, pack)
        start_space = self._space_for(m, state, pack)
        sensed = self._remote_sensing(game_id, r.no, adj, controls)
        mv_ops: list[PatchOp] = []
        kp_moved = {mv.entity for mv in adj.movements}
        # 技能脚本瞬间移动过的角色停在移动到的地方，不再按进行中的行动推
        kp_moved |= {
            op.path.split("/")[2]
            for op in use_ops
            if op.path.startswith("/entities/") and op.path.endswith("/pos")
        }
        # 进行中的行动：引擎把实体推到本轮结束时刻的位置；KP 的 movements 可以覆盖。乘客跟着驾驶者走
        move_acts = self._moving(state, acts)
        for eid, act in sorted(move_acts.items()):
            if eid in kp_moved or eid not in after_entities:
                continue
            ent = _obj(_obj(cur.get("entities")).get(eid))
            pos = point_of(ent.get("pos"))
            inside = ent.get("inside")
            here = (
                Location(pos=pos, inside=inside if isinstance(inside, str) else None)
                if pos
                else None
            )
            loc = location_at(act, end, here)
            if loc is not None and loc != here:
                mv_ops.append(
                    PatchOp(op="replace", path=f"/entities/{eid}/pos", value=loc.pos.model_dump())
                )
                mv_ops.append(
                    PatchOp(op="replace", path=f"/entities/{eid}/inside", value=loc.inside)
                )
        owner = {e: pid for pid, ents in controls.items() for e in ents}
        outcome_players = {o.player_id for o in adj.outcomes}
        for i, mv in enumerate(adj.movements):
            pid = owner.get(mv.entity)
            if pid is not None and mv.entity in acts and pid not in outcome_players:
                # 改了进行中行动的实体的位置，就是影响了它：玩家必须收到结果，行动到此结束
                problems.append(
                    Problem(
                        code="adj.moved_needs_outcome",
                        path=f"movements[{i}]",
                        params={"player": pid},
                    )
                )
        for i, mv in enumerate(adj.movements):
            path = f"movements[{i}]"
            if mv.entity not in after_entities:
                problems.append(
                    Problem(code="adj.unknown_entity", path=path, params={"id": mv.entity})
                )
                continue
            loc = Location(pos=mv.to, inside=mv.inside)
            problems += self._check_location(m, mv.entity, loc, path)
            problems += self._check_move_distance(
                before, mv.entity, mv.to, mv.ability, end - now, path
            )
            mv_ops.append(
                PatchOp(op="replace", path=f"/entities/{mv.entity}/pos", value=mv.to.model_dump())
            )
            mv_ops.append(
                PatchOp(op="replace", path=f"/entities/{mv.entity}/inside", value=mv.inside)
            )
        # 情报只给本轮真的接触到对方的玩家：本轮开始时、结算到移动之前、移动到本轮结束的位置之后，
        # 任何一个时刻感知得到都算（例如本轮走进教会才见到里面的人）
        moved = self._space_for(m, self._world.apply(cur, mv_ops), pack) if mv_ops else before
        met_during = self._met_during(game_id)
        problems += adjv.check_intel(
            adj,
            players=set(players),
            entities=entities,
            controls=controls,
            met=lambda pid, eid: (
                pid in sensed
                or any((o, eid) in met_during for o in controls.get(pid, set()))
                or self._handles.get(pid, eid) is not None
                or eid in start_space.player_perceived(pid)
                or eid in before.player_perceived(pid)
                or eid in moved.player_perceived(pid)
            ),
            fields_of=lambda eid: self._field_names(pack, state, eid),
        )
        problems += adjv.check_public_intel(
            adj.public_intel,
            entities=entities,
            fields_of=lambda eid: self._field_names(pack, state, eid),
        )
        if problems:
            raise ValidationFailed("adjudication.invalid", problems)
        if mv_ops:
            cur = self._world.apply(cur, mv_ops)
            groups.append(("movement", mv_ops))
        # 交通工具：有人开的车跟着驾驶者，乘客跟着驾驶者（KP 另行挪了驾驶者时也一样），不在开了的乘客下来
        wreck_ops: list[PatchOp] = []
        cars = vehicles.vehicles_of(cur)
        for i, w in enumerate(adj.wrecks):
            if w.vehicle not in cars or not w.reason.strip():
                problems.append(
                    Problem(code="adj.bad_wreck", path=f"wrecks[{i}]", params={"id": w.vehicle})
                )
            elif not any(o.path == f"/vehicles/{w.vehicle}" for o in wreck_ops):
                wreck_ops.append(PatchOp(op="remove", path=f"/vehicles/{w.vehicle}"))
        if wreck_ops:
            cur = self._world.apply(cur, wreck_ops)
            groups.append(("vehicles", wreck_ops))
        ride_ops = vehicles.sync_ops(self._space_for(m, cur, pack))
        if ride_ops:
            cur = self._world.apply(cur, ride_ops)
            groups.append(("vehicles", ride_ops))
        # 坠落：KP 写了 landings 的放到正下方；本轮开始时就在坠落的，裁定必须处理（落地、被接住）
        land_ops, land_problems = self._landing_ops(self._space_for(m, cur, pack), adj)
        problems += land_problems
        if land_ops:
            cur = self._world.apply(cur, land_ops)
            more = vehicles.sync_ops(self._space_for(m, cur, pack))
            cur = self._world.apply(cur, more)
            groups.append(("vehicles", [*land_ops, *more]))
        landed = self._space_for(m, cur, pack)
        for eid in sorted(falls.falling(state)):
            if eid in landed.entities and falls.unable(landed, eid):
                problems.append(
                    Problem(code="adj.fall_unresolved", path="landings", params={"entity": eid})
                )
            pid = owner.get(eid)
            if pid is not None and pid not in outcome_players:
                problems.append(
                    Problem(code="adj.fall_needs_outcome", path="outcomes", params={"player": pid})
                )
        # 设置物：本轮被触发的（扣次数、用完移除）、KP 拆除的、新放下的、到期的
        fired = triggers(
            start_space, move_acts, {mv.entity: mv.to for mv in adj.movements}, now, end
        )
        pl_ops, pl_problems = self._placement_ops(game_id, adj, cur, fired, end, items, controls)
        problems += pl_problems
        if problems:
            raise ValidationFailed("adjudication.invalid", problems)
        if pl_ops:
            cur = self._world.apply(cur, pl_ops)
            groups.append(("placements", pl_ops))
        # 物品：每样新物品都要对应玩家本轮的一条行动；找到的交通工具停在角色此刻所在的地方
        it_ops, it_problems = inventory.item_ops(self._space_for(m, cur, pack), adj, items)
        problems += it_problems
        if problems:
            raise ValidationFailed("adjudication.invalid", problems)
        if it_ops:
            cur = self._world.apply(cur, it_ops)
            groups.append(("items", it_ops))
        must_hear: set[str] = set()
        start_places = placements_of(state.get("placements"))
        for plid, ents in fired.items():
            must_hear |= {owner[e] for e in ents if e in owner}
            pl = start_places[plid]
            if pl.notify_owner and pl.owner in owner:
                must_hear.add(owner[pl.owner])
        for pid in sorted(must_hear - outcome_players):
            problems.append(
                Problem(code="adj.triggered_needs_outcome", path="outcomes", params={"player": pid})
            )
        after = self._space_for(m, cur, pack)
        problems += self._check_encounters(adj, after)
        problems += self._check_area_effects(game_id, r.no, adj)
        # 感知范围里的人变了、角色卡被改了、或旁听到了对话的玩家，引擎认定受到了影响，必须有结果
        heard = [e for ents in self.overhearers(game_id).values() for e in ents]
        met_on_way = self._contact_observers(game_id) | self._charge_observers(game_id)
        for pid in sorted(set(players) - outcome_players):
            changed = [
                e
                for e in controls.get(pid, set())
                if e in after_entities
                and (
                    set(start_space.perceived_by(e)) != set(after.perceived_by(e))
                    or perceived_placements(start_space, e) != perceived_placements(after, e)
                )
            ]
            touched = adjv.touched_entities(
                [*adj.state_patch, *self._spend_ops(game_id, r.no, state), *use_ops, *death_ops]
            ) & controls.get(pid, set())
            overheard = set(heard) & controls.get(pid, set())
            contact = met_on_way & controls.get(pid, set())
            if changed or touched or overheard or contact:
                problems.append(
                    Problem(
                        code="adj.affected_needs_outcome", path="outcomes", params={"player": pid}
                    )
                )
        if problems:
            raise ValidationFailed("adjudication.invalid", problems)
        if adj.kp_notes is not None:
            ops = [PatchOp(op="replace", path="/kp_notes", value=adj.kp_notes)]
            cur = self._world.apply(cur, ops)
            groups.append(("kp_notes", ops))
        ops = [PatchOp(op="replace", path="/game_seconds", value=end)]
        # 做完了的行动到此结束；收到结果的玩家里要停下来应对的，全部行动到此结束；
        # 只是察觉到了什么的，行动照常继续（下一轮可以自己改主意）
        stopped = self._stopped_players(
            game_id, r.no, adj, controls, kp_moved, fired, [*adj.state_patch, *death_ops]
        )
        for eid, act in sorted(acts.items()):
            if act.end <= end or act.player in stopped:
                ops.append(PatchOp(op="remove", path=f"/activities/{eid}"))
        cur = self._world.apply(cur, ops)
        groups.append(("time", ops))
        refund = self._grant_expiry_ops(pack, cur, end)
        if refund:
            cur = self._world.apply(cur, refund)
            groups.append(("expiry", refund))
        gone = self._summon_expiry_ops(cur, end)
        if gone:
            cur = self._world.apply(cur, gone)
            groups.append(("expiry", gone))
        expire = self._world.expire(cur, end)
        if expire:
            cur = self._world.apply(cur, expire)
            groups.append(("expiry", expire))
        inside = self._inside_ops(self._space_for(m, cur, pack))
        if inside:
            cur = self._world.apply(cur, inside)
            groups.append(("placements", inside))
        fall_ops = falls.sync_ops(self._space_for(m, cur, pack), end)[0]
        if fall_ops:
            cur = self._world.apply(cur, fall_ops)
            groups.append(("falling", fall_ops))
        problems = self._world.validate(cur, pack) + self._check_map_changes(m, cur)
        if problems:
            raise ValidationFailed("adjudication.invalid_state", problems)
        knowledge = self._map_knowledge_ops(self._space_for(m, cur, pack))
        if knowledge:
            cur = self._world.apply(cur, knowledge)
            groups.append(("map_knowledge", knowledge))
        return groups, cur

    # ---------------- 空间相关的校验 ----------------

    def _check_location(self, m: MapData, eid: str, loc: Location, path: str) -> list[Problem]:
        out: list[Problem] = []
        if not self._spatial.in_bounds(m, loc.pos):
            out.append(Problem(code="space.out_of_bounds", path=path, params={"entity": eid}))
        if loc.inside is not None:
            f = m.feature(loc.inside)
            if f is None or f.kind != "building":
                out.append(
                    Problem(code="space.unknown_building", path=path, params={"id": loc.inside})
                )
            elif not self._spatial.inside_feature(m, loc.inside, loc.pos):
                out.append(Problem(code="space.not_inside", path=path, params={"id": loc.inside}))
        return out

    def _check_air(self, space: Space, eid: str, loc: Location, path: str) -> list[Problem]:
        """目的地站得住、到得了：在楼顶上时脚下那块不能比这个角色能走的坡度还陡；
        楼外、离地的目的地（停在空中）：要会飞，不能高过飞行高度上限，不能落在楼体里面。"""
        foot = self._spatial.footing(space.map, space.changes, loc.pos)
        if foot is not None:
            max_slope = walk_limits(space, eid)[0]
            if foot[1] > max_slope + 1e-6:
                return [
                    Problem(
                        code="space.too_steep",
                        path=path,
                        params={"entity": eid, "slope": round(foot[1]), "max": round(max_slope)},
                    )
                ]
            return []
        if loc.inside is not None or loc.pos.z <= AIR_TOL:
            return []
        if self._spatial.building_at(space.map, space.changes, loc.pos) is not None:
            return [Problem(code="space.air_in_building", path=path, params={"entity": eid})]
        ceiling = fly_ceiling(space, eid)
        if ceiling <= 0:
            return [Problem(code="space.needs_flight", path=path, params={"entity": eid})]
        if loc.pos.z > ceiling + 1e-6:
            return [
                Problem(
                    code="space.above_ceiling",
                    path=path,
                    params={"entity": eid, "ceiling": round(ceiling, 1)},
                )
            ]
        return []

    def ground_below(self, game_id: str, x: float, y: float) -> Location:
        """(x, y) 正下方落脚的地方：有楼是楼顶（被毁的按剩下的高度，整栋没了不算），没有是地面。降落用。"""
        return self._ground_below(self._space(game_id), x, y)

    def _landing_ops(self, space: Space, adj: Adjudication) -> tuple[list[PatchOp], list[Problem]]:
        """KP 的 landings：坠落的实体放到正下方的地面或楼顶（坐在别人车上的同时下车）。"""
        ops: list[PatchOp] = []
        problems: list[Problem] = []
        rides = vehicles.table(space.state, "rides")
        for i, eid in enumerate(dict.fromkeys(adj.landings)):
            if eid not in falls.falling(space.state) and not falls.unable(space, eid):
                problems.append(
                    Problem(code="adj.not_falling", path=f"landings[{i}]", params={"entity": eid})
                )
                continue
            here = point_of(_obj(space.entities.get(eid)).get("pos"))
            if here is None:
                continue
            spot = self._ground_below(space, here.x, here.y)
            ops += [
                PatchOp(op="replace", path=f"/entities/{eid}/pos", value=spot.pos.model_dump()),
                PatchOp(op="replace", path=f"/entities/{eid}/inside", value=spot.inside),
            ]
            if eid in rides:
                ops.append(PatchOp(op="remove", path=f"/rides/{eid}"))
        return ops, problems

    def _ground_below(self, space: Space, x: float, y: float) -> Location:
        z, fid = self._spatial.surface_below(space.map, space.changes, x, y)
        return Location(pos=Point(x=x, y=y, z=z), inside=fid)

    def _check_move_distance(
        self, space: Space, eid: str, to: Point, ability: str | None, seconds: int, path: str
    ) -> list[Problem]:
        if ability is not None:
            # 依据能力的特殊移动：只校验这个能力确实在该实体的角色卡上
            sheet = space.full_sheet(eid)
            if entry_refs.find(sheet, ability) is None:
                return [
                    Problem(code="space.unknown_ability", path=path, params={"ability": ability})
                ]
            return []
        body = space.bodies.get(eid)
        if body is None:
            return []  # 还没有位置的实体（例如刚出现的）：第一次放置不算移动
        try:
            need, _ = travel_seconds(
                space, eid, Location(pos=body.pos, inside=body.inside), Location(pos=to)
            )
        except ValidationFailed as e:
            return [Problem(code=e.code, path=path, params=dict(e.params))]
        if need > seconds:
            return [
                Problem(
                    code="space.too_far",
                    path=path,
                    params={"seconds_needed": need, "seconds_available": seconds},
                )
            ]
        return []

    def _check_encounters(self, adj: Adjudication, after: Space) -> list[Problem]:
        out: list[Problem] = []
        for i, enc in enumerate(adj.encounters):
            path = f"encounters[{i}]"
            for p in enc.observed_by:
                if p not in enc.players:
                    out.append(
                        Problem(code="adj.encounter_player", path=path, params={"player": p})
                    )
                    continue
                for q in enc.players:
                    if q != p and not after.player_sees_player(p, q):
                        out.append(
                            Problem(
                                code="adj.encounter_not_perceived",
                                path=path,
                                params={"observer": p, "target": q},
                            )
                        )
        return out

    def _check_area_effects(self, game_id: str, round_no: int, adj: Adjudication) -> list[Problem]:
        results = self._query_results(game_id, round_no)
        out: list[Problem] = []
        for i, ae in enumerate(adj.area_effects):
            path = f"area_effects[{i}]"
            res = results.get(ae.query_id)
            if res is None:
                out.append(
                    Problem(code="adj.unknown_query", path=path, params={"query": ae.query_id})
                )
                continue
            allowed = set(res.entities) | set(res.features)
            for a in ae.affected:
                if a not in allowed:
                    out.append(
                        Problem(
                            code="adj.not_in_query",
                            path=path,
                            params={"id": a, "query": ae.query_id},
                        )
                    )
        return out

    def _check_map_changes(self, m: MapData, state: State) -> list[Problem]:
        raw = state.get("map_changes")
        out: list[Problem] = []
        for i, c in enumerate(raw if isinstance(raw, list) else []):
            try:
                mc = MapChange.model_validate(c)
            except ValueError:
                out.append(Problem(code="state.bad_map_change", path=f"/map_changes/{i}"))
                continue
            if m.feature(mc.feature) is None:
                out.append(
                    Problem(
                        code="state.unknown_feature",
                        path=f"/map_changes/{i}",
                        params={"id": mc.feature},
                    )
                )
        return out

    def _detect(self, game_id: str, round_no: int) -> None:
        """一轮开始时：看得见隐匿者、但还没发现它的观察者，各掷一次侦查（观察者模板的 search）对隐匿难度，
        不小于难度就发现了。离开视野（距离、视线）的就忘掉；对他没在隐匿的观察者也不记。掷骰和结果都记日志。"""
        pack = self.rulepack(game_id)
        if not any(t.stealth.strip() for t in pack.templates):
            return
        state = self._state(game_id)
        space = self._space_for(self._map(game_id), state, pack)
        evs: list[NewEvent] = []
        ops: list[PatchOp] = []
        for hider in sorted(space.bodies):
            before = space.detected.get(hider, set())
            after: set[str] = set()
            for observer in sorted(space.bodies):
                if observer == hider or hider not in space.near(observer):
                    continue  # 不在气息范围里就谈不上发现；之前发现过的也忘掉（隐匿只作用于气息通道）
                need = space.hiding(hider, observer)
                if need <= 0:
                    continue  # 没在隐匿：谈不上发现，以前的也不留（他之后隐匿起来要重新找）
                if observer in before:
                    after.add(observer)
                    continue
                if self._dead(state, observer):
                    continue
                ent = _obj(space.entities.get(observer))
                tpl = pack.template(str(ent.get("template", "")))
                if tpl is None or not tpl.search.strip():
                    continue
                hb, ob = space.bodies[hider], space.bodies[observer]
                try:
                    roll = self._rules.roll(
                        pack,
                        tpl.search,
                        self._dice.faces,
                        tpl.name,
                        ent.get("sheet"),
                        None,
                        peers_of(state, observer),
                        None,
                        {"distance": self._spatial.distance(hb.pos, ob.pos)},
                    )
                except ValidationFailed:
                    continue
                found = roll.total >= need
                if found:
                    after.add(observer)
                evs.append(
                    NewEvent(
                        type="dice_roll",
                        actor=ENGINE,
                        visibility=Visibility.kp_only(),
                        payload={
                            "expr": roll.expr,
                            "rolls": list(roll.rolls),
                            "total": roll.total,
                            "reason": "search",
                            "check": "search",
                            "entity": observer,
                            "against": hider,
                            "target": need,
                            "level": 1 if found else 0,
                        },
                    )
                )
            if after != before:
                ops.append(
                    PatchOp(
                        op="add",
                        path=f"/entities/{hider}/detected_by",
                        value=list[JsonValue](sorted(after)),
                    )
                )
        if ops:
            evs.append(self._patch_event(ops, cause="detection", actor=ENGINE))
        if evs:
            self._events.append(game_id, round_no, evs)

    def _map_knowledge_ops(self, space: Space) -> list[PatchOp]:
        """地图变化只在玩家的实体感知到它，或者它被公开之后，才对该玩家显示。知道了就一直知道。"""
        ops: list[PatchOp] = []
        for i, c in enumerate(space.changes):
            known = set(c.known_by)
            for pid in sorted(space.controls):
                if pid not in known and space.feature_known(pid, c.feature):
                    known.add(pid)
            if known != set(c.known_by):
                ops.append(
                    PatchOp(
                        op="add",
                        path=f"/map_changes/{i}/known_by",
                        value=list[JsonValue](sorted(known)),
                    )
                )
        return ops

    def _query_results(self, game_id: str, round_no: int) -> dict[str, QueryResult]:
        out: dict[str, QueryResult] = {}
        for e in self.current_attempt(game_id, round_no):
            if e.type != "spatial_query":
                continue
            res = SpatialQueryResult.model_validate(e.payload["result"])
            out[res.query_id] = res.result or QueryResult(features=res.features)
        return out

    def apply_adjudication(self, game_id: str, adj: Adjudication) -> Round:
        """校验裁定，通过后存为本轮草稿，回合进入待审核。校验失败时什么都不写。

        事件在 publish_round 时才写入，所以重跑和人工修改只需替换草稿。
        """
        with self._lock:
            r = self.round(game_id)
            nxt = self._rounds.transition(r.status, "to_review")
            self.plan_adjudication(game_id, adj)
            draft: dict[str, JsonValue] = {
                "adjudication": adj.model_dump(mode="json", by_alias=True),
                "feedback": {},
                "broadcast": None,
                "error": None,
            }
            self._repo.update_round(game_id, r.no, status=nxt, draft=draft)
            return self.round(game_id)

    def fail_round(self, game_id: str, error: JsonValue) -> Round:
        """裁定重试用尽：回合停在待审核，没有草稿，等管理员处理。"""
        with self._lock:
            r = self.round(game_id)
            nxt = self._rounds.transition(r.status, "to_review")
            self._repo.update_round(
                game_id,
                r.no,
                status=nxt,
                draft={"adjudication": None, "feedback": {}, "broadcast": None, "error": error},
            )
            return self.round(game_id)

    def _draft(self, game_id: str) -> tuple[Round, dict[str, JsonValue]]:
        r = self.round(game_id)
        if r.status != "review" or r.draft is None:
            raise IllegalState("round.no_draft")
        return r, copy.deepcopy(r.draft)

    def set_feedback_draft(self, game_id: str, player_id: str, text: str, facts: str = "") -> None:
        """text 是给玩家看的反馈（带氛围修饰）；facts 是它依据的事实（裁定结果按这个玩家的叫法写出），
        发布后 KP 的各种上下文里只看 facts，修饰写错了也不会被当成事实。"""
        with self._lock:
            r, d = self._draft(game_id)
            self._rounds.transition(r.status, "edit")
            fb = _obj(d.get("feedback"))
            fb[player_id] = _text(text)
            d["feedback"] = fb
            table = _obj(d.get("facts"))
            if facts:
                table[player_id] = _text(facts)
            else:
                table.pop(player_id, None)
            d["facts"] = table
            self._repo.update_round(game_id, r.no, draft=d)

    def set_feedback_leaks(self, game_id: str, player_id: str, leaks: Sequence[str]) -> None:
        """记下泄密检查命中的句子，供审核面板显示。"""
        with self._lock:
            r, d = self._draft(game_id)
            table = _obj(d.get("leaks"))
            if leaks:
                table[player_id] = list[JsonValue](leaks)
            else:
                table.pop(player_id, None)
            d["leaks"] = table
            self._repo.update_round(game_id, r.no, draft=d)

    def set_broadcast_draft(self, game_id: str, text: str | None) -> None:
        with self._lock:
            r, d = self._draft(game_id)
            d["broadcast"] = _text(text) if text is not None else None
            self._repo.update_round(game_id, r.no, draft=d)

    def edit_adjudication(self, game_id: str, adj: Adjudication) -> None:
        """管理员在审核面板修改裁定；同样要通过全部校验。"""
        with self._lock:
            r, d = self._draft(game_id)
            self._rounds.transition(r.status, "edit")
            self.plan_adjudication(game_id, adj)
            d["adjudication"] = adj.model_dump(mode="json", by_alias=True)
            d["error"] = None
            self._repo.update_round(game_id, r.no, draft=d)

    def rerun_round(self, game_id: str) -> Round:
        with self._lock:
            r = self.round(game_id)
            nxt = self._rounds.transition(r.status, "rerun")
            if r.draft is not None:
                self._repo.discard_draft(game_id, r.no, r.draft)
            self._repo.update_round(game_id, r.no, status=nxt)
            return self.round(game_id)

    def failed_rounds(self) -> list[str]:
        """出错停下的回合（KP 重试用尽）所在的局：进程启动时排上自动重试。"""
        return sorted({r.game_id for r in self._repo.rounds_in("review")})

    def recover(self) -> list[str]:
        """进程启动时调用：停在“裁定中”的回合需要重跑，返回这些局的 id。"""
        out: list[str] = []
        for r in self._repo.rounds_in("adjudicating"):
            self._rounds.transition(r.status, "restart")
            out.append(r.game_id)
        return sorted(set(out))

    def draft(self, game_id: str) -> dict[str, JsonValue] | None:
        return self.round(game_id).draft

    def _entry_row(
        self, space: Space, eid: str, entry: str
    ) -> (
        tuple[str, JsonValue, dict[str, JsonValue], dict[str, JsonValue | None], SkillConfig] | None
    ):
        """实体卡上的一个条目（名字或 ID）：模板、完整角色卡、这一条的列、同伴、技能设置。"""
        ent = _obj(space.entities.get(eid))
        sheet = space.full_sheet(eid)
        hit = entry_refs.find(sheet, entry)
        if hit is None:
            return None
        row = hit[1]
        return (
            str(ent.get("template", "")),
            sheet,
            dict(_obj(row.get("fields"))),
            peers_of(space.state, eid),
            self._cfg(row),
        )

    def _noticed_events(
        self, game_id: str, round_no: int, adj: Adjudication, seconds: int
    ) -> list[NewEvent]:
        """技能的动静：裁定里用了的技能，给动静范围内的其他玩家发一条“察觉到有人用了某个技能”。
        看得见使用者的玩家还知道是谁（外貌）。生效没生效都有动静。

        分组定了暴露条件、这次又暴露了的（例如喊出了招式的名字），看得见使用者的玩家把它记进情报：
        他有这么个东西，以及分组的 reveal_fields（例如真名）。"""
        used = {e.seq: e for e in self.current_attempt(game_id, round_no) if e.type == "entry_used"}
        out: list[NewEvent] = []
        space = self._space(game_id)
        # (使用者, 技能（不暴露名字时 None）, 察觉到的玩家, 分组, 条目本身的名字)
        noisy: list[tuple[str, str | None, list[str], str, str]] = []
        for u in adj.uses:
            ev = used.get(u.seq)
            heard = [str(x) for x in _list(ev.payload.get("heard_by"))] if ev else []
            if ev is not None and heard:
                name = (
                    str(ev.payload.get("entry")) if ev.payload.get("reveal") is not False else None
                )
                base = str(ev.payload.get("owner_entry") or ev.payload.get("entry"))
                noisy.append(
                    (str(ev.payload.get("source")), name, heard, str(ev.payload.get("group")), base)
                )
        for pin in adj.placements:
            # 设置物：设置者那里的动静，按设置者的卡和这次填的数算半径
            row = self._entry_row(space, pin.owner, pin.entry)
            hit = entry_refs.find(space.full_sheet(pin.owner), pin.entry)
            if row is None or hit is None:
                continue
            template, sheet, fields, peers, cfg = row
            if not cfg.noise.strip():
                continue
            given = {**fields, **pin.params}
            try:
                radius = self._rules.roll(
                    space.pack, cfg.noise, self._dice.faces, template, sheet, given, peers
                ).total
            except ValidationFailed:
                continue
            heard = self._heard(space, pin.owner, radius)
            gdef = self._group(space.pack, template, hit.group)
            shown: str | None = pin.entry
            if gdef is not None and gdef.reveal.strip():
                try:
                    if (
                        self._rules.roll(
                            space.pack, gdef.reveal, self._dice.faces, template, sheet, given, peers
                        ).total
                        == 0
                    ):
                        shown = None
                except ValidationFailed:
                    pass
            if heard:
                noisy.append((pin.owner, shown, heard, hit.group, hit.owner or pin.entry))
        have = self._known_intel(game_id)
        for src, entry, heard, group, base in noisy:
            for pid in heard:
                seen = src in space.player_sees(pid)
                out.append(
                    NewEvent(
                        type="entry_noticed",
                        actor=ENGINE,
                        visibility=Visibility.to(pid),
                        payload={
                            "entry": entry,
                            "who": self._who(space.state, space.pack, src) if seen else None,
                            "round": round_no,
                            "game_seconds": seconds,
                        },
                    )
                )
                if entry is None or not seen or src in space.controls.get(pid, []):
                    continue
                tpl = str(_obj(space.entities.get(src)).get("template", ""))
                gdef = self._group(space.pack, tpl, group)
                if gdef is None or not gdef.reveal.strip():
                    continue  # 规则包没给这个分组定暴露条件：名字不算情报（例如普通的近战攻击）
                facts = [intel.entry_fact(base, seconds)]
                facts += intel.facts_about(space, src, gdef.reveal_fields, (), "use", seconds)
                new = intel.fresh(have.get((pid, src), []), facts)
                if new:
                    have[(pid, src)] = [*have.get((pid, src), []), *new]
                    out.append(intel.event(pid, src, new, round_no, seconds, ENGINE))
        return out

    def _charge_events(self, game_id: str, round_no: int, seconds: int) -> list[NewEvent]:
        """本轮察觉到有人在蓄力的：给 KP 的一条记录（以后的轮不再重复算），和给察觉到的玩家的通知
        （只说谁在蓄力：看得见的说外貌，只感到气息的不说是谁；不说技能、方向、对象）。"""
        now, end = self.round_window(game_id)
        seen = self._charges_seen(game_id, now, end)
        if not seen:
            return []
        state, pack = self._state(game_id), self.rulepack(game_id)
        out = [
            NewEvent(
                type="charges_seen",
                actor=ENGINE,
                visibility=Visibility.kp_only(),
                payload={
                    "seen": [
                        {
                            "observer": c.observer,
                            "source": c.source,
                            "item": c.item,
                            "entry": c.entry,
                            "at": c.at,
                        }
                        for c in seen
                    ]
                },
            )
        ]
        for c in seen:
            pid = self._owner(state, c.observer)
            if pid is None:
                continue
            out.append(
                NewEvent(
                    type="charge_noticed",
                    actor=ENGINE,
                    visibility=Visibility.to(pid),
                    payload={
                        "observer": c.observer,
                        "who": self._who(state, pack, c.source) if c.channel == SIGHT else None,
                        "round": round_no,
                        "game_seconds": seconds,
                    },
                )
            )
        return out

    def publish_round(self, game_id: str) -> Round:
        """发布：写入裁定、状态变更、反馈与广播，开启下一轮（或结束这一局）。"""
        with self._lock:
            r, d = self._draft(game_id)
            self._rounds.transition(r.status, "publish")
            raw = d.get("adjudication")
            if raw is None:
                raise IllegalState("round.no_adjudication")
            adj = Adjudication.model_validate(raw)
            groups, final = self.plan_adjudication(game_id, adj)
            feedback = _obj(d.get("feedback"))
            facts = _obj(d.get("facts"))
            missing = [
                o.player_id for o in adj.outcomes if not isinstance(feedback.get(o.player_id), str)
            ]
            if missing:
                raise IllegalState("round.feedback_missing", players=list(missing))
            bc = d.get("broadcast")
            if adj.public_events and not isinstance(bc, str):
                raise IllegalState("round.broadcast_missing")
            evs: list[NewEvent] = [
                NewEvent(
                    type="adjudication",
                    actor=KP,
                    visibility=Visibility.kp_only(),
                    payload={"adjudication": raw},
                )
            ]
            seen_on_way = self._route_sightings(game_id) + self._route_detections(game_id)
            if seen_on_way:
                evs.append(self._patch_event(seen_on_way, cause="sighting", actor=ENGINE))
                # 快照要和日志重放一致：目击记录排在裁定的改动前面，按同样的顺序重新叠一遍
                final = self._world.apply(self._state(game_id), seen_on_way)
                for _, ops in groups:
                    final = self._world.apply(final, ops)
            evs += [
                self._patch_event(
                    ops, cause=cause, actor=KP if cause != "expiry" and cause != "time" else ENGINE
                )
                for cause, ops in groups
            ]
            seconds = int(cast(int, final["game_seconds"]))
            evs += self._rolls_shown(game_id, r.no, adj, final)
            for o in adj.outcomes:
                evs.append(
                    NewEvent(
                        type="feedback",
                        actor=KP,
                        visibility=Visibility.to(o.player_id),
                        payload={
                            "text": self._link_people(
                                game_id,
                                o.player_id,
                                self._link_places(game_id, str(feedback[o.player_id]), final),
                            ),
                            "round": r.no,
                            "game_seconds": seconds,
                            **(
                                {"facts": facts[o.player_id]}
                                if isinstance(facts.get(o.player_id), str)
                                else {}
                            ),
                        },
                    )
                )
            evs += self._noticed_events(game_id, r.no, adj, seconds)
            evs += self._charge_events(game_id, r.no, seconds)
            space = self._space_for(self._map(game_id), final, self.rulepack(game_id))
            evs += self._kp_intel_events(game_id, adj, space, r.no, seconds, final)
            evs += self._public_intel_events(game_id, adj.public_intel, space, r.no, seconds, final)
            if isinstance(bc, str):
                evs.append(
                    NewEvent(
                        type="broadcast",
                        actor=KP,
                        visibility=Visibility.public(),
                        payload={
                            "text": self._link_places(game_id, bc, final),
                            "anonymous": False,
                            "round": r.no,
                        },
                    )
                )
            # 回合对玩家不可见：没被通知的玩家不能从回合切得快慢推断别人在做什么
            evs.append(
                NewEvent(
                    type="round_closed",
                    actor=ENGINE,
                    visibility=Visibility.kp_only(),
                    payload={"round": r.no, "game_seconds": seconds, "game_over": adj.game_over},
                )
            )
            if not adj.game_over:
                evs.append(
                    NewEvent(
                        type="round_opened",
                        actor=ENGINE,
                        visibility=Visibility.kp_only(),
                        payload={"round": r.no + 1, "game_seconds": seconds},
                    )
                )
            self._events.append(game_id, r.no, evs)
            self._repo.update_round(
                game_id, r.no, status="published", ended_second=seconds, snapshot=final
            )
            if adj.game_over:
                self._repo.update_game(game_id, status="ended")
            else:
                self._repo.insert_round(
                    Round(game_id=game_id, no=r.no + 1, status="collecting", started_second=seconds)
                )
                self._repo.update_game(game_id, current_round=r.no + 1)
                self._detect(game_id, r.no + 1)
                self._auras(game_id, r.no + 1)
                self._insights(game_id, r.no + 1)
                self._record_sightings(game_id, r.no + 1)
            self.refresh_handles(game_id)
            return self._repo.get_round(game_id, r.no)

    def end_game(self, game_id: str) -> Game:
        self._repo.update_game(game_id, status="ended")
        return self.game(game_id)

    def admin_patch(self, game_id: str, ops: Sequence[PatchOp], note: str = "") -> State:
        """管理员在控制台手动修改世界状态。"""
        with self._lock:
            g = self.game(game_id)
            state = self._state(game_id)
            new = self._validated(game_id, state, ops)
            self._events.append(
                game_id,
                g.current_round,
                [
                    NewEvent(
                        type="admin_override",
                        actor=ADMIN,
                        visibility=Visibility.kp_only(),
                        payload={
                            "ops": [o.model_dump(mode="json", by_alias=True) for o in ops],
                            "note": note,
                        },
                    ),
                    self._patch_event(list(ops), cause="admin", actor=ADMIN),
                ],
            )
            return new

    # ================= 读取 =================

    def view_for(self, game_id: str, audience: Audience, since_seq: int = 0) -> list[Event]:
        return self._events.view_for(game_id, audience, since_seq)

    def world_state(self, game_id: str, at_round: int | None = None) -> State:
        """仅供 KP 与控制台。"""
        if at_round is None:
            return copy.deepcopy(self._state(game_id))
        snap = self._repo.get_round(game_id, at_round).snapshot
        if snap is None:
            raise NotFound("round.no_snapshot", no=at_round)
        return snap

    def rebuild_state(self, game_id: str, upto_seq: int | None = None) -> State:
        """从空状态按顺序折叠全部 state_patch 事件。用于重放校验。"""
        g = self.game(game_id)
        state = self._world.initial_state(g.map_id)
        for e in self._events.view_for(game_id, KP, types=["state_patch"]):
            if upto_seq is not None and e.seq > upto_seq:
                break
            state = self._world.apply(state, self._ops(e))
        return state

    def canonical(self, state: State) -> str:
        return self._world.canonical(state)

    def sheets(self, game_id: str, player_id: str) -> list[SheetView]:
        pack = self.rulepack(game_id)
        g = self.game(game_id)
        patches = self._events.view_for(game_id, KP, types=["state_patch"])
        feedback = {
            e.round_no: e.seq for e in self._events.view_for(game_id, player_id, types=["feedback"])
        }
        return build_sheet_views(
            world=self._world,
            rules=self._rules,
            pack=pack,
            initial=self._world.initial_state(g.map_id),
            patches=[(e.round_no, str(e.payload.get("cause", "")), self._ops(e)) for e in patches],
            feedback_seq=feedback,
            player_id=player_id,
        )

    def _value_on(
        self,
        pack: RulePack,
        text: str,
        template: str,
        sheet: dict[str, JsonValue],
        row: dict[str, JsonValue],
        peers: dict[str, JsonValue | None],
    ) -> float | None:
        """一条公式在这张卡、这一条上的值；空或算不出来是 None。"""
        if not text.strip():
            return None
        try:
            return self._rules.roll(
                pack, text, self._dice.faces, template, sheet, _obj(row.get("fields")), peers
            ).total
        except ValidationFailed:
            return None

    def skills(self, game_id: str, player_id: str) -> list[SkillView]:
        """玩家自己控制的角色能主动用的技能和动作，行动栏里列这些：有技能设置或脚本的条目和物品的用途
        （卡上写的和规则书自动给的，包括不在角色卡上显示的分组）；只有常驻加成的、物品本身（要用它的用途）、
        只能用来应对攻击的不算。死了的角色没有。开关带着此刻开没开；要选的参数带着可选值或上下限。"""
        state = self._state(game_id)
        pack = self.rulepack(game_id)
        out: list[SkillView] = []
        for eid in self.controlled(game_id, player_id):
            ent = self._entity(state, eid)
            template = str(ent.get("template", ""))
            tpl = pack.template(template)
            if tpl is None or self._dead(state, eid):
                continue
            groups = {g.name: g for g in tpl.groups}
            tags = {str(_obj(x).get("tag")) for x in _list(_obj(ent.get("sheet")).get("statuses"))}
            peers = peers_of(state, eid)
            sheet = _obj(self._rules.full_sheet(pack, template, ent.get("sheet"), peers))
            toggles = _obj(sheet.get("toggles"))

            for gname, row, owner in entry_refs.usable(sheet):
                g = groups.get(gname)
                if g is None:
                    continue
                if _list(row.get("uses")) and not row.get("is_use"):
                    continue  # 物品本身：用它的用途

                active = (
                    str(row.get("script") or "").strip() or str(row.get("config") or "").strip()
                )
                if not active and not row.get("is_use"):
                    continue
                try:
                    cfg = self._cfg(row)
                except ValidationFailed:
                    continue
                if cfg.reaction_only:
                    continue
                name = str(row.get("name", ""))
                on: bool | None = None
                if row.get("is_use") and row.get("toggle"):
                    key = f"{owner}{USE_SEP}{row.get('use_name')}"
                    on = bool(toggles.get(key, row.get("default_on")))
                elif cfg.toggle.strip():
                    v = self._value_on(pack, cfg.toggle, template, sheet, row, peers)
                    on = bool(v) if v is not None else False
                params = tuple(
                    SkillParam(
                        name=p.name,
                        label=p.label,
                        description=p.description,
                        choices=p.choices,
                        min=self._value_on(pack, p.min or "", template, sheet, row, peers),
                        max=self._value_on(pack, p.max or "", template, sheet, row, peers),
                    )
                    for p in self._params_of(pack, gname, row)
                    if not p.by_kp and p.name not in cfg.fixed
                )
                out.append(
                    SkillView(
                        entity_id=eid,
                        group=gname,
                        group_label=g.label or gname,
                        name=name,
                        description=str(row.get("description") or ""),
                        cooldown=COOLDOWN_TAG + name in tags,
                        target=cfg.target,
                        toggle_on=on,
                        cast_minutes=self._value_on(
                            pack, cfg.cast_time, template, sheet, row, peers
                        )
                        or 0.0,
                        params=params,
                        shape=cfg.shape.kind if cfg.shape is not None else None,
                    )
                )
        return out

    # ================= 位置、感知与代号 =================

    def map_data(self, game_id: str) -> MapData:
        return self._map(game_id)

    # ================= 情报 =================

    @staticmethod
    def _field_names(pack: RulePack, state: State, entity: str) -> set[str]:
        tpl = pack.template(str(_obj(_obj(state.get("entities")).get(entity)).get("template", "")))
        # 卡上的名字（例如真名）也能作为情报给出去
        return (
            {x.name for x in tpl.fields} | {d.name for d in tpl.derived} | {NAME_FIELD}
            if tpl
            else set()
        )

    @staticmethod
    def _group(pack: RulePack, template: str, group: str) -> GroupDef | None:
        tpl = pack.template(template)
        return next((g for g in tpl.groups if g.name == group), None) if tpl else None

    def _route_sightings(self, game_id: str) -> list[PatchOp]:
        """本轮途中的目击：按各人的路线连续地算（不取样），每一方对每个对象记下本轮最后一次察觉得到的时刻
        （每轮开始时的记录赶不上路上擦肩而过的）。只记目击，不改别的。"""
        state = self._state(game_id)
        now, end = self.round_window(game_id)
        if end <= now or not self.activities(game_id):
            return []
        marks: dict[str, dict[str, int]] = {}
        for sp in self._spans(game_id, now, end):
            t = int(min(sp.end, end))
            if t <= now:
                continue
            side = sightings.side_of(state, sp.observer)
            got = marks.setdefault(sp.target, {})
            got[side] = max(got.get(side, t), t)
        return sightings.stamp_ops(state, marks)

    def _route_detections(self, game_id: str) -> list[PatchOp]:
        """途中补掷侦查成功的：观察者从此发现了目标（记进目标的 detected_by；离开气息范围后下一轮开始时忘掉）。"""
        state = self._state(game_id)
        add: dict[str, set[str]] = {}
        for o, x in self._round_found(game_id):
            add.setdefault(x, set()).add(o)
        ops: list[PatchOp] = []
        for x, obs in sorted(add.items()):
            ent = _obj(_obj(state.get("entities")).get(x))
            if not ent:
                continue
            have = {str(v) for v in _list(ent.get("detected_by"))}
            if obs <= have:
                continue
            ops.append(
                PatchOp(
                    op="add",
                    path=f"/entities/{x}/detected_by",
                    value=list[JsonValue](sorted(have | obs)),
                )
            )
        return ops

    def _record_sightings(self, game_id: str, round_no: int) -> None:
        """每轮开始时：每一方此刻察觉到的实体记一次目击（技能的 seen_within 按它判）。"""
        state = self._state(game_id)
        space = self._space(game_id)
        seconds = int(cast(int, state.get("game_seconds", 0)))
        found = sightings.observe(space, lambda e: self._dead(state, e))
        ops = sightings.stamp_ops(state, sightings.sight_marks(found, seconds))
        if ops:
            self._events.append(
                game_id, round_no, [self._patch_event(ops, cause="sighting", actor=ENGINE)]
            )

    def _known_intel(self, game_id: str) -> intel.Known:
        return intel.known(self._events.view_for(game_id, KP, types=["intel_gained"]))

    def _insights(self, game_id: str, round_no: int) -> None:
        """规则包的“看见就知道”：一轮开始时按此刻的感知算，玩家还不知道（或者值变了）的记进日志。"""
        pack = self.rulepack(game_id)
        if not pack.insights:
            return
        state = self._state(game_id)
        space = self._space_for(self._map(game_id), state, pack)
        seconds = int(cast(int, state.get("game_seconds", 0)))
        have = self._known_intel(game_id)
        evs: list[NewEvent] = []
        found = intel.sight(space, self._dice.faces, seconds, lambda e: self._dead(state, e))
        for (pid, about), facts in sorted(found.items()):
            new = intel.fresh(have.get((pid, about), []), facts)
            if new:
                evs.append(intel.event(pid, about, new, round_no, seconds, ENGINE))
        if evs:
            self._events.append(game_id, round_no, evs)

    # ================= 结盟与友军 =================

    def alliances(self, game_id: str) -> alliance.Alliances:
        return alliance.fold(self._events.view_for(game_id, KP, types=[alliance.CHANGE]))

    def _allied(self, state: State, pacts: alliance.Alliances, a: str, b: str) -> bool:
        """两个实体是不是友军：同一个，同一个玩家控制的，或者控制它们的玩家结了盟。NPC 只和自己是友军。"""
        if a == b:
            return True
        pa, pb = self._owner(state, a), self._owner(state, b)
        return pa is not None and pb is not None and pacts.allied(pa, pb)

    def _player_label(self, game_id: str, viewer: str, other: str, state: State) -> str:
        """viewer 对另一个玩家的叫法：他认识的那个玩家的角色的代号；一个都不认识就是“某人”。"""
        mine = {str(e) for e in _list(_obj(state.get("controls")).get(other))}
        labels = [
            p.mention for p in self.names(game_id, viewer).of_kind("seen") if p.entity in mine
        ]
        return "、".join(sorted(labels)) or self._unknown_word(game_id)

    def _alliance_events(
        self, game_id: str, change: dict[str, JsonValue], notices: dict[str, str], state: State
    ) -> list[Event]:
        """记一条结盟变化（只有 KP 看得到），再给每个当事玩家一条通知（带他对另一方的叫法）。"""
        r = self.game(game_id).current_round
        evs = [
            NewEvent(
                type="alliance_change",
                actor=ENGINE,
                visibility=Visibility.kp_only(),
                payload=change,
            )
        ]
        for pid, other in sorted(notices.items()):
            evs.append(
                NewEvent(
                    type="alliance_notice",
                    actor=ENGINE,
                    visibility=Visibility.to(pid),
                    payload={
                        "kind": change.get("kind"),
                        "label": self._player_label(game_id, pid, other, state),
                        "mine": change.get("by") == pid,
                    },
                )
            )
        return self._events.append(game_id, r, evs)

    def propose_alliance(self, game_id: str, player_id: str, ref: str) -> AllianceView:
        """向某个角色的玩家提出结盟。对方也向我提过的话直接结成。对着 NPC 提的没人回应，一直挂着。"""
        with self._lock:
            state = self._state(game_id)
            entity = self.names(game_id, player_id).entity(ref)
            other = self._owner(state, entity)
            if other == player_id:
                raise ValidationFailed("alliance.self")
            pacts = self.alliances(game_id)
            if other is not None and pacts.allied(player_id, other):
                raise ValidationFailed("alliance.already")
            mine = [p for p in pacts.pending.values() if p.by == player_id and p.entity == entity]
            if mine:
                raise ValidationFailed("alliance.pending")
            back = next(
                (p for p in pacts.pending.values() if p.by == other and p.to == player_id), None
            )
            if other is not None and back is not None:
                self._alliance_events(
                    game_id,
                    {"kind": "formed", "players": cast(JsonValue, sorted([player_id, other]))},
                    {player_id: other, other: player_id},
                    state,
                )
            else:
                self._alliance_events(
                    game_id,
                    {"kind": "proposed", "by": player_id, "to": other, "entity": entity},
                    {player_id: other or ""} | ({other: player_id} if other else {}),
                    state,
                )
            return self.alliance_view(game_id, player_id)

    def answer_alliance(
        self, game_id: str, player_id: str, proposal: int, accept: bool
    ) -> AllianceView:
        with self._lock:
            state = self._state(game_id)
            p = self.alliances(game_id).pending.get(proposal)
            if p is None or p.to != player_id:
                raise NotFound("alliance.not_found", id=proposal)
            if accept:
                change: dict[str, JsonValue] = {
                    "kind": "formed",
                    "players": cast(JsonValue, sorted([p.by, player_id])),
                }
            else:
                change = {"kind": "declined", "proposal": proposal, "by": player_id}
            self._alliance_events(game_id, change, {player_id: p.by, p.by: player_id}, state)
            return self.alliance_view(game_id, player_id)

    def withdraw_alliance(self, game_id: str, player_id: str, item: int) -> AllianceView:
        """撤回自己提的结盟，或者解除已经结成的（单方面就行，对方会收到通知）。"""
        with self._lock:
            state = self._state(game_id)
            pacts = self.alliances(game_id)
            prop = pacts.pending.get(item)
            pact = pacts.pacts.get(item)
            if prop is not None and prop.by == player_id:
                notices = {player_id: prop.to or ""} | ({prop.to: player_id} if prop.to else {})
                change: dict[str, JsonValue] = {
                    "kind": "cancelled",
                    "proposal": item,
                    "by": player_id,
                }
            elif pact is not None and player_id in pact.players:
                other = next(x for x in pact.players if x != player_id)
                notices = {player_id: other, other: player_id}
                change = {"kind": "broken", "pact": item, "by": player_id}
            else:
                raise NotFound("alliance.not_found", id=item)
            self._alliance_events(game_id, change, notices, state)
            return self.alliance_view(game_id, player_id)

    def alliance_view(self, game_id: str, player_id: str) -> AllianceView:
        state = self._state(game_id)
        pacts = self.alliances(game_id)

        def who(other: str | None, entity: str = "") -> str:
            if other:
                return self._player_label(game_id, player_id, other, state)
            h = self._handles.get(player_id, entity) if entity else None
            return f"@{h.label}" if h is not None else self._unknown_word(game_id)

        return AllianceView(
            incoming=tuple(
                AllianceItem(id=p.id, who=who(p.by))
                for p in pacts.pending.values()
                if p.to == player_id
            ),
            outgoing=tuple(
                AllianceItem(id=p.id, who=who(p.to, p.entity))
                for p in pacts.pending.values()
                if p.by == player_id
            ),
            allies=tuple(
                AllianceItem(id=x.id, who=who(next(p for p in x.players if p != player_id)))
                for x in pacts.pacts.values()
                if player_id in x.players
            ),
        )

    def alliances_for_kp(self, game_id: str) -> list[list[str]]:
        """KP 看的：每个结盟两边玩家控制的实体。"""
        state = self._state(game_id)
        controls = _obj(state.get("controls"))
        return [
            sorted(str(e) for pid in sorted(x.players) for e in _list(controls.get(pid)))
            for x in self.alliances(game_id).pacts.values()
        ]

    def _auras(self, game_id: str, round_no: int) -> None:
        """光环：一轮开始时按此刻的位置，把每个光环条目的常驻加成作为状态发给圈里符合条件的人（包括自己），
        出了圈的收回。状态的公式在光环主人身上求好（只留被修正的那个名字），记成 state_patch。"""
        pack = self.rulepack(game_id)
        state = self._state(game_id)
        space = self._space_for(self._map(game_id), state, pack)
        pacts = self.alliances(game_id)
        ents = _obj(state.get("entities"))
        want: dict[str, list[JsonValue]] = {eid: [] for eid in ents}
        for src in sorted(ents):
            body = space.bodies.get(src)
            if body is None or self._dead(state, src):
                continue
            ent = _obj(ents.get(src))
            template = str(ent.get("template", ""))
            peers = peers_of(state, src)
            sheet = _obj(self._rules.full_sheet(pack, template, ent.get("sheet"), peers))
            toggles = _obj(sheet.get("toggles"))
            for hit in entry_refs.usable(sheet):
                row = hit.row
                if row.get("is_use"):
                    # 物品的开关用途上的光环：开着的时候才有（例如开着的护盾类物品保护身边的同伴）
                    key = f"{hit.owner}{USE_SEP}{row.get('use_name')}"
                    if not row.get("toggle") or not toggles.get(key, row.get("default_on")):
                        continue
                try:
                    cfg = self._cfg(row)
                except ValidationFailed:
                    continue
                if cfg.aura is None or cfg.aura.radius is None:
                    continue
                effects = [
                    *self._rules.bonus_effects(str(row.get("bonus") or "")),
                    *(
                        Effect.model_validate(x)
                        for x in _list(row.get("effects"))
                        if isinstance(x, dict)
                    ),
                ]
                # 只有说明的（由 KP 理解的）也挂上，KP 看得到谁受着这个光环的影响
                effects = [
                    x
                    for x in effects
                    if (x.is_mechanical and "." not in (x.target or ""))
                    or (x.target is None and x.description.strip())
                ]
                cols = _obj(row.get("fields"))
                label = str(row.get("name") or hit.owner)
                for eid in sorted(ents):
                    other = space.bodies.get(eid)
                    if other is None or self._dead(state, eid):
                        continue
                    if self._spatial.distance(body.pos, other.pos) > cfg.aura.radius:
                        continue
                    friend = self._allied(state, pacts, src, eid)
                    if not _affects(cfg.affects, src, eid, friend):
                        continue
                    if cfg.guard and eid != src:
                        want[eid].append(
                            Status(
                                tag=f"aura:{src}:{label}:guard",
                                source=src,
                                modifier=Effect(
                                    description=f"{label}：受 {src} 守护，敌人对他用的技能落到 {src} 身上"
                                ),
                            ).model_dump(mode="json")
                        )
                    for i, eff in enumerate(effects):
                        if eff.target is None or eff.formula is None:
                            mod = Effect(description=f"{label}：{eff.description}")
                        else:
                            formula = self._aura_formula(eff.formula, cols)
                            if formula is None:
                                continue
                            mod = Effect(
                                description=eff.description or label,
                                target=eff.target,
                                formula=formula,
                            )
                        want[eid].append(
                            Status(
                                tag=f"aura:{src}:{label}:{i}", source=src, modifier=mod
                            ).model_dump(mode="json")
                        )
        ops: list[PatchOp] = []
        for eid, auras in sorted(want.items()):
            sheet = _obj(_obj(ents.get(eid)).get("sheet"))
            have = [x for x in _list(sheet.get("statuses"))]
            kept = [x for x in have if not str(_obj(x).get("tag", "")).startswith("aura:")]
            if [x for x in have if x not in kept] != auras:
                ops.append(
                    PatchOp(op="add", path=f"/entities/{eid}/sheet/statuses", value=[*kept, *auras])
                )
        if ops:
            self._validated(game_id, state, ops)
            self._events.append(
                game_id, round_no, [self._patch_event(ops, cause="aura", actor=ENGINE)]
            )

    def _guardian(self, state: State, source: str, victim: str) -> str | None:
        """守护 victim 的人（光环发的守护状态）；守护者是使用者自己、已经死了或不在了的不算。"""
        ents = _obj(state.get("entities"))
        for st in _list(_obj(_obj(ents.get(victim)).get("sheet")).get("statuses")):
            s = _obj(st)
            tag, g = str(s.get("tag", "")), str(s.get("source", ""))
            if not (tag.startswith("aura:") and tag.endswith(":guard")):
                continue
            if g and g not in (victim, source) and g in ents and not self._dead(state, g):
                return g
        return None

    @staticmethod
    def _aura_formula(formula: str, cols: Mapping[str, JsonValue]) -> str | None:
        """光环加成的公式：this.<列> 换成光环主人这一条的值，其余的（self.…）留给带着加成的人自己算。"""
        try:
            node = f.parse(formula)
        except f.FormulaError:
            return None
        values: dict[str, f.Value] = {}
        for name in f.names(node):
            if name.startswith("this."):
                v = cols.get(name[5:])
                if isinstance(v, bool):
                    v = 1.0 if v else 0.0
                if not isinstance(v, int | float | str):
                    return None
                values[name] = float(v) if isinstance(v, int | float) else v
        return f.to_text(node, values)

    @staticmethod
    def _intel_labels(book: NameBook) -> dict[str, str]:
        """情报里提到的人按这个玩家的叫法写：自己的角色写名字，看见过的写 @代号（情报是“他是谁”，不用气息编号）。"""
        return {p.entity: p.mention for p in book.of_kind("own", "seen")}

    def _unknown_word(self, game_id: str) -> str:
        return "某人" if self.game(game_id).settings.kp_language == "zh" else "someone"

    def player_intel(
        self, game_id: str, player_id: str, book: NameBook | None = None
    ) -> dict[str, tuple[IntelFact, ...]]:
        """这个玩家知道的关于别人的事：实体 id -> 情报（线索里提到的实体换成他的叫法）。"""
        evs = self._events.view_for(game_id, player_id, types=["intel_gained"])
        labels = self._intel_labels(book or self.names(game_id, player_id))
        unknown = self._unknown_word(game_id)
        out: dict[str, tuple[IntelFact, ...]] = {}
        for (pid, about), facts in intel.known(evs).items():
            if pid != player_id:
                continue
            out[about] = tuple(
                f.model_copy(update={"text": intel.fill(f.text, labels, unknown)}) if f.text else f
                for f in facts
            )
        return out

    def intel_event_view(
        self,
        game_id: str,
        player_id: str,
        payload: dict[str, JsonValue],
        book: NameBook | None = None,
    ) -> dict[str, JsonValue]:
        """intel_gained 事件给玩家看的样子：实体 id 换成他的代号引用和叫法，线索里的实体换成他的叫法。"""
        about = str(payload.get("about"))
        book = book or self.names(game_id, player_id)
        h = book.known_as(about)
        labels = self._intel_labels(book)
        unknown = self._unknown_word(game_id)
        facts: list[JsonValue] = []
        raw = payload.get("facts")
        for x in raw if isinstance(raw, list) else []:
            f = IntelFact.model_validate(x)
            if f.text:
                f = f.model_copy(update={"text": intel.fill(f.text, labels, unknown)})
            facts.append(f.model_dump(mode="json"))
        return {
            "ref": h.ref if h else None,
            "label": h.label if h else unknown,
            "facts": facts,
            "game_seconds": payload.get("game_seconds"),
        }

    def known_intel_all(self, game_id: str) -> dict[str, dict[str, list[JsonValue]]]:
        """给 KP：每个玩家已经知道的关于别人的事（实体 id），免得重复透露、也好循序渐进。"""
        out: dict[str, dict[str, list[JsonValue]]] = {}
        for (pid, about), facts in self._known_intel(game_id).items():
            out.setdefault(pid, {})[about] = intel.dump(facts)
        return out

    def _kp_intel_events(
        self,
        game_id: str,
        adj: Adjudication,
        space: Space,
        round_no: int,
        seconds: int,
        state: State | None = None,
    ) -> list[NewEvent]:
        out: list[NewEvent] = []
        have = self._known_intel(game_id)
        for x in adj.intel:
            facts: list[IntelFact] = []
            if x.text.strip():
                facts.append(intel.note(self._link_places(game_id, x.text.strip(), state), seconds))
            facts += intel.facts_about(space, x.about, x.fields, (), "kp", seconds)
            new = intel.fresh(have.get((x.player, x.about), []), facts)
            if new:
                have[(x.player, x.about)] = [*have.get((x.player, x.about), []), *new]
                out.append(intel.event(x.player, x.about, new, round_no, seconds, KP))
        return out

    def _public_intel_events(
        self,
        game_id: str,
        items: Sequence[PublicIntelIn],
        space: Space,
        round_no: int,
        seconds: int,
        state: State | None = None,
    ) -> list[NewEvent]:
        """公开的情报：告诉每个玩家（控制这个实体的玩家除外），不要求见过。"""
        out: list[NewEvent] = []
        have = self._known_intel(game_id)
        for x in items:
            for p in self._active_players(game_id):
                if x.about in self.controlled(game_id, p.id):
                    continue
                facts: list[IntelFact] = []
                if x.text.strip():
                    facts.append(
                        intel.note(self._link_places(game_id, x.text.strip(), state), seconds)
                    )
                facts += intel.facts_about(space, x.about, x.fields, (), "kp", seconds)
                new = intel.fresh(have.get((p.id, x.about), []), facts)
                if new:
                    have[(p.id, x.about)] = [*have.get((p.id, x.about), []), *new]
                    out.append(intel.event(p.id, x.about, new, round_no, seconds, KP))
        return out

    def _map(self, game_id: str) -> MapData:
        g = self.game(game_id)
        return self._maps.load(g.map_id) if g.map_id else EMPTY_MAP

    def _space_for(self, m: MapData, state: State, pack: RulePack) -> Space:
        return Space(spatial=self._spatial, m=m, state=state, pack=pack, rules=self._rules)

    def _space(self, game_id: str) -> Space:
        return self._space_for(self._map(game_id), self._state(game_id), self.rulepack(game_id))

    def _appearance(
        self, state: State, pack: RulePack, entity_id: str, by_others: bool = True
    ) -> str:
        """角色卡上的外观描述。别人能不能拿到由视觉通道决定（调用的一方先判断看没看见）。"""
        del by_others
        ent = _obj(_obj(state.get("entities")).get(entity_id))
        tpl = pack.template(str(ent.get("template", "")))
        if tpl is None:
            return ""
        v = _obj(_obj(ent.get("sheet")).get("fields")).get(tpl.appearance_field)
        return v if isinstance(v, str) else ""

    def _who(self, state: State, pack: RulePack, entity_id: str) -> str | None:
        """给玩家看的“是谁干的”：外观（调用的一方只在看得见时调用）。"""
        return self._appearance(state, pack, entity_id) or None

    def appearance_of(self, game_id: str, entity_id: str, by_others: bool = True) -> str:
        return self._appearance(self._state(game_id), self.rulepack(game_id), entity_id, by_others)

    def _entity_name(self, state: State, entity_id: str, pack: RulePack | None = None) -> str:
        """自己的角色在游戏页上叫什么：名字保密的（例如真名）显示代号，否则是名字。"""
        ent = _obj(_obj(state.get("entities")).get(entity_id))
        sheet = _obj(ent.get("sheet"))
        tpl = pack.template(str(ent.get("template", ""))) if pack else None
        if tpl is not None:
            return tpl.display_name(sheet) or entity_id
        name = sheet.get("name")
        return name if isinstance(name, str) else entity_id

    def refresh_handles(self, game_id: str) -> list[tuple[str, str]]:
        """为每个玩家此刻感知到的实体确保有代号，自己的实体用角色名。返回还没命名的 (玩家, 实体)。"""
        with self._lock:
            space = self._space(game_id)
            state = space.state
            for pid, ents in space.controls.items():
                for e in ents:
                    h = self._handles.get(pid, e)
                    # 自己的角色：标签跟着角色卡上显示的名字走（改了代号就跟着变）
                    name = self._entity_name(state, e, self.rulepack(game_id))
                    if h is None or h.auto or not h.label.startswith(name):
                        self._handles.ensure(pid, e)
                        try:
                            self._handles.set_label(pid, e, name, by_player=True)
                        except ValidationFailed:
                            self._handles.set_label(pid, e, f"{name} ({e[-4:]})", by_player=True)
                # 代号只给看见的人：只感到气息的不起代号（每轮匿名，见 _anon_presence）
                for other in sorted(space.player_sees(pid)):
                    self._handles.ensure(pid, other)
            return self.unnamed_handles(game_id)

    def ensure_handles(self, game_id: str, player_id: str, entity_ids: Iterable[str]) -> None:
        """本轮的结果里提到了这些人：这个玩家见到了他们，先建好代号（写反馈之前起好外号，反馈里就用外号）。
        不存在的实体和他自己的角色跳过。"""
        with self._lock:
            ents = _obj(self._state(game_id).get("entities"))
            mine = set(self.controlled(game_id, player_id))
            # 本轮只感到过气息的人不起代号（反馈里用匿名编号）
            sensed = self._round_presence_only(game_id, player_id)
            for eid in sorted(set(entity_ids)):
                if eid in ents and eid not in mine and eid not in sensed:
                    self._handles.ensure(player_id, eid)

    def untokened_entities(self, game_id: str, adj: Adjudication) -> list[Problem]:
        """裁定里玩家会读到的文字用名字或外貌提到了实体、却没写 {{实体ID}}（只是提醒，见 untokened）。"""
        state = self._state(game_id)
        pack = self.rulepack(game_id)
        looks: dict[str, Looks] = {}
        for eid, ent in _obj(state.get("entities")).items():
            name = _obj(_obj(ent).get("sheet")).get("name")
            shown = self._entity_name(state, eid, pack)
            names = {x for x in (name, shown) if isinstance(x, str) and x != eid}
            appearance = self._appearance(state, pack, eid)
            looks[eid] = Looks(tuple(sorted(names)), appearance)
        texts: list[tuple[str, str]] = []
        for i, o in enumerate(adj.outcomes):
            texts.append((f"outcomes[{i}].result", o.result))
            texts += [(f"outcomes[{i}].observations[{j}]", x) for j, x in enumerate(o.observations)]
        for i, enc in enumerate(adj.encounters):
            texts += [(f"encounters[{i}].observed_by.{p}", x) for p, x in enc.observed_by.items()]
        texts += [(f"public_events[{i}]", x) for i, x in enumerate(adj.public_events)]
        texts += [(f"intel[{i}].text", x.text) for i, x in enumerate(adj.intel)]
        texts += [(f"public_intel[{i}].text", x.text) for i, x in enumerate(adj.public_intel)]
        return [
            Problem(code="adj.entity_untokened", path=path, params={"entity": eid, "matched": hit})
            for path, text in texts
            for eid, hit in untokened(text, looks)
        ]

    def unnamed_handles(self, game_id: str) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        for p in self._active_players(game_id):
            mine = set(self.controlled(game_id, p.id))
            for h in self._live_handles(p.id):
                if h.auto and not h.named and h.entity_id not in mine:
                    out.append((p.id, h.entity_id))
        return out

    def handle_context(self, game_id: str, player_id: str, entity_id: str) -> tuple[str, list[str]]:
        """“外观代号”调用的上下文：对方的外观描述、该玩家已有的代号。"""
        state = self._state(game_id)
        appearance = self._appearance(state, self.rulepack(game_id), entity_id)
        # 已有的外号（避免重名）：还没起名的临时编号（#3 这种）和自己的角色（名字）不算
        mine = set(self.controlled(game_id, player_id))
        labels = [
            h.label
            for h in self._live_handles(player_id)
            if h.entity_id != entity_id and h.entity_id not in mine and not (h.auto and not h.named)
        ]
        return appearance, labels

    def set_handle_label(self, player_id: str, entity_id: str, label: str) -> Handle:
        """由“外观代号”调用命名。不覆盖玩家自己改过的名字。"""
        return self._handles.set_label(player_id, entity_id, label, by_player=False)

    def rename_handle(
        self, player_id: str, ref: str, label: str | None = None, note: str | None = None
    ) -> Handle:
        """玩家给代号改名或加私人备注，只影响自己的显示。"""
        h = self._handles.by_ref(player_id, ref)
        if h is None:
            raise NotFound("handle.not_found")
        if label is not None:
            h = self._handles.set_label(player_id, h.entity_id, label, by_player=True)
        if note is not None:
            h = self._handles.set_note(player_id, h.entity_id, note)
        return h

    def resolve_mentions(
        self, game_id: str, player_id: str, text: str
    ) -> tuple[str, list[TargetRef]]:
        """把行动文本里的 `@[文字](ref)` 换成给 KP 解析用的写法，并给出对应的实体 ID 或地物 id。

        人换成该玩家的代号（@代号）；地图上点的位置和地物保留确切的引用（@[文字](point:x,y,z)、
        @[地物名](feature:<id>)），不然 KP 只看到一个名字，远一点的地方就对不上。
        ref 不属于这个玩家时拒绝：玩家只能 @ 引擎给出的代号。
        """
        m = self._map(game_id)
        book = self.names(game_id, player_id)
        labels: dict[str, str] = {}
        targets: list[TargetRef] = []
        for mt in find_mentions(text):
            if mt.is_point:
                pt = mt.point
                if pt is None or not self._spatial.in_bounds(m, pt):
                    raise ValidationFailed("mention.bad_point", ref=mt.ref)
                labels[mt.ref] = f"[{mt.text}]({mt.ref})"
                targets.append(TargetRef(kind="point", point=pt))
                continue
            if mt.is_feature:
                f = m.feature(mt.feature_id)
                if f is None:
                    raise ValidationFailed("mention.unknown", ref=mt.ref)
                labels[mt.ref] = f"[{mt.text or f.name or f.id}](feature:{f.id})"
                targets.append(TargetRef(kind="feature", id=f.id))
                continue
            who = book.persona(mt.ref)
            if who is None:
                raise ValidationFailed("mention.unknown", ref=mt.ref)
            labels[mt.ref] = who.label
            targets.append(TargetRef(kind="entity", id=who.entity))
        return replace_mentions(text, labels), targets

    def _anon_label(self, game_id: str, player_id: str, eid: str, round_no: int) -> tuple[str, str]:
        """只感到气息的人的匿名编号和称呼：只由（局、轮、玩家、实体）的散列决定，每轮换一套，
        和代号、情报都不挂钩；同一轮里给这个玩家的始终一样（写反馈时和下一轮的画面对得上）。"""
        h = hashlib.sha256(f"{game_id}:{round_no}:{player_id}:{eid}".encode()).hexdigest()
        code = "".join(
            ANON_CODE[int(h[12 + 2 * i : 14 + 2 * i], 16) % len(ANON_CODE)] for i in range(2)
        )
        lang = self.game(game_id).settings.kp_language
        label = f"气息{code}" if lang.startswith("zh") else f"Presence {code}"
        return ANON_PREFIX + h[:12], label

    @staticmethod
    def _presence_only(space: Space, player_id: str) -> set[str]:
        """这个玩家（space 是他的时间点的世界）此刻只感到气息、没看见的人。"""
        mine = set(space.controls.get(player_id, []))
        sensed: set[str] = set()
        for e in mine:
            sensed |= set(space.senses(e))
        return sensed - mine - space.player_sees(player_id)

    def _round_presence_only(self, game_id: str, player_id: str) -> set[str]:
        """本轮里这个玩家只感到过气息、一次都没看见的人（写反馈时用）。"""
        now, end = self.round_window(game_id)
        mine = set(self.controlled(game_id, player_id))
        sensed: set[str] = set()
        seen: set[str] = set()
        for s in self._spans(game_id, now, end):
            if s.observer in mine and s.target not in mine:
                (seen if s.channel == SIGHT else sensed).add(s.target)
        start, stop = self._round_spaces(game_id)
        for sp in (start, stop):
            seen |= sp.player_sees(player_id)
            for e in mine:
                sensed |= set(sp.senses(e)) - mine
        return sensed - seen

    def _anon_presence(
        self, game_id: str, player_id: str, ahead: bool = False, space: Space | None = None
    ) -> dict[str, tuple[str, str]]:
        """只感到气息的人：实体 -> (匿名编号, 称呼)。ahead=True 是写反馈时用的（本轮里只感到过气息的人，
        编号按下一轮算：玩家在下一轮读到反馈，和那时画面上的编号一样）。"""
        try:
            r = self.round(game_id).no
        except NotFound:
            return {}  # 还没开局：谁也察觉不到谁
        ids = (
            self._round_presence_only(game_id, player_id)
            if ahead
            else self._presence_only(space or self._player_space(game_id, player_id), player_id)
        )
        return {
            eid: self._anon_label(game_id, player_id, eid, r + (1 if ahead else 0)) for eid in ids
        }

    def names(self, game_id: str, player_id: str, ahead: bool = False) -> NameBook:
        """这一局的每个实体在这个玩家眼里是谁：自己的角色（名字）、看见过的人（代号）、此刻只感到气息的人
        （匿名编号，哪怕以前看见过、有代号）。发给玩家的东西里提到实体、玩家发来的引用翻译回实体，都只经过它，
        实体编号（可能就是真名，例如按身份起的 NPC 编号）不出服务器。此刻看见、还没有代号的人在这里起好代号。
        ahead=True 是写反馈时用的：气息是本轮里只感到过的人，编号按下一轮算（见 _anon_presence）。"""
        return self._names(game_id, player_id, ahead)

    def _names(
        self, game_id: str, player_id: str, ahead: bool = False, space: Space | None = None
    ) -> NameBook:
        """names；space 是调用的一方已经算好的这个玩家的时间点的世界（省得再算一遍）。"""
        with self._lock:
            state = self._state(game_id)
            pack = self.rulepack(game_id)
            mine = self.controlled(game_id, player_id)
            if not ahead:
                space = space or self._player_space(game_id, player_id)
                for other in sorted(space.player_sees(player_id)):
                    self._handles.ensure(player_id, other)
            out: list[Persona] = []
            for e in mine:
                h = self._handles.get(player_id, e) or self._handles.ensure(player_id, e)
                out.append(
                    Persona(
                        ref=h.ref, entity=e, label=self._entity_name(state, e, pack), kind="own"
                    )
                )
            out += [
                Persona(ref=h.ref, entity=h.entity_id, label=h.label, kind="seen", note=h.note)
                for h in self._live_handles(player_id)
                if h.entity_id not in mine
            ]
            out += [
                Persona(ref=ref, entity=eid, label=label, kind="sensed")
                for eid, (ref, label) in sorted(
                    self._anon_presence(game_id, player_id, ahead, space).items()
                )
            ]
            return NameBook(personas=tuple(out))

    def entity_ids(self, game_id: str) -> list[str]:
        """这一局全部实体的编号（服务器内部用，例如把发给玩家的报错里的实体编号换成他的叫法，不能发给玩家）。"""
        return sorted(_obj(self._state(game_id).get("entities")))

    def handles(self, player_id: str) -> list[Handle]:
        """代号表本身（管理代号用：起外号、改名）。给玩家称呼实体用 names。"""
        return self._live_handles(player_id)

    def _live_handles(self, player_id: str) -> list[Handle]:
        """这个玩家对现存实体的代号。实体被删掉了（改卡重新通过换掉的旧角色、到期的召唤物、
        管理员删掉的），代号随之作废：不再列出、不再起外号。实体编号不复用，作废的代号不会安到别人头上。"""
        ents = _obj(self._state(self.player(player_id).game_id).get("entities"))
        return [h for h in self._handles.list(player_id) if h.entity_id in ents]

    def _notices(self, game_id: str, player_id: str) -> list[Event]:
        """该玩家被通知（开场私信、反馈、对话）的事件，按先后。"""
        evs = self._events.view_for(
            game_id,
            player_id,
            types=["feedback", "pm_kp", "talk_invited", "talk_accepted", "talk_ended"],
        )
        return [e for e in evs if e.type != "pm_kp" or e.payload.get("kind") == "opening"]

    def _last_notice(self, game_id: str, player_id: str) -> Event | None:
        """该玩家最近一次被通知的事件。"""
        evs = self._notices(game_id, player_id)
        return evs[-1] if evs else None

    def _notice_seconds(self, game_id: str, e: Event) -> int:
        v = e.payload.get("game_seconds")
        if isinstance(v, int):
            return v
        if e.type == "pm_kp":
            return 0
        return int(cast(int, self.rebuild_state(game_id, e.seq).get("game_seconds", 0)))

    def player_seconds(self, game_id: str, player_id: str) -> int:
        """该玩家自己的时间：上一次被通知时的游戏内时刻。没被通知的玩家看不到时间往前走。"""
        e = self._last_notice(game_id, player_id)
        return 0 if e is None else self._notice_seconds(game_id, e)

    def event_seconds(self, game_id: str, player_id: str, seqs: list[int]) -> dict[int, int]:
        """每条事件发生在该玩家自己时间里的哪一刻（他当时最近一次被通知时的游戏内时刻）。
        开场之前的事件不在里面。按玩家自己的时间算，别人的回合推进不会从这里漏出来。"""
        marks = [
            (e.seq, self._notice_seconds(game_id, e)) for e in self._notices(game_id, player_id)
        ]
        keys = [m[0] for m in marks]
        out: dict[int, int] = {}
        opening = [
            x.seq
            for x in self._events.view_for(game_id, player_id, types=["broadcast"])
            if x.payload.get("kind") == "opening"
        ]
        for seq in seqs:
            i = bisect.bisect_right(keys, seq)
            if i:
                out[seq] = marks[i - 1][1]
            elif seq in opening:
                out[seq] = 0  # 开场广播：和开场私信同一刻
        return out

    def _player_state(self, game_id: str, player_id: str) -> State:
        """该玩家看到的世界。轮到他行动时就是现在；行动还在进行时，是他上一次被通知时那一刻的状态。"""
        e = self._last_notice(game_id, player_id)
        if e is None or self.idle_entities(game_id, player_id):
            return self._state(game_id)
        key = (game_id, e.seq)
        hit = self._view_cache.get(key)
        if hit is None:
            hit = self.rebuild_state(game_id, e.seq)
            if len(self._view_cache) > 256:
                self._view_cache.clear()
            self._view_cache[key] = hit
        return hit

    def _player_space(self, game_id: str, player_id: str) -> Space:
        return self._space_for(
            self._map(game_id), self._player_state(game_id, player_id), self.rulepack(game_id)
        )

    def viewshed(self, game_id: str, player_id: str, entity_id: str) -> tuple[ViewSlab, ...]:
        """我的一个角色此刻（我的时间点）视觉看得到的空间：按视线和楼层算好的、按高度切开的一层层
        （平面坐标）。地图上画视觉范围用；看不见东西（视觉半径 0）是空的。"""
        if entity_id not in self.controlled(game_id, player_id):
            raise ValidationFailed("compose.not_yours", entity=entity_id)
        space = self._player_space(game_id, player_id)
        b = space.bodies.get(entity_id)
        if b is None or b.sight_radius <= 0:
            return ()
        m = space.map
        key = (
            m.id,
            json.dumps([c.model_dump(mode="json") for c in space.changes], sort_keys=True),
            b.pos.model_dump_json(),
            b.inside,
            b.sight_radius,
        )
        hit = self._viewshed_cache.get(key)
        if hit is None:
            hit = self._spatial.viewshed(m, space.changes, b.pos, b.inside, b.sight_radius)
            if len(self._viewshed_cache) > 256:
                self._viewshed_cache.clear()
            self._viewshed_cache[key] = hit
        return hit

    def scene(self, game_id: str, player_id: str) -> Scene:
        """我的各实体在我的时间点的位置、各自的在场列表，以及我已知的地图变化。感知不到的实体不出现。"""
        space = self._player_space(game_id, player_id)
        state = space.state
        mine = space.controls.get(player_id, [])
        book = self._names(game_id, player_id, space=space)
        pack = self.rulepack(game_id)
        own: list[OwnEntity] = []
        corpses: set[str] = set()  # 此刻看得见的尸体：看见了就知道他死了
        for e in mine:
            ent = _obj(space.entities.get(e))
            presence: list[PresenceEntry] = []
            for other in space.perceived_by(e):
                if other in mine:
                    continue
                b = space.bodies[other]
                dead = self._dead(state, other)
                who = book.now(other)
                if who is None:
                    continue  # names 给此刻看见的人都起好了代号，这里不会发生
                if who.kind == "sensed":
                    # 只感到气息：匿名编号，不给代号和备注（不能借它们认出是谁）；尸体没有气息
                    if not dead:
                        presence.append(
                            PresenceEntry(
                                ref=who.ref,
                                label=who.label,
                                pos=b.pos,
                                inside=b.inside,
                                sensed=True,
                            )
                        )
                    continue
                if dead:
                    corpses.add(other)
                presence.append(
                    PresenceEntry(
                        ref=who.ref,
                        label=who.label,
                        note=who.note,
                        pos=b.pos,
                        inside=b.inside,
                        dead=dead,
                    )
                )
            presence.sort(key=lambda x: (x.label, x.ref))
            inside = ent.get("inside")
            places = placements_of(state.get("placements"))
            seen_places = tuple(
                PlacementSeen(
                    ref=hashlib.sha256(f"{player_id}:{plid}".encode()).hexdigest()[:12],
                    label=places[plid].entry if places[plid].owner == e else "",
                    pos=places[plid].pos,
                    radius=places[plid].radius,
                    mine=places[plid].owner == e,
                    building=places[plid].building if places[plid].owner == e else None,
                )
                for plid in perceived_placements(space, e)
            )
            me = space.bodies.get(e)
            tpl = pack.template(str(ent.get("template", "")))
            own.append(
                OwnEntity(
                    ref=book.ref(e),
                    name=self._entity_name(state, e, pack),
                    pos=point_of(ent.get("pos")),
                    inside=inside if isinstance(inside, str) else None,
                    presence=tuple(presence),
                    placements=seen_places,
                    sight_radius=max(0.0, me.sight_radius) if me else 0.0,
                    presence_radius=max(0.0, me.presence_radius) if me else 0.0,
                    fly_ceiling=fly_ceiling(space, e),
                    status=status_of(self._rules, pack, tpl, ent, peers_of(state, e))
                    if tpl
                    else (),
                    **self._ride_view(game_id, space, player_id, e, mine, book),
                )
            )
        changes = tuple(
            c.model_copy(update={"known_by": ()})
            for c in space.changes
            if c.public or player_id in c.known_by
        )
        known = self.player_intel(game_id, player_id, book)

        def known_dead(eid: str) -> bool:
            """知道他死了：此刻看得见尸体，或者有死讯（见 sightings）。"""
            if eid not in _obj(state.get("entities")) or not self._dead(state, eid):
                return False
            return eid in corpses or sightings.knows_death(state, player_id, eid)

        seen = tuple(
            SeenEntry(
                ref=h.ref,
                label=h.label,
                note=h.note,
                intel=known.get(h.entity, ()),
                dead=known_dead(h.entity),
            )
            for h in sorted(book.of_kind("seen"), key=lambda x: (x.label, x.ref))
        )
        cars = tuple(
            VehicleSeen(
                id=vid,
                kind=v.kind,
                label=v.label or self._kind_label(space, v.kind),
                pos=v.pos,
                inside=v.inside,
                driver=book.ref(v.driver) if v.driver else None,
            )
            for vid, v in sorted(vehicles.vehicles_of(state).items())
            if v.owner == player_id
        )
        return Scene(entities=tuple(own), map_changes=changes, seen=seen, vehicles=cars)

    @staticmethod
    def _kind_label(space: Space, kind: str) -> str:
        vdef = vehicles.kind_of(space, kind)
        return (vdef.label or vdef.kind) if vdef is not None else kind

    def _ride_view(
        self,
        game_id: str,
        space: Space,
        player_id: str,
        e: str,
        mine: Sequence[str],
        book: NameBook,
    ) -> dict[str, Any]:
        """场景里一个自己的角色和交通工具有关的部分（见 OwnEntity）。"""
        state = space.state

        def ref(eid: str) -> str:
            return book.ref(eid, unknown="")

        rides = vehicles.table(state, "rides")
        offers = vehicles.table(state, "ride_offers")
        out: dict[str, Any] = {
            "riding": ref(rides[e]) if e in rides else None,
            "ride_offer": ref(offers[e]) if e in offers else None,
        }
        fall = falls.falling(state).get(e)
        if fall is not None:
            out["falling"] = FallView(
                height=float(cast(float, fall.get("height") or 0)),
                response=str(fall.get("response") or ""),
            )
        d = vehicles.driving(space, e)
        if d is not None:
            label = d.vdef.label or d.vdef.kind
            if d.vid is not None:
                label = vehicles.vehicles_of(state)[d.vid].label or label
            out["vehicle"] = RideView(
                id=d.vid,
                kind=d.vdef.kind,
                label=label,
                seats=vehicles.seats(space, e, d),
                passengers=tuple(ref(p) for p in vehicles.passengers(state, e)),
                pending=tuple(ref(p) for p, x in sorted(offers.items()) if x == e),
            )
            allies = self.alliances(game_id)
            seen = set(space.perceived_by(e))
            cands = [
                o
                for o in sorted(space.entities)
                if o != e
                and o not in rides
                and o not in offers
                and (owner := space.owner.get(o)) is not None
                and (o in mine or (o in seen and allies.allied(player_id, owner)))
                and vehicles.driving(space, o) is None
                and vehicles.near(space, e, o, vehicles.BOARD_RANGE)
            ]
            out["boardable"] = tuple(r for o in cands if (r := ref(o)))
        if e not in rides and d is None:
            ent = _obj(space.entities.get(e))
            here = point_of(ent.get("pos"))
            out["drivable"] = tuple(
                vid
                for vid, v in sorted(vehicles.vehicles_of(state).items())
                if v.owner == player_id
                and v.driver is None
                and here is not None
                and ent.get("inside") == v.inside
                and math.dist((here.x, here.y, here.z), (v.pos.x, v.pos.y, v.pos.z))
                <= vehicles.DRIVE_RANGE
                and (vdef := vehicles.kind_of(space, v.kind)) is not None
                and vehicles.can_drive(space, e, vdef)
            )
        return out

    def state_slice(self, game_id: str, player_id: str) -> dict[str, JsonValue]:
        """该玩家各实体感知范围内的状态，给澄清对话用。只含角色此刻能感知或已知的事。"""
        space = self._player_space(game_id, player_id)
        state = space.state
        pack = space.pack
        mine = space.controls.get(player_id, [])
        book = self._names(game_id, player_id, space=space)
        known = self.player_intel(game_id, player_id, book)
        own: list[JsonValue] = []
        for e in mine:
            ent = _obj(space.entities.get(e))
            tpl = pack.template(str(ent.get("template", "")))
            sheet = visible_sheet(tpl, space.full_sheet(e)) if tpl else {}
            perceived: list[JsonValue] = []
            for other in space.perceived_by(e):
                if other in mine:
                    continue
                b = space.bodies[other]
                who = book.now(other)
                if who is None:
                    continue
                if who.kind == "sensed":
                    # 只感到气息：不给外观和已知情报（不能借它们认出是谁）
                    perceived.append(
                        {
                            "handle": who.label,
                            "appearance": PRESENCE_ONLY,
                            "known": [],
                            "distance_m": round(
                                self._spatial.distance(space.bodies[e].pos, b.pos), 1
                            ),
                            "inside": b.inside,
                        }
                    )
                    continue
                perceived.append(
                    {
                        "handle": who.label,
                        "appearance": self._appearance(state, pack, other),
                        "known": [x.model_dump(mode="json") for x in known.get(other, ())],
                        "distance_m": round(self._spatial.distance(space.bodies[e].pos, b.pos), 1),
                        "inside": b.inside,
                    }
                )
            inside = ent.get("inside")
            own.append(
                {
                    "name": self._entity_name(state, e, self.rulepack(game_id)),
                    "template": str(ent.get("template", "")),
                    "pos": ent.get("pos"),
                    "inside": inside if isinstance(inside, str) else None,
                    "sheet": sheet,
                    "perceived": perceived,
                }
            )
        changes: list[JsonValue] = [
            {"feature": c.feature, "status": c.status, "above_z": c.above_z}
            for c in space.changes
            if c.public or player_id in c.known_by
        ]
        return {
            "game_seconds": state.get("game_seconds"),
            "entities": own,
            "known_map_changes": changes,
        }

    def _survey(self, game_id: str, space: Space, q: SpatialQuery) -> SpatialQueryResult:
        """看地图：按范围、种类、名字或类型里的词、有没有名字筛出地物，按距离（或面积、高度）排，列前 limit 个。
        有名字的路分成很多段：同名的只留一段（最近的）；没名字的路段不列（列出来也没法指）。
        剧情里起过名字的地方带上那个名字，“有没有名字”也算它。"""
        center = self._resolve_point(space, q.center, "center") if q.center is not None else None
        if center is not None and (q.radius is None or q.radius <= 0):
            raise ValidationFailed("query.missing", param="radius")
        origin = center
        if q.entity is not None:
            if q.entity not in space.bodies:
                raise ValidationFailed("query.bad_entity")
            origin = space.bodies[q.entity].pos
        named: dict[str, list[str]] = {}
        for p in places.of(self._state(game_id)).values():
            if p.feature:
                named.setdefault(p.feature, []).append(p.name)
        words = [w.casefold() for w in (q.name or "").split()]
        far = float("inf")
        keep: list[MapRow] = []
        roads: set[str] = set()
        rows = self._spatial.survey(
            space.map, space.changes, center, q.radius if center else None, origin
        )
        if q.sort == "distance":
            rows.sort(key=lambda r: (far if r.distance is None else r.distance, r.id))
        else:
            rows.sort(key=lambda r: (-(r.area if q.sort == "area" else r.height), r.id))
        for r in rows:
            r = r.model_copy(update={"place": "、".join(sorted(named.get(r.id, [])))})
            if q.kinds and r.kind not in q.kinds:
                continue
            if r.kind == "road" and (not r.name or r.name in roads):
                continue
            has_name = bool(r.name or r.place)
            if q.named is not None and has_name != q.named:
                continue
            text = f"{r.name} {r.place} {r.type}".casefold()
            if words and not any(w in text for w in words):
                continue
            if r.kind == "road":
                roads.add(r.name)
            keep.append(r)
        limit = max(1, min(q.limit, 60))
        return SpatialQueryResult(
            query_id=q.query_id, kind=q.kind, rows=tuple(keep[:limit]), total=len(keep)
        )

    def _resolve_point(
        self, space: Space, ref: TargetRef | None, what: str, eye: bool = False
    ) -> Point:
        if ref is None:
            raise ValidationFailed("query.missing", param=what)
        if ref.kind == "point" and ref.point is not None:
            return ref.point
        if ref.kind == "entity" and ref.id in space.bodies:
            p = space.bodies[ref.id].pos
            return p.model_copy(update={"z": p.z + EYE_HEIGHT}) if eye else p
        if ref.kind == "feature" and ref.id is not None:
            f = space.map.feature(ref.id)
            if f is not None:
                if f.point is not None:
                    return Point(x=f.point[0], y=f.point[1], z=0)
                ring = f.polygon[0] if f.polygon else f.line
                if ring:
                    xs = [p[0] for p in ring]
                    ys = [p[1] for p in ring]
                    return Point(x=sum(xs) / len(xs), y=sum(ys) / len(ys), z=0)
        raise ValidationFailed("query.bad_target", param=what)

    def _ability_shape(self, space: Space, q: SpatialQuery) -> SweepShape:
        """范围效果的形状取自实体角色卡上那个能力的结构化参数，KP 只给起点（实体位置）和朝向。"""
        if q.entity is None or q.entity not in space.bodies:
            raise ValidationFailed("query.bad_entity")
        origin = space.bodies[q.entity].pos
        toward = self._resolve_point(space, q.toward, "toward")
        shape: Shape | None = None
        if q.ability is not None:
            hit = entry_refs.find(space.full_sheet(q.entity), q.ability)
            shape = self._cfg(hit[1]).shape if hit is not None else None
            if shape is None and q.shape is None:
                raise ValidationFailed("query.ability_without_shape", ability=q.ability)
        # 能力只有文字描述：KP 依据描述给出种类和尺寸，同样记入日志
        shape = shape or q.shape
        if shape is None:
            raise ValidationFailed("query.missing", param="shape")
        return self._sweep_shape(shape, origin, toward)

    @staticmethod
    def _sweep_shape(shape: Shape, origin: Point, toward: Point) -> SweepShape:
        """范围形状落到地图上：从 origin 朝 toward 展开；球、立方体以 toward 为中心。
        立方体是水平的、一面朝着使用者（使用者正上下方时朝北），落到地图上就是一个以 toward 为中心的 box。"""
        if shape.kind == "capsule":
            dx, dy, dz = toward.x - origin.x, toward.y - origin.y, toward.z - origin.z
            n = (dx * dx + dy * dy + dz * dz) ** 0.5
            if n == 0 or shape.length is None:
                raise ValidationFailed("query.bad_shape")
            b = Point(
                x=origin.x + dx / n * shape.length,
                y=origin.y + dy / n * shape.length,
                z=origin.z + dz / n * shape.length,
            )
            radius = shape.radius if shape.radius is not None else (shape.width or 1) / 2
            return SweepShape(kind="capsule", a=origin, b=b, radius=radius)
        if shape.kind == "sphere":
            return SweepShape(kind="sphere", center=toward, radius=shape.radius)
        if shape.kind == "cube":
            if shape.size is None or shape.size <= 0:
                raise ValidationFailed("query.bad_shape")
            dx, dy = toward.x - origin.x, toward.y - origin.y
            n = (dx * dx + dy * dy) ** 0.5
            ux, uy = (dx / n, dy / n) if n > 1e-9 else (0.0, 1.0)
            half = shape.size / 2
            return SweepShape(
                kind="box",
                origin=Point(x=toward.x - ux * half, y=toward.y - uy * half, z=toward.z),
                toward=Point(x=toward.x + ux * half, y=toward.y + uy * half, z=toward.z),
                length=shape.size,
                width=shape.size,
                height=shape.size,
            )
        if shape.kind == "box":
            return SweepShape(
                kind="box",
                origin=origin,
                toward=toward,
                length=shape.length,
                width=shape.width,
                height=shape.height,
            )
        return SweepShape(
            kind="cone", origin=origin, toward=toward, length=shape.length, angle=shape.angle
        )

    def spatial_query(self, game_id: str, query: SpatialQuery) -> SpatialQueryResult:
        """执行 KP 声明的空间查询，写一条 spatial_query 事件（kp_only）。"""
        with self._lock:
            r = self._require(game_id, "roll")
            if query.query_id in self._query_results(game_id, r.no):
                raise ValidationFailed("query.duplicate_id", query=query.query_id)
            space = self._space(game_id)
            bodies = list(space.bodies.values())
            m, ch = space.map, space.changes
            res: SpatialQueryResult
            if query.kind == "within":
                center = self._resolve_point(space, query.center, "center")
                if query.radius is None or query.radius <= 0:
                    raise ValidationFailed("query.missing", param="radius")
                res = SpatialQueryResult(
                    query_id=query.query_id,
                    kind=query.kind,
                    result=self._spatial.within(m, ch, bodies, center, query.radius),
                )
            elif query.kind == "sweep":
                shape = self._ability_shape(space, query)
                hit = self._spatial.sweep(m, ch, bodies, shape)
                # 发动者自己不算命中
                hit = hit.model_copy(
                    update={"entities": tuple(e for e in hit.entities if e != query.entity)}
                )
                res = SpatialQueryResult(
                    query_id=query.query_id, kind=query.kind, shape=shape, result=hit
                )
            elif query.kind == "line_of_sight":
                # 实体按眼睛的高度算（和感知判定一样），地上的点、地物按原样
                a = self._resolve_point(space, query.a, "a", eye=True)
                b = self._resolve_point(space, query.b, "b", eye=True)
                res = SpatialQueryResult(
                    query_id=query.query_id,
                    kind=query.kind,
                    los=self._spatial.line_of_sight(m, ch, a, b),
                )
            elif query.kind == "distance":
                a = self._resolve_point(space, query.a, "a")
                b = self._resolve_point(space, query.b, "b")
                res = SpatialQueryResult(
                    query_id=query.query_id, kind=query.kind, distance=self._spatial.distance(a, b)
                )
            elif query.kind == "map":
                res = self._survey(game_id, space, query)
            else:
                res = SpatialQueryResult(
                    query_id=query.query_id,
                    kind=query.kind,
                    features=tuple(self._spatial.locate(m, query.name, query.point)),
                )
            self._events.append(
                game_id,
                r.no,
                [
                    NewEvent(
                        type="spatial_query",
                        actor=ENGINE,
                        visibility=Visibility.kp_only(),
                        payload={
                            "query": query.model_dump(mode="json"),
                            "result": res.model_dump(mode="json"),
                        },
                    )
                ],
            )
            return res

    # ================= 故事账本与 KP 辅助读取 =================

    def ledger_names(self, game_id: str) -> dict[str, str]:
        """账本和记账员用的名字（KP 视角，真名）：实体 id → 角色卡上的名字，起了名字的地点 id → 地名。"""
        state = self._state(game_id)
        out: dict[str, str] = {}
        for eid, raw in _obj(state.get("entities")).items():
            name = _obj(_obj(raw).get("sheet")).get("name")
            out[eid] = name if isinstance(name, str) and name else eid
        for pid, raw in _obj(state.get("places")).items():
            name = _obj(raw).get("name")
            out[pid] = name if isinstance(name, str) and name else pid
        return out

    def _round_end(self, game_id: str, no: int) -> int:
        r = self._repo.get_round(game_id, no)
        return r.ended_second if r.ended_second is not None else r.started_second

    def ledger(self, game_id: str) -> tuple[JsonDict, list[LedgerEntry]]:
        """故事账本：世界定义和条目，都从事件日志推出来（见 engine/ledger.py）。只给 KP 一侧用。"""
        evs = self._events.view_for(game_id, KP, types=["adjudication", "ledger_recorded"])
        names = self.ledger_names(game_id)
        ends = {no: self._round_end(game_id, no) for no in {e.round_no for e in evs}}
        entries: list[LedgerEntry] = []
        for e in evs:
            if e.type == "adjudication":  # 旧局的记事条目（现在的裁定里没有）
                entries += ledger.legacy_entries([e], ends, names)
            elif e.type == "ledger_recorded":
                raw = e.payload.get("entries")
                entries += [x for x in raw if isinstance(x, dict)] if isinstance(raw, list) else []
        state = self._state(game_id)
        places = set(_obj(state.get("places")))
        known = {i: (n, "place" if i in places else "person") for i, n in names.items()}
        m = self._map(game_id)
        for raw in _obj(state.get("entities")).values():
            inside = _obj(raw).get("inside")
            f = m.feature(inside) if isinstance(inside, str) else None
            if f is not None:
                known.setdefault(f.id, (f.name or f.id, "place"))

        def name_of(i: str) -> tuple[str, str] | None:
            f = m.feature(i)
            return (f.name or f.id, "place") if f is not None else None

        pack = self.rulepack(game_id)
        looks = {
            eid: look.strip()[:200]
            for eid in _obj(state.get("entities"))
            if (look := self._appearance(state, pack, eid)).strip()
        }
        lang = self.game(game_id).settings.kp_language
        setting, aspects = self._setting_world(game_id, pack, state)
        return ledger.world(entries, known, name_of, lang, looks, setting, aspects), entries

    def _setting_world(
        self, game_id: str, pack: RulePack, state: State
    ) -> tuple[JsonDict | None, dict[str, JsonDict]]:
        """规则包的设定图谱（内核的 setting）和各人在设定里是什么、有哪些能力（角色卡和条目上写的设定归属、
        别名；规则书给的固定条目也算）。规则包没有设定图谱就都没有。"""
        g = pack.setting
        if g is None or not g.nodes:
            return None, {}
        setting: JsonDict = {
            "basis": g.basis,
            "nodes": list[JsonValue](g.nodes),
            "links": list[JsonValue](g.links),
        }
        find = ledger.node_finder(g.nodes)
        aspects: dict[str, JsonDict] = {}
        for eid, raw in _obj(state.get("entities")).items():
            ent = _obj(raw)
            sheet = _obj(ent.get("sheet"))
            try:
                full = _obj(
                    self._rules.full_sheet(
                        pack, str(ent.get("template", "")), sheet, peers_of(state, eid)
                    )
                )
            except (ValidationFailed, NotFound):
                full = sheet
            entries = [_obj(x) for group in _obj(full.get("groups")).values() for x in _list(group)]
            got = ledger.setting_aspects(eid, sheet, entries, find)
            if got:
                aspects[eid] = got
        return setting, aspects

    def ledger_records(self, game_id: str) -> list[tuple[int, str, list[LedgerEntry]]]:
        """记账员、后果推演和审查写下的每一份：(回合, 哪一步, 条目)。哪一步是 `read`（记账员读裁定）、`foresee`
        （后果推演）或 `review`（审查了结的后果）。"""
        out: list[tuple[int, str, list[LedgerEntry]]] = []
        for e in self._events.view_for(game_id, KP, types=["ledger_recorded"]):
            raw = e.payload.get("entries")
            entries = [x for x in raw if isinstance(x, dict)] if isinstance(raw, list) else []
            stage = str(e.payload.get("stage") or "read")
            out.append((int(cast(int, e.payload.get("round"))), stage, entries))
        return out

    def ledger_rounds(self, game_id: str, stage: str = "read") -> set[int]:
        """这一步已经做过的回合（默认：记账员记过的）。"""
        return {no for no, st, _ in self.ledger_records(game_id) if st == stage}

    def ledger_call(self, game_id: str, op: str, args: Sequence[JsonValue]) -> JsonValue:
        """问账本（`query.*`），或让叙事内核准备、检查一步模型调用（`read.*`、`foresee.*`）。"""
        return self.ledger_calls(game_id, [(op, args)])[0]

    def ledger_calls(
        self, game_id: str, calls: Sequence[tuple[str, Sequence[JsonValue]]]
    ) -> list[JsonValue]:
        """一次拼好账本，问好几个问题（每次拼账本要读事件日志）。"""
        world, entries = self.ledger(game_id)
        return [self._chronicle.call(op, world, entries, args) for op, args in calls]

    def record_ledger(
        self,
        game_id: str,
        round_no: int,
        entries: Sequence[LedgerEntry],
        stage: str = "read",
    ) -> Event:
        """记账员（`read`）、后果推演（`foresee`）或审查（`review`：提醒满了裁定还是不演的后果，了结）为一回合写下的
        条目（kp_only）。先让内核整本归并一遍，不合格就不写。"""
        if stage not in ("read", "foresee", "review"):
            raise ValidationFailed("ledger.bad_stage", stage=stage)
        world, old = self.ledger(game_id)
        try:
            self._chronicle.call("query.now", world, [*old, *entries], [])
        except ChronicleError as e:
            raise ValidationFailed(
                "ledger.invalid", [Problem(code="ledger.invalid", params={"detail": e.message})]
            ) from e
        ev = NewEvent(
            type="ledger_recorded",
            actor=KP,
            visibility=Visibility.kp_only(),
            payload={"round": round_no, "stage": stage, "entries": list(entries)},
        )
        return self._events.append(game_id, round_no, [ev])[0]

    def record_claim_check(
        self,
        game_id: str,
        player_id: str,
        claim: str,
        verdict: str,
        evidence: Sequence[int],
        note: str = "",
    ) -> Event:
        """一条声明核对的结果（kp_only）。依据事件必须在该玩家的视图内。"""
        with self._lock:
            r = self._require(game_id, "roll")
            if verdict not in ("holds", "fails", "partial"):
                raise ValidationFailed("claim.bad_verdict", verdict=verdict)
            visible = {e.seq for e in self._events.view_for(game_id, player_id)}
            bad = [s for s in evidence if s not in visible]
            if bad:
                raise ValidationFailed("claim.evidence_not_visible", seqs=list(bad))
            ev = NewEvent(
                type="claim_check",
                actor=KP,
                visibility=Visibility.kp_only(),
                payload={
                    "player": player_id,
                    "claim": claim,
                    "verdict": verdict,
                    "evidence": list(evidence),
                    "note": note,
                },
            )
            return self._events.append(game_id, r.no, [ev])[0]

    def nearby_features(
        self, game_id: str, player_id: str, radius: float = 200.0, limit: int = 60
    ) -> list[dict[str, JsonValue]]:
        """玩家各实体附近有名字的地物，供意图解析把地点名对应到地物 id。

        同名同类的地物（一条路的很多段）只留最近的一个；按距离取最近的 limit 个，控制 prompt 长度。
        """
        space = self._space(game_id)
        m = space.map
        best: dict[tuple[str, str], tuple[float, str]] = {}
        for e in space.controls.get(player_id, []):
            b = space.bodies.get(e)
            if b is None:
                continue
            hit = self._spatial.within(m, space.changes, [], b.pos, radius)
            for fid in hit.features:
                f = m.feature(fid)
                if f is None or not f.name:
                    continue
                loc: Location | None = None
                if f.kind != "road":
                    try:
                        loc = self._feature_location(space, fid)
                    except ValidationFailed:  # 整栋被毁了的楼
                        loc = None
                d = self._spatial.distance(b.pos, loc.pos) if loc else radius
                key = (f.name, f.kind)
                if key not in best or d < best[key][0]:
                    best[key] = (d, fid)
        ranked = sorted(best.items(), key=lambda kv: kv[1][0])[:limit]
        return [{"id": fid, "name": name, "kind": kind} for (name, kind), (_d, fid) in ranked]

    def record_summary(self, game_id: str, round_no: int, text: str) -> Event:
        """滚动摘要（kp_only）。只是索引和氛围，不能作为事实依据。"""
        ev = NewEvent(
            type="summary",
            actor=KP,
            visibility=Visibility.kp_only(),
            payload={"text": _text(text), "round": round_no},
        )
        return self._events.append(game_id, round_no, [ev])[0]

    def latest_summary(self, game_id: str) -> str:
        evs = self._events.view_for(game_id, KP, types=["summary"])
        return str(evs[-1].payload.get("text", "")) if evs else ""

    def active_presets_all(self, game_id: str) -> dict[str, JsonValue]:
        """各实体此刻生效的固定条目（仅供 KP）：实体 id -> 分组名 -> 条目。"""
        pack = self.rulepack(game_id)
        out: dict[str, JsonValue] = {}
        state = self._state(game_id)
        for eid, raw in _obj(state.get("entities")).items():
            ent = _obj(raw)
            own = _obj(_obj(ent.get("sheet")).get("groups"))
            full = _obj(
                _obj(
                    self._rules.full_sheet(
                        pack, str(ent.get("template", "")), ent.get("sheet"), peers_of(state, eid)
                    )
                ).get("groups")
            )
            extra: dict[str, JsonValue] = {}
            for g, entries in full.items():
                mine = own.get(g)
                n = (
                    len(entries) - (len(mine) if isinstance(mine, list) else 0)
                    if isinstance(entries, list)
                    else 0
                )
                if n > 0 and isinstance(entries, list):
                    extra[g] = entries[:n]
            if extra:
                out[eid] = extra
        return out

    def derived_all(self, game_id: str) -> dict[str, dict[str, float | str]]:
        """全部实体的推导值（仅供 KP 与控制台）；标签集合类的是文字（“bike, car”）。"""
        pack = self.rulepack(game_id)
        out: dict[str, dict[str, float | str]] = {}
        state = self._state(game_id)
        for eid, raw in _obj(state.get("entities")).items():
            ent = _obj(raw)
            try:
                vals = self._rules.derive(
                    pack, str(ent.get("template", "")), ent.get("sheet"), peers_of(state, eid)
                )
            except (ValidationFailed, NotFound):
                continue
            out[eid] = {d.name: d.text if d.text is not None else round(d.value, 4) for d in vals}
        return out

    def resolve_place(
        self, game_id: str, place: Place, declared: Sequence[PlaceNameIn] = ()
    ) -> Location:
        """把地名或坐标解析成位置。地名先找起过的名字，再找完全同名的地物，再找包含这个名字的；建筑优先。

        declared：还没登记、但这次一起起的名字（例如开场时剧本和 KP 起的名字），也认得。
        """
        return self._resolve_place(game_id, place, self.places_with(game_id, declared))[0]

    def places_with(
        self, game_id: str, declared: Sequence[PlaceNameIn] = ()
    ) -> dict[str, NamedPlace]:
        """起了名字的地点，加上还没登记、这次一起起的名字（有冲突的跳过）。"""
        state = self._state(game_id)
        if declared:
            ops, _problems = self._place_ops(game_id, state, declared, "places")
            if ops:
                state = self._world.apply(state, ops)
        return places.of(state)

    def scenario_places(self, game_id: str) -> tuple[PlaceNameIn, ...]:
        """剧本里开场时就起好名字的地点。"""
        return scenario.kp_meta(self.game(game_id).scenario_kp).places

    def _resolve_place(
        self, game_id: str, place: Place, named: Mapping[str, NamedPlace]
    ) -> tuple[Location, str | None]:
        """位置和它所在的地物（没有是 None）。"""
        if place.pos is not None:
            return Location(pos=place.pos, inside=place.inside), place.inside
        if not place.place:
            raise ValidationFailed("place.empty")
        m = self._map(game_id)
        fid: str | None = None
        pid = places.find(named, place.place)
        if pid is not None:
            np = named[pid]
            if np.feature is None or (place.floor is None and not place.roof):
                return Location(pos=np.pos, inside=np.inside), np.feature
            fid = np.feature  # 起过名字的楼里的某一层、楼顶
        if fid is None:
            ids = (
                [place.place]
                if m.feature(place.place)
                else [x for x in [self._feature_named(m, place.place)] if x]
                or self._spatial.locate(m, name=place.place)
            )
            if not ids:
                raise ValidationFailed("place.not_found", place=place.place)
            ids.sort(key=lambda i: (0 if (f := m.feature(i)) and f.kind == "building" else 1, i))
            fid = ids[0]
        f = m.feature(fid)
        assert f is not None
        z: float | None = None
        roof = place.roof and f.kind == "building"
        if place.floor is not None and not roof:
            z = (place.floor - 1) * 3.0 if place.floor >= 1 else place.floor * 3.0
        return self.feature_location(game_id, fid, z, roof=roof), fid

    @staticmethod
    def _feature_named(m: MapData, name: str) -> str | None:
        """名字完全相同的地物（建筑优先）。"""
        want = places.clean(name).casefold()
        hits = sorted(
            (0 if f.kind == "building" else 1, f.id)
            for f in m.features
            if f.name and places.clean(f.name).casefold() == want
        )
        return hits[0][1] if hits else None

    def places(self, game_id: str) -> dict[str, NamedPlace]:
        """起了名字的地点：id -> 地点。所有玩家看到的都一样。"""
        return places.of(self._state(game_id))

    def known_places(self, game_id: str, player_id: str) -> dict[str, NamedPlace]:
        """这个玩家知道名字的地点：公开的，加上他能看到的事件里链接到的（读到过提到它的消息）。"""
        named = self.places(game_id)
        if all(p.public for p in named.values()):
            return named
        told: set[str] = set()
        for ev in self._events.view_for(game_id, player_id):
            raw = json.dumps(ev.payload, ensure_ascii=False)
            if "](place:" in raw:
                told |= places.linked_ids(raw)
        return {k: v for k, v in named.items() if v.public or k in told}

    def feature_place_names(self, game_id: str, player_id: str) -> dict[str, str]:
        """地物 id -> 这个玩家对它的叫法（他知道的起了名字的地点）。一栋楼有几个名字时
        （例如“教会”和一片范围“教会中立区”）用不带范围的、最短的那个。"""
        out: dict[str, str] = {}
        for p in sorted(
            self.known_places(game_id, player_id).values(),
            key=lambda x: (x.radius is not None, len(x.name), x.name),
        ):
            if p.feature:
                out.setdefault(p.feature, p.name)
        return out

    def _place_ops(
        self, game_id: str, state: State, decls: Sequence[PlaceNameIn], path: str
    ) -> tuple[list[PatchOp], list[Problem]]:
        """给地点起名字：登记新的名字；同名同地的跳过；同名不同地、和地图上别的地物重名的报错。"""
        m = self._map(game_id)
        have = places.of(state)
        ops: list[PatchOp] = []
        problems: list[Problem] = []
        for i, d in enumerate(decls):
            at = f"{path}[{i}]"
            name = places.clean(d.name)
            if not name:
                problems.append(Problem(code="place.empty_name", path=at))
                continue
            try:
                loc, fid = self._resolve_place(game_id, d.at, have)
            except (ValidationFailed, NotFound) as e:
                problems.append(Problem(code=e.code, path=f"{at}.at", params=dict(e.params)))
                continue
            loc_problems = self._check_location(m, name, loc, f"{at}.at")
            if loc_problems:
                problems += loc_problems
                continue
            new = NamedPlace(
                name=name,
                pos=loc.pos,
                inside=loc.inside,
                feature=fid,
                public=d.public,
                radius=d.radius,
            )
            pid = places.find(have, name)
            if pid is not None:
                if places.same_spot(have[pid], new) and new.public and not have[pid].public:
                    # 原来只有一部分人知道的名字，现在公开了
                    have[pid] = have[pid].model_copy(update={"public": True})
                    ops.append(PatchOp(op="add", path=f"/places/{pid}/public", value=True))
                elif not places.same_spot(have[pid], new):
                    old = have[pid]
                    f = m.feature(old.feature) if old.feature else None
                    where = (f.name or f.id) if f else f"{old.pos.x:.0f},{old.pos.y:.0f}"
                    problems.append(
                        Problem(
                            code="place.name_taken", path=at, params={"name": name, "where": where}
                        )
                    )
                continue
            same = self._feature_named(m, name)
            if same is not None and same != fid:
                problems.append(
                    Problem(code="place.name_is_other_feature", path=at, params={"name": name})
                )
                continue
            pid = places.new_id(have)
            have[pid] = new
            ops.append(PatchOp(op="add", path=f"/places/{pid}", value=new.model_dump(mode="json")))
        return ops, problems

    def _link_people(self, game_id: str, player_id: str, text: str) -> str:
        """给这个玩家的 KP 文字里写的 @代号 换成可以点的链接（指向他的代号，改名后跟着变）。"""
        book = self.names(game_id, player_id)
        return link_labels(text, {p.label: p.ref for p in book.of_kind("own", "seen")})

    def _link_places(self, game_id: str, text: str, state: State | None = None) -> str:
        """KP 文字里的 {{place:名字}} 换成可以点的链接。"""
        if "{{place:" not in text:
            return text
        m = self._map(game_id)
        named = places.of(state if state is not None else self._state(game_id))
        return places.link(text, named, lambda n: self._feature_named(m, n))

    def feature_location(
        self, game_id: str, feature_id: str, z: float | None = None, roof: bool = False
    ) -> Location:
        """地物里的一个代表点，z 默认地面。建筑：楼里高度 z 的一点（z 正好是某块楼顶的高度时站在那块楼顶上），
        roof 是最高那块楼顶上的一点（被毁的按剩下的高度）。"""
        return self._feature_location(self._space(game_id), feature_id, z, roof)

    def _feature_location(
        self, space: Space, feature_id: str, z: float | None = None, roof: bool = False
    ) -> Location:
        m = space.map
        f = m.feature(feature_id)
        if f is None:
            raise NotFound("map.unknown_feature", id=feature_id)
        if f.point is not None:
            return Location(pos=Point(x=f.point[0], y=f.point[1], z=z or 0.0))
        if f.kind == "building":
            pt = self._spatial.building_spot(m, space.changes, feature_id, z, roof)
            return Location(pos=pt, inside=feature_id)
        ring = f.polygon[0] if f.polygon else f.line
        assert ring
        x, y = sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring)
        return Location(pos=Point(x=x, y=y, z=z or 0.0))

    # ================= 内部 =================

    @staticmethod
    def _ops(e: Event) -> list[PatchOp]:
        raw = e.payload.get("ops")
        assert isinstance(raw, list)
        return [PatchOp.model_validate(x) for x in raw]

    def _patch_event(self, ops: Sequence[PatchOp], *, cause: str, actor: str) -> NewEvent:
        return NewEvent(
            type="state_patch",
            actor=actor,
            visibility=Visibility.kp_only(),
            payload={
                "cause": cause,
                "ops": [o.model_dump(mode="json", by_alias=True, exclude_none=False) for o in ops],
            },
        )

    def _validated(self, game_id: str, state: State, ops: Sequence[PatchOp]) -> State:
        new = self._world.apply(state, ops)
        problems = self._world.validate(new, self.rulepack(game_id))
        if problems:
            raise ValidationFailed("state.invalid", problems)
        return new

    def _state(self, game_id: str) -> State:
        """当前世界状态：缓存加上缓存之后的 state_patch 事件。"""
        with self._lock:
            cached = self._state_cache.get(game_id)
            if cached is None:
                g = self.game(game_id)
                seq, state = 0, self._world.initial_state(g.map_id)
            else:
                seq, state = cached
            new = self._events.view_for(game_id, KP, since_seq=seq, types=["state_patch"])
            for e in new:
                state = self._world.apply(state, self._ops(e))
                seq = e.seq
            self._state_cache[game_id] = (seq, state)
            return state


def clock_text(state: State, seconds: int) -> str:
    """游戏内第 seconds 秒是第几天几点（按开场定下的钟点）。"""
    start = state.get("clock")
    day, rest = divmod((start if isinstance(start, int) else 0) + seconds, 86400)
    return f"第 {day + 1} 天 {rest // 3600:02d}:{rest % 3600 // 60:02d}"


# 写反馈的景物素材：路线两侧多少米内有名字的地物、每个角色最多列几个
SCENERY_RADIUS = 40.0
SCENERY_NAMES = 8
SCENERY_BUILDINGS = 3

# 途中新察觉到某人：这一方最近这么多秒里已经掌握过对方位置的，不切开回合、不算新碰面
CONTACT_COOLDOWN = 300
# 途中补掷侦查的掷骰记录（dice_roll 的 reason）
ROUTE_SEARCH = "route_search"

# 当场出结果的行动最多这么多秒（“几秒以内的小事”）
INSTANT_SECONDS = 5

# 别人看不清样子时给 KP 的外观描述（起外号、写反馈时用；只察觉得到有人在）
# 只感到气息、没看见的人：不给外观
PRESENCE_ONLY = "（只感到气息，看不到样子）"
# 只感到气息的人的匿名编号：开头的记号、编码用的字符（去掉容易看错的 I O 0 1）
ANON_PREFIX = "~"
ANON_CODE = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _affects(affects: str, source: str, other: str, ally: bool) -> bool:
    """技能设置的 affects：all 所有人；allies 友军（包括自己）；other_allies 除了自己的友军；enemies 不是友军的。"""
    if affects == "all":
        return True
    if affects == "enemies":
        return not ally
    if affects == "other_allies":
        return ally and other != source
    return ally


def _list(v: JsonValue | None) -> list[JsonValue]:
    return cast(list[JsonValue], v) if isinstance(v, list) else []


def _annotated(sheet: dict[str, JsonValue], note: SheetNote) -> dict[str, JsonValue]:
    """卡（dict）补上标注：只填空着的栏。"""
    out = dict(sheet)
    if note.setting and not _list(out.get("setting")):
        out["setting"] = list[JsonValue](note.setting)
    groups = {k: [dict(_obj(x)) for x in _list(v)] for k, v in _obj(out.get("groups")).items()}
    for n in note.entries:
        for e in groups.get(n.group, []):
            if e.get("name") != n.entry:
                continue
            if n.kp_part.strip() and not str(e.get("kp_part") or "").strip():
                e["kp_part"] = n.kp_part.strip()
            if n.aliases and not _list(e.get("aliases")):
                e["aliases"] = list[JsonValue](n.aliases)
            if n.setting and not _list(e.get("setting")):
                e["setting"] = list[JsonValue](n.setting)
    if groups:
        out["groups"] = {k: list[JsonValue](v) for k, v in groups.items()}
    return out
