"""管理控制台接口。只接受管理控制台的会话，玩家 token 一律 403。"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, JsonValue

from smartkeeper.contracts import (
    KP,
    DerivedValue,
    Event,
    FormulaScope,
    Game,
    GameConfig,
    GameSettings,
    IllegalState,
    LLMCallRecord,
    LLMProfile,
    LoreEntry,
    MapJob,
    MapPlan,
    NotFound,
    PatchOp,
    PlaceCandidate,
    Problem,
    RegionPiece,
    Round,
    RulePack,
    RulePackDraft,
    RulePackInfo,
    RulePackVersion,
    SaveInfo,
    ScriptStep,
    ValidationFailed,
)
from smartkeeper.engine import kp_meta, public_meta, split_front_matter
from smartkeeper.mapdata import display_geojson
from smartkeeper.rules import export_pack, from_world_info, parse_import
from smartkeeper.web import storypdf
from smartkeeper.web.auth import ADMIN_COOKIE, ADMIN_COOKIE_PATH, ADMIN_SESSION_SECONDS, Auth
from smartkeeper.web.services import Services

log = logging.getLogger("smartkeeper.web")
_NAME = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")


class LoginIn(BaseModel):
    password: str


class OkOut(BaseModel):
    ok: bool = True


class AdminMe(BaseModel):
    enabled: bool


class MaterialsOut(BaseModel):
    maps: list[str]
    scenarios: list[str]
    # 剧本属于哪套规则书（规则包的世界名）；空着是哪套都能用
    scenario_rulebooks: dict[str, str] = {}


class TextBody(BaseModel):
    text: str


class RegionIn(BaseModel):
    pieces: list[RegionPiece]


class MapGenIn(BaseModel):
    map_id: str
    name: str = ""
    pieces: list[RegionPiece]
    refresh: bool = False  # 不用缓存，全部重新下载


class ScenarioOut(BaseModel):
    name: str
    public: str
    kp: str


class NewPackIn(BaseModel):
    name: str


class PackIn(BaseModel):
    pack: RulePack


class ValidateOut(BaseModel):
    problems: list[Problem]


class TryIn(BaseModel):
    pack: RulePack
    template: str
    sheet: dict[str, JsonValue]


class TryOut(BaseModel):
    derived: list[DerivedValue]
    problems: list[Problem]
    sheet: JsonValue = None


class ScriptTryIn(BaseModel):
    """技能脚本试运行：使用者一张卡、对象一张卡（可以没有），条目这一行的列和使用时填写的数。"""

    pack: RulePack
    script: str
    config: str = ""
    template: str
    sheet: dict[str, JsonValue]
    entry: dict[str, JsonValue] = {}
    target_template: str | None = None
    target_sheet: dict[str, JsonValue] | None = None


class ScriptTryOut(BaseModel):
    steps: list[ScriptStep]
    problems: list[Problem]
    # 双方此刻的值（字段和推导值），给界面算“从多少变成多少”
    values: dict[str, dict[str, JsonValue]] = {}


class FormulaIn(BaseModel):
    pack: RulePack
    formula: str
    template: str | None = None
    in_entry: str | None = None
    scope: FormulaScope | None = None
    other: str = ""  # 条目的另一半（技能设置 / 技能脚本），两边可以互相引用名字
    names: list[str] = []  # 条目、用途自己加的参数名（公式里 this.<名字>）


class FormulaOut(BaseModel):
    problems: list[Problem]
    names: list[str]


class NewGameIn(BaseModel):
    name: str
    rulepack_id: str
    rulepack_version: int
    map_id: str | None = None
    scenario: str
    settings: GameSettings = GameSettings()


class SaveIn(BaseModel):
    name: str


class LoadIn(BaseModel):
    save_id: str
    # 存档里的玩家 id -> 目标局里接手他的玩家 id；没写或写 null 的新建座位
    seats: dict[str, str | None] = {}


class SeatLink(BaseModel):
    player_id: str
    display_name: str
    url: str


class LoadOut(BaseModel):
    game: Game
    seats: list[SeatLink]


def _title(scenario_public: str) -> str:
    """剧本公开部分的标题（正文第一个一级标题）；认很早建的局用的是哪个剧本。"""
    for line in split_front_matter(scenario_public)[1].splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return ""


class PlayerRow(BaseModel):
    id: str
    display_name: str
    active: bool
    character_status: str
    submitted: bool


class OpeningState(BaseModel):
    """点了“开始这一局”以后：KP 正在写开场（running），或者写失败了（failed，带原因，可以再点一次）。"""

    state: Literal["running", "failed"]
    error: str = ""


class GameDetail(BaseModel):
    game: Game
    players: list[PlayerRow]
    round: Round | None
    searchable: bool
    opening: OpeningState | None = None


class LLMProfilesOut(BaseModel):
    default: LLMProfile  # 服务器配置的那套（id 为空），不能在这里改
    profiles: list[LLMProfile]
    providers: list[str]  # 服务器上配好了密钥、可以选的实现


class ModelPrice(BaseModel):
    input: float
    cached: float
    output: float


class PatchGameIn(BaseModel):
    settings: GameSettings | None = None
    action: Literal["start", "end"] | None = None
    # 改用同一套规则书的另一个版本（角色卡按新版整理）
    rulepack_version: int | None = None


class InviteIn(BaseModel):
    display_name: str


class InviteOut(BaseModel):
    player_id: str
    url: str


class AdminEvent(BaseModel):
    seq: int
    round_no: int
    type: str
    actor: str | None
    visibility: dict[str, JsonValue]
    payload: dict[str, JsonValue]
    created_at: str


class StatePatchIn(BaseModel):
    ops: list[PatchOp]
    note: str = ""


def _describe(err: Exception) -> str:
    """开场失败的原因，给管理员看：校验不过的列出前几个问题。"""
    if isinstance(err, ValidationFailed) and err.problems:
        shown = "; ".join(f"{p.code} {p.path} {p.params}".strip() for p in err.problems[:5])
        return f"{err.code}: {shown}"[:1500]
    return f"{type(err).__name__}: {err}"[:1500]


def _admin_event(e: Event) -> AdminEvent:
    return AdminEvent(
        seq=e.seq,
        round_no=e.round_no,
        type=e.type,
        actor=e.actor,
        visibility=e.visibility.model_dump(mode="json"),
        payload=e.payload,
        created_at=e.created_at.isoformat(),
    )


def build_admin_router(s: Services, auth: Auth) -> APIRouter:
    r = APIRouter(prefix="/api/admin", tags=["admin"])
    guarded = APIRouter(dependencies=[Depends(auth.require_admin)])
    e, kp = s.engine, s.kp
    scen_dir = Path(s.scenarios_dir)

    # 开场在后台跑（要调模型，几十秒）：记着进行到哪、失败的原因，管理台上显示（只在内存里，重启就清空）
    openings: dict[str, OpeningState] = {}

    def open_game(game_id: str) -> None:
        try:
            kp.open_game(game_id)
        except Exception as err:
            log.exception("opening failed for %s", game_id)
            openings[game_id] = OpeningState(state="failed", error=_describe(err))
        else:
            openings.pop(game_id, None)

    def backfill_scenario_names() -> None:
        """很早建的局没记剧本的名字：按剧本标题在资料里认，认得出唯一一个就补上（存档按名字认同一个剧本）。"""
        if not scen_dir.is_dir():
            return
        titles: dict[str, list[str]] = {}
        for d in scen_dir.iterdir():
            f = d / "scenario_public.md"
            if f.is_file():
                titles.setdefault(_title(f.read_text(encoding="utf-8")), []).append(d.name)
        for g in e.list_games():
            hit = titles.get(_title(g.scenario_public), []) if g.scenario is None else []
            if len(hit) == 1 and _title(g.scenario_public):
                e.set_scenario_name(g.id, hit[0])

    backfill_scenario_names()

    def background(fn: Callable[..., Any], *args: Any) -> Callable[[], None]:
        def run() -> None:
            try:
                fn(*args)
            except Exception:
                log.exception("background task %s failed", getattr(fn, "__name__", fn))

        return run

    # ---------------- 登录 ----------------

    @r.post("/login")
    def login(body: LoginIn, request: Request, response: Response) -> OkOut:
        ip = request.client.host if request.client else "?"
        if not auth.login_limiter.hit(ip):
            raise HTTPException(status_code=429, detail={"code": "rate.login"})
        if not auth.check_password(body.password):
            raise HTTPException(status_code=403, detail={"code": "auth.bad_password"})
        response.set_cookie(
            ADMIN_COOKIE,
            auth.new_session(),
            max_age=ADMIN_SESSION_SECONDS,
            path=ADMIN_COOKIE_PATH,
            httponly=True,
            samesite="strict",
        )
        return OkOut()

    @r.post("/logout")
    def logout(response: Response) -> OkOut:
        response.delete_cookie(ADMIN_COOKIE, path=ADMIN_COOKIE_PATH)
        return OkOut()

    @r.get("/enabled")
    def enabled() -> AdminMe:
        return AdminMe(enabled=auth.admin_enabled)

    @guarded.get("/session")
    def session() -> OkOut:
        return OkOut()

    # ---------------- 资料 ----------------

    @guarded.get("/materials")
    def materials() -> MaterialsOut:
        scen = (
            sorted(p.name for p in scen_dir.iterdir() if (p / "scenario_public.md").is_file())
            if scen_dir.is_dir()
            else []
        )
        books: dict[str, str] = {}
        for name in scen:
            try:
                text = (scen_dir / name / "scenario_public.md").read_text(encoding="utf-8")
                books[name] = str(split_front_matter(text)[0].get("rulebook") or "")
            except (OSError, ValueError):
                books[name] = ""
        return MaterialsOut(maps=s.maps.list_ids(), scenarios=scen, scenario_rulebooks=books)

    @guarded.get("/materials/scenarios/{name}")
    def get_scenario(name: str) -> ScenarioOut:
        d = _scenario_dir(name)
        if not (d / "scenario_public.md").is_file():
            raise NotFound("scenario.not_found", name=name)
        kp_file = d / "scenario_kp.md"
        return ScenarioOut(
            name=name,
            public=(d / "scenario_public.md").read_text(encoding="utf-8"),
            kp=kp_file.read_text(encoding="utf-8") if kp_file.is_file() else "",
        )

    def _scenario_dir(name: str) -> Path:
        if not _NAME.match(name):
            raise ValidationFailed("scenario.bad_name", name=name)
        return scen_dir / name

    @guarded.put("/materials/scenarios/{name}/{part}")
    def put_scenario(name: str, part: Literal["public", "kp"], body: TextBody) -> OkOut:
        (public_meta if part == "public" else kp_meta)(body.text)  # 先校验 front matter
        d = _scenario_dir(name)
        d.mkdir(parents=True, exist_ok=True)
        (d / f"scenario_{part}.md").write_text(body.text, encoding="utf-8")
        return OkOut()

    @guarded.get("/materials/maps/{map_id}")
    def get_map(map_id: str) -> dict[str, Any]:
        return display_geojson(s.maps.load(map_id))

    @guarded.put("/materials/maps/{map_id}")
    def put_map(map_id: str, body: TextBody) -> OkOut:
        s.maps.save(map_id, body.text)
        return OkOut()

    # 输入地名生成地图（联网）：查地名 → 估算 → 后台生成，管理台轮询进度
    @guarded.get("/mapgen/places")
    def mapgen_places(q: str, lang: str = "zh") -> list[PlaceCandidate]:
        return s.mapmaker.search(q, lang)

    @guarded.post("/mapgen/plan")
    def mapgen_plan(body: RegionIn) -> MapPlan:
        return s.mapmaker.plan(body.pieces)

    @guarded.post("/mapgen/jobs")
    def mapgen_start(body: MapGenIn) -> MapJob:
        return s.mapmaker.start(body.map_id, body.name, body.pieces, body.refresh)

    @guarded.get("/mapgen/job")
    def mapgen_job() -> MapJob | None:
        return s.mapmaker.job()

    # ---------------- 规则包 ----------------

    @guarded.get("/rulepacks")
    def packs() -> list[RulePackInfo]:
        return s.packs.list_packs()

    @guarded.post("/rulepacks")
    def new_pack(body: NewPackIn) -> RulePackInfo:
        pid = s.packs.create_pack(body.name)
        return RulePackInfo(pack_id=pid, name=body.name, versions=())

    @guarded.get("/rulepacks/{pack_id}/versions/{version}")
    def get_version(pack_id: str, version: int) -> RulePackVersion:
        return s.packs.get_version(pack_id, version)

    @guarded.post("/rulepacks/{pack_id}/versions")
    def save_version(pack_id: str, body: PackIn) -> RulePackVersion:
        return s.packs.save_version(pack_id, body.pack)

    @guarded.get("/rulepacks/{pack_id}/draft")
    def get_draft(pack_id: str) -> RulePackDraft:
        return s.packs.get_draft(pack_id)

    @guarded.put("/rulepacks/{pack_id}/draft")
    def save_draft(pack_id: str, body: PackIn) -> RulePackDraft:
        return s.packs.save_draft(pack_id, body.pack)

    @guarded.delete("/rulepacks/{pack_id}/draft")
    def delete_draft(pack_id: str) -> OkOut:
        s.packs.delete_draft(pack_id)
        return OkOut()

    @guarded.delete("/rulepacks/{pack_id}/versions/{version}")
    def delete_version(pack_id: str, version: int) -> OkOut:
        e.delete_rulepack_version(pack_id, version)
        return OkOut()

    @guarded.post("/rulepacks/validate")
    def validate_pack(body: PackIn) -> ValidateOut:
        return ValidateOut(problems=s.rules.validate_pack(body.pack))

    @guarded.post("/rulepacks/try")
    def try_pack(body: TryIn) -> TryOut:
        try:
            sheet = s.rules.init_sheet(body.pack, body.template, body.sheet)
        except ValidationFailed as err:
            return TryOut(derived=[], problems=[Problem(code=err.code, params=err.params)])
        problems = s.rules.validate_sheet(body.pack, body.template, sheet, creation=True)
        derived = [] if problems else s.rules.derive(body.pack, body.template, sheet)
        return TryOut(derived=derived, problems=problems, sheet=sheet)

    @guarded.post("/rulepacks/script/try")
    def try_script(body: ScriptTryIn) -> ScriptTryOut:
        """不进对局、不写日志：用例题卡把脚本规划一遍，看会执行哪些动作、掷出什么。"""
        values: dict[str, dict[str, JsonValue]] = {}
        try:
            sheet = s.rules.init_sheet(body.pack, body.template, body.sheet)
            values["self"] = _values(s, body.pack, body.template, sheet)
            target = None
            if body.target_template is not None and body.target_sheet is not None:
                tsheet = s.rules.init_sheet(body.pack, body.target_template, body.target_sheet)
                values["target"] = _values(s, body.pack, body.target_template, tsheet)
                target = (body.target_template, tsheet, None)
            steps = s.rules.plan_script(
                body.pack,
                body.script,
                s.dice.faces,
                body.template,
                sheet,
                body.entry,
                None,
                target,
                body.config,
            )
        except ValidationFailed as err:
            found = err.problems or [Problem(code=err.code, params=err.params)]
            return ScriptTryOut(steps=[], problems=list(found), values=values)
        return ScriptTryOut(steps=list(steps), problems=[], values=values)

    @guarded.post("/rulepacks/formula")
    def formula(body: FormulaIn) -> FormulaOut:
        return FormulaOut(
            problems=s.rules.validate_formula(
                body.pack,
                body.template,
                body.formula,
                body.in_entry,
                body.scope,
                body.other,
                body.names,
            ),
            names=s.rules.complete_names(body.pack, body.template, body.scope),
        )

    @guarded.post("/lore/from-world-info")
    def lore_from_world_info(body: TextBody) -> list[LoreEntry]:
        """世界书（SillyTavern World Info 的 JSON）转成资料库条目，给规则编辑器用（不存，编辑器里保存规则包才算）。"""
        try:
            data = json.loads(body.text)
        except ValueError as e:
            raise ValidationFailed("lore.bad_json") from e
        return from_world_info(data)

    @guarded.post("/rulepacks/import")
    def import_pack(body: TextBody) -> RulePackVersion:
        pack = parse_import(body.text)
        problems = s.rules.validate_pack(pack)
        if problems:
            raise ValidationFailed("rulepack.invalid", problems)
        pid = s.packs.create_pack(pack.world.name)
        return s.packs.save_version(pid, pack)

    @guarded.get("/rulepacks/{pack_id}/versions/{version}/export")
    def export(pack_id: str, version: int) -> Response:
        text = export_pack(s.packs.get_version(pack_id, version).pack)
        return Response(
            content=text,
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="{pack_id}-v{version}.json"'},
        )

    # ---------------- 局 ----------------

    @guarded.get("/games")
    def games() -> list[Game]:
        return e.list_games()

    # ---------------- 模型配置（每局选一套） ----------------

    @guarded.get("/llm-profiles")
    def llm_profiles() -> LLMProfilesOut:
        return LLMProfilesOut(
            default=s.llm.default, profiles=s.llm.profiles.list(), providers=s.llm.providers
        )

    @guarded.post("/llm-profiles")
    def save_llm_profile(body: LLMProfile) -> LLMProfile:
        """id 为空是新建，否则改那一套（用它的局下一次调用就换过去）。"""
        s.llm.check(body)
        return s.llm.profiles.save(body)

    @guarded.delete("/llm-profiles/{profile_id}")
    def delete_llm_profile(profile_id: str) -> OkOut:
        """还有没结束的局在用就不能删。"""
        using = [
            g.name
            for g in e.list_games()
            if g.status != "ended" and g.settings.llm_profile == profile_id
        ]
        if using:
            raise IllegalState("llm_profile.in_use", games=list[JsonValue](using))
        s.llm.profiles.delete(profile_id)
        return OkOut()

    @guarded.post("/games")
    def new_game(body: NewGameIn) -> Game:
        s.llm.check_choice(body.settings.llm_profile)
        sc = get_scenario(body.scenario)
        return e.create_game(
            GameConfig(
                name=body.name,
                rulepack_id=body.rulepack_id,
                rulepack_version=body.rulepack_version,
                map_id=body.map_id,
                scenario_public=sc.public,
                scenario_kp=sc.kp,
                scenario=body.scenario,
                settings=body.settings,
            )
        )

    @guarded.get("/games/{game_id}")
    def game(game_id: str) -> GameDetail:
        g = e.game(game_id)
        decl = e.declarations(game_id) if g.current_round else {}
        rows = [
            PlayerRow(
                id=p.id,
                display_name=p.display_name,
                active=p.active,
                character_status=e.character_status(p.id),
                submitted=p.id in decl,
            )
            for p in e.players(game_id)
        ]
        rnd = e.round(game_id) if g.current_round else None
        return GameDetail(
            game=g,
            players=rows,
            round=rnd,
            searchable=s.llm(game_id, True)[0].supports_search,
            opening=openings.get(game_id) if g.status == "characters" else None,
        )

    @guarded.patch("/games/{game_id}")
    def patch_game(game_id: str, body: PatchGameIn, bg: BackgroundTasks) -> Game:
        if body.settings is not None:
            s.llm.check_choice(body.settings.llm_profile)
            e.update_settings(game_id, body.settings)
        if body.rulepack_version is not None:
            e.change_rulepack_version(game_id, body.rulepack_version)
        if body.action == "start":
            g = e.game(game_id)
            if g.status != "characters":
                raise IllegalState("game.not_in_character_phase")
            pending = [
                p.id
                for p in e.players(game_id)
                if p.active and e.character_status(p.id) != "approved"
            ]
            if pending or not any(p.active for p in e.players(game_id)):
                raise IllegalState("game.characters_pending", players=list[JsonValue](pending))
            current = openings.get(game_id)
            if current is not None and current.state == "running":
                raise IllegalState("game.opening_running")
            openings[game_id] = OpeningState(state="running")
            bg.add_task(open_game, game_id)
        elif body.action == "end":
            e.end_game(game_id)
        return e.game(game_id)

    @guarded.post("/games/{game_id}/invites")
    def invite(game_id: str, body: InviteIn, request: Request) -> InviteOut:
        p, token = e.add_player(game_id, body.display_name)
        base = s.base_url or str(request.base_url)
        return InviteOut(player_id=p.id, url=f"{base.rstrip('/')}/join/{token}")

    @guarded.delete("/games/{game_id}/invites/{player_id}")
    def revoke(game_id: str, player_id: str) -> OkOut:
        if e.player(player_id).game_id != game_id:
            raise NotFound("player.not_found")
        e.revoke_player(player_id)
        return OkOut()

    @guarded.post("/games/{game_id}/characters/{player_id}/review")
    def rereview(game_id: str, player_id: str, bg: BackgroundTasks) -> OkOut:
        bg.add_task(background(kp.review_character, player_id))
        return OkOut()

    # ---------------- 维护：强制结算、出错停下的一轮接着跑 ----------------

    @guarded.post("/games/{game_id}/restart")
    def restart_game(game_id: str) -> Game:
        """重新开始整局（测试用）：开场以后的一切都删掉，回到建角阶段末尾；玩家和通过的角色卡保留。"""
        opened = e.opening_event(game_id)
        g = e.restart_game(game_id)
        if opened is not None:
            s.chat.delete(game_id, since=opened.created_at.isoformat())
        openings.pop(game_id, None)
        return g

    # ---------------- 存档（像虚拟机的快照） ----------------

    def opening_running(game_id: str) -> None:
        current = openings.get(game_id)
        if current is not None and current.state == "running":
            raise IllegalState("game.opening_running")

    @guarded.get("/saves")
    def saves() -> list[SaveInfo]:
        """全部存档（新的在前）。管理台按规则书和剧本筛出能加载到某一局的。"""
        return e.saves()

    @guarded.post("/games/{game_id}/saves")
    def save_game(game_id: str, body: SaveIn) -> SaveInfo:
        """把这一局此刻存一份。KP 正在裁定、正在生成开场时不行。"""
        opening_running(game_id)
        return e.save_game(game_id, body.name, s.chat.all(game_id))

    @guarded.delete("/saves/{save_id}")
    def delete_save(save_id: str) -> OkOut:
        e.delete_save(save_id)
        return OkOut()

    @guarded.post("/games/{game_id}/load")
    def load_save(game_id: str, body: LoadIn, request: Request) -> LoadOut:
        """把存档加载到这一局（同规则、同剧本）。这一局原来的进度先自动存一份再覆盖；
        新建的座位给一次性的加入链接。"""
        opening_running(game_id)
        out = e.load_save(game_id, body.save_id, body.seats, backup_chat=s.chat.all(game_id))
        s.chat.restore(game_id, out.chat)
        openings.pop(game_id, None)
        base = (s.base_url or str(request.base_url)).rstrip("/")
        return LoadOut(
            game=out.game,
            seats=[
                SeatLink(
                    player_id=x.player_id, display_name=x.display_name, url=f"{base}/join/{x.token}"
                )
                for x in out.seats
            ],
        )

    @guarded.delete("/games/{game_id}")
    def delete_game(game_id: str) -> OkOut:
        """删除一局（只能删结束了的）。"""
        e.delete_game(game_id)
        s.chat.delete(game_id)
        openings.pop(game_id, None)
        return OkOut()

    @guarded.post("/games/{game_id}/round/close")
    def force_close(game_id: str, bg: BackgroundTasks) -> OkOut:
        """强制结算这一轮：没交行动的玩家本轮视为没有行动（管理员的维护操作，引擎不会自己这么做）。"""
        if e.round(game_id).status != "collecting":
            raise IllegalState("round.not_collecting")
        bg.add_task(background(kp.force_close, game_id))
        return OkOut()

    @guarded.post("/games/{game_id}/round/rerun")
    def rerun(game_id: str, bg: BackgroundTasks) -> OkOut:
        """KP 出错、自动重试用尽停下的一轮：管理员看了日志、修好代码后让它重跑（维护，不是替 KP 做事）。"""
        if e.round(game_id).status != "review":
            raise IllegalState("round.not_stopped")
        bg.add_task(background(kp.resume, game_id))
        return OkOut()

    # ---------------- 日志、状态、LLM 调用 ----------------

    @guarded.get("/games/{game_id}/events")
    def events(
        game_id: str, as_: Annotated[str | None, Query(alias="as")] = None, since: int = 0
    ) -> list[AdminEvent]:
        audience = as_ or KP
        return [_admin_event(x) for x in e.view_for(game_id, audience, since)]

    @guarded.get("/games/{game_id}/state")
    def state(game_id: str, round: int | None = None) -> dict[str, JsonValue]:
        return e.world_state(game_id, round)

    @guarded.patch("/games/{game_id}/state")
    def patch_state(game_id: str, body: StatePatchIn) -> dict[str, JsonValue]:
        return e.admin_patch(game_id, body.ops, body.note)

    @guarded.get(
        "/games/{game_id}/story",
        response_class=Response,
        responses={200: {"content": {"application/pdf": {}}}},
    )
    def story_pdf(game_id: str, lang: Literal["zh", "en"] = "zh") -> Response:
        """这一局的经过导出成 PDF：全部玩家每一轮的行动和 KP 的结果，附一张简略地图。"""
        data = storypdf.export(e, s.rules, game_id, s.messages, lang)
        return Response(
            content=data,
            media_type="application/pdf",
            headers={"Content-Disposition": "attachment; filename=story.pdf"},
        )

    @guarded.get("/games/{game_id}/llm-calls")
    def llm_calls(game_id: str, limit: int = 200) -> list[LLMCallRecord]:
        return s.llm_log.list(game_id, limit)

    @guarded.get("/model-prices")
    def model_prices() -> dict[str, ModelPrice]:
        """服务器配置的模型价格（美元 / 百万 token），管理台按它算每次调用的花费。模型名按前缀匹配。"""
        return {
            k: ModelPrice(input=a, cached=b, output=c) for k, (a, b, c) in s.model_prices.items()
        }

    r.include_router(guarded)
    return r


def _values(s: Services, pack: RulePack, template: str, sheet: JsonValue) -> dict[str, JsonValue]:
    """一张卡此刻的字段和推导值。"""
    out: dict[str, JsonValue] = {}
    if isinstance(sheet, dict):
        fields = sheet.get("fields")
        if isinstance(fields, dict):
            out.update(fields)
    if not s.rules.validate_sheet(pack, template, sheet):
        out.update({d.name: d.value for d in s.rules.derive(pack, template, sheet)})
    return out
