"""各模块的接口定义。实现只在 web/app.py 装配，经构造函数注入。"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Literal, Protocol

from pydantic import JsonValue

from smartkeeper.contracts.adjudication import AdHocCheck, CheckResult, DiceResult, PatchOp
from smartkeeper.contracts.errors import Problem
from smartkeeper.contracts.events import Audience, Event, EventType, NewEvent
from smartkeeper.contracts.game import RoundStatus
from smartkeeper.contracts.geometry import Point
from smartkeeper.contracts.mapgen import MapJob, MapPlan, PlaceCandidate, RegionPiece
from smartkeeper.contracts.rulepack import (
    CheckSpec,
    RulePack,
    RulePackDraft,
    RulePackInfo,
    RulePackVersion,
)
from smartkeeper.contracts.sheet import (
    BudgetUse,
    DerivedValue,
    Effect,
    ExplainLine,
    ScriptStep,
    SkillConfig,
)
from smartkeeper.contracts.spatial import (
    Body,
    BuildingDamage,
    DocEntry,
    Handle,
    IntelValue,
    LosResult,
    MapChange,
    MapData,
    MapRow,
    QueryResult,
    SweepShape,
    Track,
    ViewSlab,
)

type State = dict[str, JsonValue]


class EventLog(Protocol):
    """只追加的事件日志。view_for 的唯一实现。"""

    def append(self, game_id: str, round_no: int, events: Sequence[NewEvent]) -> list[Event]:
        """在一个事务里追加一批事件，seq 在局内严格递增。"""
        ...

    def view_for(
        self,
        game_id: str,
        audience: Audience,
        since_seq: int = 0,
        types: Sequence[EventType] | None = None,
        round_no: int | None = None,
    ) -> list[Event]:
        """按受众过滤的事件。audience 为玩家 id、"kp" 或 "public"。匿名广播在非 KP 视图里隐去 actor。"""
        ...

    def get(self, game_id: str, seq: int) -> Event | None: ...

    def truncate(self, game_id: str, from_seq: int) -> None:
        """删掉这一局 seq >= from_seq 的事件（管理员重新开始整局时用；平时只追加）。"""
        ...

    def delete_game(self, game_id: str) -> None:
        """删掉这一局的全部事件（管理员删除结束了的局时用）。"""
        ...

    def restore(self, game_id: str, events: Sequence[Event]) -> None:
        """把这一局的事件整个换成这些（加载存档用）：seq、回合、可见性、时间都照给的写。"""
        ...


class RulePackStore(Protocol):
    """规则包的存储与版本。版本不可变。"""

    def create_pack(self, name: str) -> str: ...

    def save_version(self, pack_id: str, pack: RulePack) -> RulePackVersion:
        """校验通过才保存，否则抛 ValidationFailed。保存成功后这个规则包的草稿被删除。"""
        ...

    def save_draft(self, pack_id: str, pack: RulePack) -> RulePackDraft:
        """保存（覆盖）草稿，不做内容校验。"""
        ...

    def get_draft(self, pack_id: str) -> RulePackDraft: ...

    def delete_draft(self, pack_id: str) -> None:
        """删除草稿；规则包没有任何版本时连规则包一起删除。"""
        ...

    def get_version(self, pack_id: str, version: int) -> RulePackVersion: ...

    def list_packs(self) -> list[RulePackInfo]: ...

    def delete_version(self, pack_id: str, version: int) -> None:
        """调用方负责先确认该版本没有被任何一局使用。"""
        ...


class Rules(Protocol):
    """规则包的校验、公式求值、检定结算。纯函数，不依赖 LLM，不产生随机数。"""

    def validate_pack(self, pack: RulePack) -> list[Problem]: ...

    def validate_formula(
        self,
        pack: RulePack,
        template: str | None,
        formula: str,
        in_entry: str | None = None,
        scope: FormulaScope | None = None,
        other: str = "",
        names: Sequence[str] = (),
    ) -> list[Problem]:
        """校验一条公式：语法、函数白名单、引用的名字是否存在。in_entry 为分组名时允许 this.<列>
        （和这个分组的默认参数，再加上 names：条目、用途自己加的参数）。

        scope 不给时：有 template 按模板校验，没有按检定结果条件校验（可用 roll、target 等）。
        any_entity：任何模板的名字都可以（检定目标值、命名公式）；dice：同上并允许掷骰；
        dice 且给了 template：掷骰公式字段，按这个模板（和条目）校验并允许掷骰；
        script：技能脚本（按这个模板和条目校验）。
        """
        ...

    def complete_names(
        self, pack: RulePack, template: str | None, scope: FormulaScope | None = None
    ) -> list[str]:
        """公式输入框可补全的名字（scope=script 时加上脚本的语句开头）。"""
        ...

    def bonus_effects(self, bonus: str) -> tuple[Effect, ...]:
        """常驻加成的代码编译成一串修正（写错的是空）。"""
        ...

    def docs(self) -> tuple[DocEntry, ...]:
        """语法手册的目录：公式、技能设置、脚本、检定代码的全部写法（说明是翻译键）。"""
        ...

    def validate_sheet(
        self,
        pack: RulePack,
        template: str,
        sheet: JsonValue,
        peers: Peers | None = None,
        *,
        creation: bool = False,
    ) -> list[Problem]:
        """按模板校验角色卡：字段存在、类型与单位、资源不越界、推导值不可直接写。
        creation：玩家建角（提交、预览）时另外检查合计上限（属性点等）；剧本的 NPC、游戏中的状态不查。"""
        ...

    def tidy_sheet(self, pack: RulePack, template: str, sheet: JsonValue) -> JsonValue:
        """去掉模板里已经没有的字段（规则书改版删掉的），其余原样。"""
        ...

    def init_sheet(
        self, pack: RulePack, template: str, sheet: JsonValue, peers: Peers | None = None
    ) -> JsonValue:
        """建角提交后补上运行值的初值。"""
        ...

    def full_sheet(
        self, pack: RulePack, template: str, sheet: JsonValue, peers: Peers | None = None
    ) -> JsonValue:
        """角色卡加上此刻生效的固定条目（规则包分组里带条件的条目）。给人和 KP 看、查能力时用它；
        世界状态里存的卡不含固定条目。卡的结构不合法时原样返回。"""
        ...

    def derive(
        self, pack: RulePack, template: str, sheet: JsonValue, peers: Peers | None = None
    ) -> list[DerivedValue]: ...

    def formula_value(
        self,
        pack: RulePack,
        template: str,
        sheet: JsonValue,
        formula: str,
        peers: Peers | None = None,
    ) -> float:
        """在这个角色身上算一条公式（数值，不掷骰）。"""
        ...

    def derived_tags(
        self,
        pack: RulePack,
        template: str,
        sheet: JsonValue,
        name: str,
        peers: Peers | None = None,
    ) -> frozenset[str]:
        """标签集合类的推导值（kind = tags）；没有这个推导值是空集合。"""
        ...

    def derived_value(
        self,
        pack: RulePack,
        template: str,
        sheet: JsonValue,
        name: str,
        peers: Peers | None = None,
    ) -> float: ...

    def explain(
        self,
        pack: RulePack,
        template: str,
        group: str,
        entry: JsonValue,
        words: Mapping[str, str],
    ) -> list[ExplainLine]:
        """条目（或物品的一种用途：带 config、script、bonus、params 的对象）的设置、脚本、常驻加成写成句子。
        words 是界面翻译表里 ex.* 的字句。写错、转不了的部分跳过。"""
        ...

    def budgets(self, pack: RulePack, template: str, sheet: JsonValue) -> list[BudgetUse]:
        """这张卡在模板的每一项合计上限（例如属性点）上用了多少、最多多少。卡的结构不合法时是空表。"""
        ...

    def describe(
        self,
        pack: RulePack,
        template: str,
        sheet: JsonValue,
        names: tuple[str, ...],
        peers: Peers | None = None,
    ) -> tuple[IntelValue, ...]:
        """角色卡上这些字段或推导值此刻的值（经过修正），给情报用。卡上没有、算不出来的跳过。"""
        ...

    def describe_entries(
        self,
        pack: RulePack,
        template: str,
        sheet: JsonValue,
        group: str,
        peers: Peers | None = None,
    ) -> tuple[tuple[str, tuple[IntelValue, ...]], ...]:
        """一个分组里的全部条目（含生效的固定条目）：条目名和建角时填的列（不含使用时填写的、隐藏的）。"""
        ...

    def check_dice(self, pack: RulePack, check: str) -> str:
        """命名检定用的骰子公式。"""
        ...

    def roll(
        self,
        pack: RulePack,
        expr: str,
        faces: Faces,
        template: str | None = None,
        sheet: JsonValue = None,
        entry: dict[str, JsonValue] | None = None,
        peers: Peers | None = None,
        target: tuple[str, JsonValue, Peers | None] | None = None,
        extra: Mapping[str, float] | None = None,
    ) -> DiceResult:
        """求值一条可以掷骰的公式（例如 1d100、1d str、highest(4, 6, 3)）。

        给了 template 和 sheet 时公式可以引用这张卡上的名字；再给 entry（条目的字段）时可以用 this.<字段>。
        extra 是引擎另外给的名字（例如 distance、level），优先于卡上的名字。
        faces 由 engine 提供，是唯一的随机来源。
        """
        ...

    def plan_script(
        self,
        pack: RulePack,
        script: str,
        faces: Faces,
        template: str,
        sheet: JsonValue,
        entry: dict[str, JsonValue],
        peers: Peers | None = None,
        target: tuple[str, JsonValue, Peers | None] | None = None,
        config: str = "",
        outcome: Mapping[str, float] | None = None,
        damage_kind: str = "",
        scale: float = 1.0,
    ) -> tuple[ScriptStep, ...]:
        """技能脚本（scale 是这次的效果倍数，乘在伤害和增加的数值上；config 是同一条目的技能设置，脚本里可以用它的各项）：在使用者的角色卡和这个条目（entry 是它的列，含这次使用时填写的数）上，
        掷骰算好每一句的数值；modify 的公式除了被修正的推导值自己，其余名字都换成此刻的值。
        没有对象（target 为 None）时跳过作用在 target 上的句子。出错抛 ValidationFailed。"""
        ...

    def check_spec(self, pack: RulePack, name: str) -> CheckSpec:
        """规则包里一个检定的内容（解析它的代码）。没有这个检定抛 NotFound，代码写错抛 ValidationFailed。"""
        ...

    def choice_allowed(self, choices: tuple[str, ...], value: float) -> bool:
        """数值的可选值（E=1、1~5……）里有没有这个数。可选值写错时 False。"""
        ...

    def first_choice(self, choices: tuple[str, ...]) -> float | None:
        """可选值里的第一个数（参数没给时用它）；没有或写错时 None。"""
        ...

    def skill_config(self, config: str, script: str = "") -> SkillConfig:
        """条目的技能设置文本解析成 SkillConfig（没写的项取默认；script 是同一条目的技能脚本，
        设置里可以用它最外层的变量）。写错抛 ValidationFailed。"""
        ...

    def resolve_check(
        self,
        pack: RulePack,
        *,
        entity: str,
        template: str,
        sheet: JsonValue,
        check: str,
        roll: DiceResult,
        difficulty: float | None = None,
        opponent: tuple[str, str, JsonValue, DiceResult] | None = None,
        peers: Peers | None = None,
        opp_check: str | None = None,
        distance: float = 0.0,
        vs_template: str = "",
    ) -> CheckResult:
        """按检定代码算出等级（数字，1 起是成功）。opponent = (实体 id, 模板, 角色卡, 对手的骰子)；
        opp_check 是对手做的检定（默认是这个检定的 opposed_by，再默认同名检定），对手的等级另算（opp_level），
        难度只算在发起的一方。distance 是到对象的距离；vs_template 是没有对抗时对象的模板。"""
        ...

    def stealth(
        self,
        pack: RulePack,
        hider: tuple[str, JsonValue, Peers | None],
        observer: tuple[str, JsonValue, Peers | None],
        distance: float,
    ) -> float:
        """观察者在 distance 米外发现隐匿者的难度（隐匿者模板的 stealth 公式）；0 及以下是不隐匿。
        hider、observer 是 (模板, 角色卡, 同伴)。写错抛 ValidationFailed。"""
        ...

    def resolve_adhoc(self, entity: str, spec: AdHocCheck, roll: DiceResult) -> CheckResult:
        """临时检定：骰子公式加目标值，结果只有成功（1）/ 失败（0）。"""
        ...

    def render(self, pack: RulePack) -> str:
        """规则书：规则包渲染出的全文。"""
        ...


class World(Protocol):
    """世界状态的折叠与 patch 校验。"""

    def initial_state(self, map_id: str | None) -> State: ...

    def apply(self, state: State, ops: Sequence[PatchOp]) -> State:
        """应用 patch，返回新状态；失败抛 ValidationFailed，原状态不变。"""
        ...

    def validate(self, state: State, pack: RulePack) -> list[Problem]:
        """整份世界状态是否符合规则包里的模板。"""
        ...

    def expire(self, state: State, now_second: int) -> list[PatchOp]:
        """到期需要移除的状态。"""
        ...

    def canonical(self, state: State) -> str:
        """稳定的序列化，用于快照比较。"""
        ...


class RoundMachine(Protocol):
    def transition(self, status: RoundStatus, action: str) -> RoundStatus:
        """非法转换抛 IllegalState。"""
        ...


class RandomSource(Protocol):
    def randint(self, a: int, b: int) -> int: ...


type Faces = Callable[[int, int], tuple[int, ...]]
"""(个数, 面数) -> 每颗骰子的点数。"""

# 同一个玩家控制的其他实体：模板名 -> 角色卡；同一个模板有不止一个时为 None（引用它会报错）
type Peers = Mapping[str, JsonValue | None]
type FormulaScope = Literal[
    "any_entity", "dice", "script", "config", "check", "damage", "stealth", "search", "bonus"
]


class Dice(Protocol):
    def faces(self, count: int, sides: int) -> tuple[int, ...]:
        """掷 count 颗 sides 面骰。随机数只在这里产生；调用方（engine）负责写 dice_roll 事件。"""
        ...


class MapStore(Protocol):
    """地图文件的读取与校验。运行时只读文件，不联网。"""

    def load(self, map_id: str) -> MapData: ...

    def list_ids(self) -> list[str]: ...

    def save(self, map_id: str, text: str) -> MapData:
        """校验后保存一份地图文件（GeoJSON 文本）。"""
        ...


class MapMaker(Protocol):
    """管理员输入地名生成地图（联网：查地名、下载 OSM 数据；下载的数据按小块缓存，几张地图重叠的部分只下载一次）。"""

    def search(self, query: str, lang: str) -> list[PlaceCandidate]:
        """查地名或地址；直接输入“纬度,经度”也行。"""
        ...

    def plan(self, pieces: Sequence[RegionPiece]) -> MapPlan: ...

    def start(
        self, map_id: str, name: str, pieces: Sequence[RegionPiece], refresh: bool = False
    ) -> MapJob:
        """在后台开始生成；refresh 时不用缓存、全部重新下载。"""
        ...

    def job(self) -> MapJob | None:
        """最近一次的任务。"""
        ...


class Spatial(Protocol):
    """空间查询。纯函数：输入地图、地图变化和位置，输出命中清单。"""

    def within(
        self,
        m: MapData,
        changes: Sequence[MapChange],
        bodies: Sequence[Body],
        center: Point,
        radius: float,
    ) -> QueryResult: ...

    def sweep(
        self, m: MapData, changes: Sequence[MapChange], bodies: Sequence[Body], shape: SweepShape
    ) -> QueryResult: ...

    def damage(
        self, m: MapData, changes: Sequence[MapChange], shape: SweepShape
    ) -> tuple[BuildingDamage, ...]:
        """范围打到的每栋楼被占去了多少（体积比例）、从多高开始被打到。按楼排好。"""
        ...

    def line_of_sight(
        self, m: MapData, changes: Sequence[MapChange], a: Point, b: Point
    ) -> LosResult: ...

    def perceivable(
        self, m: MapData, changes: Sequence[MapChange], observer: Body, bodies: Sequence[Body]
    ) -> list[str]:
        """观察者能感知到的实体（不含自己）。"""
        ...

    def distance(self, a: Point, b: Point) -> float: ...

    def locate(
        self, m: MapData, name: str | None = None, point: Point | None = None
    ) -> list[str]: ...

    def survey(
        self,
        m: MapData,
        changes: Sequence[MapChange],
        center: Point | None,
        radius: float | None,
        origin: Point | None,
    ) -> list[MapRow]:
        """看地图：范围里（不给是整张地图）每个地物是什么、多大、离 origin 多远、在哪个方向。"""
        ...

    def in_bounds(self, m: MapData, p: Point) -> bool: ...

    def inside_feature(self, m: MapData, feature_id: str, p: Point) -> bool: ...

    def feature_within(
        self,
        m: MapData,
        changes: Sequence[MapChange],
        feature_id: str,
        center: Point,
        radius: float,
    ) -> bool:
        """某个地物是否在球内（用于判断玩家是否看见了地图变化）。"""
        ...

    def route(
        self, m: MapData, a: Point, b: Point, roads: bool = True
    ) -> list[tuple[float, float]]:
        """在地面上从 a 走到 b 的路线：中间的拐点（平面坐标，不含 a、b）。直线不穿过建筑时是空的（走直线）。
        roads（沿路走）：先走到最近的路上，沿道路网走最短路，再走到 b；路网连不上时同不沿路走。
        不沿路走：绕开楼的最短路。不穿楼（除非被楼围死，怎么都走不出去，那时是空的）。"""
        ...

    def flight_path(
        self, m: MapData, changes: Sequence[MapChange], a: Point, b: Point, ceiling: float
    ) -> list[Point] | None:
        """从 a 飞到 b 的中间拐点（不含 a、b）：直线不撞楼就是空的，撞到就（近似）最短地绕开或翻过去，
        不高过 ceiling（米，相对地面）。飞不过去是 None。a、b 要在楼外或正好在楼顶上。"""
        ...

    def roof_under(self, m: MapData, changes: Sequence[MapChange], p: Point) -> str | None:
        """p 站在哪栋楼的楼顶上；不在楼顶是 None。"""
        ...

    def outside_point(self, m: MapData, feature_id: str, p: Point) -> tuple[float, float]:
        """所有楼外离 p 最近的一点（平面坐标；连在一起的楼合起来算）。"""
        ...

    def building_at(self, m: MapData, changes: Sequence[MapChange], p: Point) -> str | None:
        """p 在哪栋楼里（站在楼顶不算）；不在楼里是 None。"""
        ...

    def footing(
        self, m: MapData, changes: Sequence[MapChange], p: Point
    ) -> tuple[str, float] | None:
        """站在楼顶上时：哪栋楼、脚下那块顶面的坡度（度，平顶 0）；不在楼顶上是 None。"""
        ...

    def roof_path(
        self,
        m: MapData,
        changes: Sequence[MapChange],
        feature_id: str,
        a: Point,
        b: Point,
        max_slope: float,
        max_step: float,
    ) -> list[Point] | None:
        """在这栋楼的楼顶上从 a 走到 b 的中间拐点（贴着顶面，不走坡度超过 max_slope 度的面，
        不迈高过 max_step 米的坎）；走不过去是 None。"""
        ...

    def surface_below(
        self, m: MapData, changes: Sequence[MapChange], x: float, y: float
    ) -> tuple[float, str | None]:
        """(x, y) 正下方落脚的地方：最高的那块楼顶的高度和那栋楼（楼由几个部件组成时按部件）；没有楼是 (0, None)。"""
        ...

    def building_spot(
        self,
        m: MapData,
        changes: Sequence[MapChange],
        feature_id: str,
        z: float | None,
        roof: bool = False,
    ) -> Point:
        """楼里高度 z（不给是地面）的一个代表点；roof 是最高那块楼顶上的一点。
        z 正好是某个部件的顶时站在那块楼顶上。没有合适的点抛 ValidationFailed。"""
        ...

    def flight_blockers(
        self, m: MapData, changes: Sequence[MapChange], pts: Sequence[Point]
    ) -> list[str]:
        """一条飞行折线撞到的建筑（空的是没撞到）。"""
        ...

    def viewshed(
        self,
        m: MapData,
        changes: Sequence[MapChange],
        observer: Point,
        inside: str | None,
        radius: float,
    ) -> tuple[ViewSlab, ...]:
        """视觉看得到的空间，按高度切成一层层：规则和两点之间看不看得见一样。"""
        ...

    def seen_spans(
        self,
        m: MapData,
        changes: Sequence[MapChange],
        observer: Track,
        target: Track,
        radius: float,
    ) -> list[tuple[float, float]]:
        """两个都在动的实体：observer 在哪些时间段里看得到 target（距离不超过 radius，并且有视线；
        同一栋楼里要同一层）。radius 由调用的一方按通道的零值规则算好（<= 0 不该调用）。
        连续时间上精确求解，不是每隔一段取样：可见与否只会在距离等于 radius、连线扫过楼角、一方跨过墙、
        连线擦过楼顶或楼底的时刻改变，这些时刻都是一次、二次方程的根；相邻两个时刻之间判断一次就够了。"""
        ...

    def near_spans(self, a: Track, b: Track, radius: float) -> list[tuple[float, float]]:
        """两人相距不超过 radius 的时间段（不看视线；气息通道用）。radius <= 0 时没有。"""
        ...

    def enters(
        self, m: MapData, track: Track, center: Point, radius: float, feature_id: str | None = None
    ) -> float | None:
        """沿 track 第一次进入范围的时刻（以 center 为中心、半径 radius 的球；给了 feature_id 就是那栋建筑的平面范围）。
        一开始就在范围里、或者一直没进去，是 None。"""
        ...

    def along(self, m: MapData, points: Sequence[Point], radius: float) -> list[str]:
        """沿一条折线经过的地物（离折线不超过 radius 米），按经过的先后排列。"""
        ...


class HandleStore(Protocol):
    """代号：按玩家存放，每个玩家一套。"""

    def get(self, player_id: str, entity_id: str) -> Handle | None: ...

    def by_ref(self, player_id: str, ref: str) -> Handle | None: ...

    def list(self, player_id: str) -> list[Handle]: ...

    def ensure(self, player_id: str, entity_id: str) -> Handle:
        """没有代号时分配一个临时代号（#n），等“外观代号”调用命名。"""
        ...

    def set_label(
        self, player_id: str, entity_id: str, label: str, *, by_player: bool
    ) -> Handle: ...

    def set_note(self, player_id: str, entity_id: str, note: str) -> Handle: ...

    def delete_players(self, player_ids: Sequence[str]) -> None:
        """删掉这些玩家的全部代号（重新开始或删除一局时用）。"""
        ...

    def restore(self, handles: Sequence[Handle]) -> None:
        """写入这些代号（加载存档用；每个玩家按给的顺序排）。先用 delete_players 清掉旧的。"""
        ...
