"""行动声明的结构化意图。"""

from __future__ import annotations

from typing import Literal, cast

from pydantic import Field, model_validator

from smartkeeper.contracts.base import Frozen
from smartkeeper.contracts.geometry import Location, Point


class TargetRef(Frozen):
    kind: Literal["entity", "feature", "point"]
    id: str | None = None
    point: Point | None = None


class ActionItem(Frozen):
    """一个行动条目。id 由引擎在写入 action_declared 时分配，解析结果里为空。"""

    id: str | None = None
    actor: str  # 执行者：该玩家控制的某个实体
    verb: str
    targets: tuple[TargetRef, ...] = ()
    # 这一段移动的终点（下一个停靠点）。路线由引擎按“飞还是走”的规则找（timeline.plan_route）；
    # 要经过几个地方就写几条，同一个角色的条目按顺序衔接，每到一处都可以接着做别的事
    destination: Location | None = None
    # 走路时沿路走（道路网）；False 是不沿路、绕开楼走最短的。飞行不管这个
    roads: bool = True
    detail: str = ""
    act_seconds: int = Field(default=0, ge=0)  # 动作本身的耗时，解析时由 KP 估算，不含移动
    entry: str | None = None  # 用了哪个技能（条目名或 ID）：耗时至少是它的施放时间
    move_seconds: int = Field(default=0, ge=0)  # 走到 destination 的耗时，由引擎算
    params: dict[str, float] = {}  # 用技能时选的参数（界面上选的；没选的按默认）
    # 一起走：同一个值的几条（不同的角色）移动耗时取其中最慢的，一起出发、一起到
    group: str | None = None
    # 相对这个角色这次的移动什么时候做：after 按列出的顺序（默认）；before 出发之前做（排到最前面）；
    # during 边走边做（路上聊天、边走边看）：和这个角色的移动同时进行，只有比路程长的部分另外花时间
    when: Literal["after", "before", "during"] = "after"
    # 等这几条（同一份行动里条目的下标，从 0 数，可以是别的角色的）做完再开始，例如“我先传话，她听完再出手”
    after: tuple[int, ...] = ()

    @model_validator(mode="before")
    @classmethod
    def _legacy(cls, data: object) -> object:
        """旧数据里的必经点（via）和巡航高度（altitude）：2026-12-01 起不用了，读到就丢掉。"""
        if not isinstance(data, dict):
            return data
        d = cast(dict[str, object], data)
        if "via" not in d and "altitude" not in d:
            return d
        return {k: v for k, v in d.items() if k not in ("via", "altitude")}


class ComposedAction(Frozen):
    """玩家在界面上点出来的一条行动（不经过 KP 解析）：actor 去 destination（下一个停靠点，companions 和他一起走），
    和/或者用 entry 这个技能（对 target，参数 params），和/或者原地待 wait_seconds 秒什么也不做。都是实体 id。"""

    actor: str
    destination: Location | None = None
    roads: bool = True  # 走路时沿路走（见 ActionItem.roads）
    companions: tuple[str, ...] = ()
    entry: str | None = None
    target: TargetRef | None = None
    params: dict[str, float] = {}
    wait_seconds: int = 0  # 原地待着、什么也不做的时间（秒）；0 是不等


class Step(Frozen):
    """进行中行动的一步：先从 start 移动到 to（move 秒），再做动作（act 秒）。"""

    item: str  # 行动条目 id
    targets: tuple[str, ...] = ()  # 条目以之为目标的实体
    start: Point | None = None
    to: Location | None = None
    # 从 start 到 to 中间经过的拐点（三维，按顺序）：走路时先在原地上下到目标高度，再沿路走；
    # 空的是直线（走路仍是先竖直再水平，旧数据也这样算）
    path: tuple[Point, ...] = ()
    # path 里每个拐点在移动时间里的位置（0～1，和 path 一样长）：走路、飞行混在一起时速度不同；
    # 空的是一路同一个速度，按长度均分
    path_t: tuple[float, ...] = ()
    wait: int = 0  # 开始之前在原地等几秒（等别的角色先做完某件事）
    move: int = 0
    act: int = 0
    fly: bool = False  # 飞过去（直线）还是走过去（先竖直再水平）
    # 这一步用的技能：动作做完的那一刻由引擎执行（结算时），参数是玩家选的
    entry: str | None = None
    params: dict[str, float] = {}
    # 范围技能瞄准的那一点（玩家在地图上瞄的）：范围从使用者朝这一点展开（球以它为中心）；没有时朝第一个对象
    aim: Point | None = None


class Activity(Frozen):
    """一个实体进行中的行动（世界状态 /activities/<实体 id>）。只有引擎能写。"""

    player: str
    start: int  # 开始时刻（秒）
    end: int  # 结束时刻（秒）
    steps: tuple[Step, ...]


class ClaimRef(Frozen):
    """行动里对往事的引用，例如“我以前打过 @某人 一巴掌”。"""

    text: str
    entities: tuple[str, ...] = ()
    features: tuple[str, ...] = ()


class Intent(Frozen):
    items: tuple[ActionItem, ...]
    claims: tuple[ClaimRef, ...] = ()
    quotes: tuple[int, ...] = ()  # 玩家用“引用”按钮引用的事件序号
    unresolved: tuple[str, ...] = ()  # 对应不上的指代；非空时不能提交
    # 玩家写的补充文字和他在界面上点的行动矛盾：KP 写下原因，不能提交
    conflict: str = ""
    # KP 解析时判断：几秒以内的小事、只涉及他自己的角色、别人察觉不到。引擎再核对（没人看得见他）后当场出结果
    instant: bool = False
