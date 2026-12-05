"""地图与空间查询的数据类型。坐标一律是以地图原点为基准的平面米制坐标。"""

from __future__ import annotations

from typing import Literal, cast

from pydantic import JsonValue, model_validator

from smartkeeper.contracts.actions import TargetRef
from smartkeeper.contracts.base import Frozen
from smartkeeper.contracts.geometry import Point
from smartkeeper.contracts.sheet import Shape

FeatureKind = Literal["building", "road", "park", "water", "landmark"]

# 平面几何：多边形是外环加若干内环；线是点列；点是一个坐标。全部单位米。
type Ring = tuple[tuple[float, float], ...]


# 屋顶的一个三角面：三个顶点 (x, y, z)，z 是离地高度（米）
type RoofTriangle = tuple[
    tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]
]


class BuildingPart(Frozen):
    """楼的一个部件：平面轮廓（外环在前，其余为洞）× 底高到顶面（米）。裙楼和塔楼、架空的连廊各是一个部件。
    顶面默认是平的（高 height）；roof 给了就是这些三角面拼成的斜屋顶（坡顶、穹顶……），三角面在平面上正好铺满轮廓，
    这时 height 是屋顶最高处（按 roof 算，不用另外给）。墙从底一直竖到屋顶的边。"""

    polygon: tuple[Ring, ...]
    height: float = 0.0
    min_height: float = 0.0
    roof: tuple[RoofTriangle, ...] = ()

    @model_validator(mode="before")
    @classmethod
    def _ridge(cls, data: object) -> object:
        """有斜屋顶时，顶高是屋顶最高处。"""
        if not isinstance(data, dict):
            return data
        d = cast(dict[str, object], data)
        roof = d.get("roof")
        if not roof:
            return d
        zs = [float(v[2]) for tri in cast(list[list[list[float]]], roof) for v in tri]
        return {**d, "height": max(zs)}


class MapFeature(Frozen):
    """地图上的一个地物。建筑的实体是它的部件（parts）；没有部件时整栋就是一个部件：
    轮廓（polygon）× 底高（min_height）到顶高（height）。有部件时 polygon 是整栋的轮廓（名字、在不在楼里按它），
    height、min_height 由部件算出（最高的顶、最低的底），不用另外给。"""

    id: str
    kind: FeatureKind
    name: str = ""
    polygon: tuple[Ring, ...] | None = None  # 外环在前，其余为洞
    line: Ring | None = None
    point: tuple[float, float] | None = None
    height: float = 0.0  # 顶高，米；只对建筑有意义
    min_height: float = 0.0  # 底高，米
    parts: tuple[BuildingPart, ...] = ()
    # 这是什么地方（自由文本）：真实地图取自 OSM 标签（例如 "amenity=hospital"），
    # 自己画的地图由作者写（例如 "德鲁伊圣所"）；不知道是空的
    type: str = ""

    @model_validator(mode="before")
    @classmethod
    def _envelope(cls, data: object) -> object:
        """有部件时，整栋的顶高、底高按部件算。"""
        if not isinstance(data, dict):
            return data
        d = cast(dict[str, object], data)
        parts = d.get("parts")
        if not parts:
            return d
        tops: list[float] = []
        bases: list[float] = []
        for p in cast(list[object], parts):
            if isinstance(p, BuildingPart):
                tops.append(p.height)
                bases.append(p.min_height)
            elif isinstance(p, dict):
                q = BuildingPart.model_validate(p)
                tops.append(q.height)
                bases.append(q.min_height)
        if not tops:
            return d
        return {**d, "height": max(tops), "min_height": min(bases)}

    def solids(self) -> tuple[BuildingPart, ...]:
        """建筑的实体部件：有 parts 就是它们，没有是整栋一个。不是建筑（或没有轮廓）是空的。"""
        if self.kind != "building" or self.polygon is None:
            return ()
        if self.parts:
            return self.parts
        return (BuildingPart(polygon=self.polygon, height=self.height, min_height=self.min_height),)


class MapOrigin(Frozen):
    lon: float
    lat: float


class MapData(Frozen):
    id: str
    name: str
    origin: MapOrigin
    bounds: tuple[float, float, float, float]  # minx, miny, maxx, maxy（米）
    features: tuple[MapFeature, ...]
    attribution: str = "© OpenStreetMap contributors"

    def feature(self, fid: str) -> MapFeature | None:
        return next((f for f in self.features if f.id == fid), None)


class MapChange(Frozen):
    """世界状态 map_changes 里的一项。above_z 为空表示整栋被毁，否则只毁掉该高度以上的部分。"""

    feature: str
    status: Literal["destroyed"] = "destroyed"
    above_z: float | None = None
    known_by: tuple[str, ...] = ()
    public: bool = False


class Body(Frozen):
    """空间查询看到的实体：位置和感知相关的推导值（视觉、气息两个通道，见 REQUIRED_DERIVED）。"""

    id: str
    pos: Point
    inside: str | None = None
    sight_radius: float = 0.0
    concealment: float = 1.0
    presence_radius: float = 0.0
    presence: float = 0.0
    invisible: bool = False


class SweepShape(Frozen):
    """已经确定了尺寸和位置的扫掠形状（立方体落到地图上就是一个 box）。

    - capsule：长条，以线段 a→b 为轴、半径 radius 的圆柱，两头是平的（a 之前、b 之后都不算）
    - box：从 origin 出发朝 toward 的水平方向，长 length、宽 width、高 height（以 origin.z 为中心）
    - sphere：球心 center、半径 radius
    - cone：顶点 origin，朝 toward，长 length，半角 angle（度）
    """

    kind: Literal["capsule", "box", "sphere", "cone"]
    a: Point | None = None
    b: Point | None = None
    origin: Point | None = None
    toward: Point | None = None
    center: Point | None = None
    radius: float | None = None
    length: float | None = None
    width: float | None = None
    height: float | None = None
    angle: float | None = None


class AimPreview(Frozen):
    """玩家在地图上瞄范围技能时看到的：范围的样子（几圈三维的线，每圈首尾不重复，只用来画；
    例如长条是两头的圆，界面取它们的凸包当外形）、范围里会受影响的人（实体 id，只有这个玩家此刻感知得到的，
    包括自己的角色），够不够得着（射程），以及会毁掉的楼（技能能毁楼时）。"""

    rings: tuple[tuple[Point, ...], ...] = ()
    hits: tuple[str, ...] = ()
    in_range: bool = True
    buildings: tuple[str, ...] = ()


class BuildingHit(Frozen):
    feature: str
    z_from: float
    z_to: float


class BuildingDamage(Frozen):
    """范围打到的一栋楼：从多高开始被打到（z_from，米），和从那里往上那一截（还没毁掉的部分）被范围占去的体积比例
    （share，0～1）。"""

    feature: str
    share: float
    z_from: float


class QueryResult(Frozen):
    entities: tuple[str, ...] = ()
    features: tuple[str, ...] = ()
    buildings: tuple[BuildingHit, ...] = ()


class Track(Frozen):
    """一个实体在一段时间里怎么动：在 times[i] 时刻位于 points[i]，相邻两个时刻之间匀速直线移动；
    inside[i] 是 times[i] 到 times[i+1] 这一段所在的建筑（没有是 None）。不动的实体是两个时刻、同一个点。"""

    times: tuple[float, ...]
    points: tuple[Point, ...]
    inside: tuple[str | None, ...]


class LosResult(Frozen):
    visible: bool
    blockers: tuple[str, ...] = ()


class ViewSlab(Frozen):
    """视觉看得到的空间的一层：离地 base 到 top 米之间，看得到的范围是这几块多边形
    （每块是外圈和洞，平面坐标）。按这一层中间的高度算视线。"""

    base: float
    top: float
    polygons: tuple[tuple[tuple[tuple[float, float], ...], ...], ...]


class MapRow(Frozen):
    """看地图查询的一行：一个地物是什么、多大、离参照点多远、在哪个方向（N、NE……；没有参照点是空的）。"""

    id: str
    kind: FeatureKind
    name: str = ""
    place: str = ""  # 剧情里给它起过的名字（同一栋楼有几个时用顿号连起来）
    type: str = ""
    area: float = 0.0  # 占地面积（平方米）；道路、地标是 0
    height: float = 0.0
    distance: float | None = None  # 平面距离（米）
    bearing: str = ""


class SpatialQuery(Frozen):
    """KP 在检定规划里声明的一次空间查询。

    - kind=within：center（或 center_entity）+ radius
    - kind=sweep：由 entity 的能力 ability 给出形状，KP 只给 toward；
      能力没有结构化参数时，KP 在 shape 里直接给种类和尺寸（同样记入日志）
    - kind=line_of_sight：两个实体或点
    - kind=distance：两个实体或点
    - kind=locate：name 或 point
    - kind=map（看地图）：列出地物给 KP 挑地方。center + radius 限定范围（不给是整张地图）；
      entity 是问的人（距离、方向从他算；没有就从 center 算）；kinds、name（名字或类型里含其中一个词，
      空格分开）、named（只要有名字的 / 只要没名字的）筛选；sort 排序；limit 最多列几个
    """

    query_id: str
    kind: Literal["within", "sweep", "line_of_sight", "distance", "locate", "map"]
    entity: str | None = None
    ability: str | None = None
    toward: TargetRef | None = None
    shape: Shape | None = None
    center: TargetRef | None = None
    radius: float | None = None
    a: TargetRef | None = None
    b: TargetRef | None = None
    name: str | None = None
    point: Point | None = None
    kinds: tuple[FeatureKind, ...] = ()
    named: bool | None = None
    sort: Literal["distance", "area", "height"] = "distance"
    limit: int = 20


class SpatialQueryResult(Frozen):
    query_id: str
    kind: str
    shape: SweepShape | None = None
    result: QueryResult | None = None
    los: LosResult | None = None
    distance: float | None = None
    features: tuple[str, ...] = ()
    rows: tuple[MapRow, ...] = ()  # kind=map：列出的地物
    total: int | None = None  # kind=map：符合条件的一共几个（列出的可能只是前 limit 个）


class PresenceEntry(Frozen):
    """在场列表的一项。PC 和 NPC 的字段完全相同，ref 是给这个玩家的不透明引用。"""

    ref: str
    label: str
    note: str = ""
    pos: Point
    inside: str | None = None
    # 只感到气息（没看见）：ref 和 label 是每轮换一套的匿名编号，不是代号
    sensed: bool = False
    dead: bool = False  # 看见的是尸体（尸体没有气息，只感到气息的不会是死人）


class IntelValue(Frozen):
    """情报里的一个值：字段名、显示名、值（带名字的可选值另给名字，例如 4 -> B）。"""

    name: str
    label: str = ""
    value: JsonValue = None
    shown: str | None = None


class IntelFact(Frozen):
    """玩家得知的关于某个实体的一件事。

    field：对方卡上的一个字段或推导值；entry：对方有这么一个条目（技能、法宝……）和它的列；note：KP 给的线索。
    source：rule（规则包的“看见就知道”）、use（对方用了什么被认出来）、kp（KP 判定）。
    """

    kind: Literal["field", "entry", "note"]
    field: IntelValue | None = None
    entry: str = ""
    columns: tuple[IntelValue, ...] = ()
    text: str = ""
    source: Literal["rule", "use", "kp"]
    game_seconds: int = 0


class SeenEntry(Frozen):
    ref: str
    label: str
    note: str = ""
    intel: tuple[IntelFact, ...] = ()  # 我知道的关于他的事（同一个字段、同一个条目只留最新的）
    # 我知道他已经死了（不知道的照旧是 False：不泄露死讯）。界面上“见过的人”不列，但还能 @、旧消息里照样认得
    dead: bool = False


class DocEntry(Frozen):
    """语法手册的一条：名字、分类、签名（代码）、说明（翻译键）、参数（名字、说明翻译键）。"""

    name: str
    category: Literal[
        "basics", "config", "shape", "verb", "script", "function", "variable", "check"
    ]
    sig: str
    desc: str
    params: tuple[tuple[str, str], ...] = ()
    # 能填什么：每种写法（代码）和它的意思（翻译键）；example 是一行例子（代码）
    values: tuple[tuple[str, str], ...] = ()
    example: str = ""


class AllianceItem(Frozen):
    """结盟里的一项（对这个玩家而言）：id 用来回应、撤回或解除；who 是他对另一方的叫法（不认识的是“某人”）。"""

    id: int
    who: str


class AllianceView(Frozen):
    """一个玩家的结盟：别人向他提的、他提了还没回应的、已经结成的。"""

    incoming: tuple[AllianceItem, ...] = ()
    outgoing: tuple[AllianceItem, ...] = ()
    allies: tuple[AllianceItem, ...] = ()


class PlacementSeen(Frozen):
    """玩家的实体察觉到的设置物。自己放的带名字（label），别人放的 label 为空。ref 是不透明的引用。"""

    ref: str
    label: str = ""
    pos: Point
    radius: float
    mine: bool = False
    # 整栋建筑的设置物：就是这栋楼（地物 id），范围不是球。只告诉放的人
    building: str | None = None


class StatusValue(Frozen):
    """状态栏上的一项（规则包里标了 status 的字段或推导值）：显示名、现在的值、上限（有上下限的数值才有）、单位。
    是/否的只在“是”的时候出现，值是 True。标签集合的推导值是文字。"""

    name: str
    label: str
    value: float | bool | str
    max: float | None = None
    unit: str | None = None


class OwnEntity(Frozen):
    ref: str
    name: str
    pos: Point | None
    inside: str | None
    presence: tuple[PresenceEntry, ...]
    placements: tuple[PlacementSeen, ...] = ()
    # 此刻的感知半径（米）：视觉、气息；这个通道关着（因子 <= 0）是 0。地图上画感知范围用
    sight_radius: float = 0
    presence_radius: float = 0
    fly_ceiling: float = 0  # 此刻能飞到离地多高（米）；不能飞是 0。界面上显示“升空 / 降落”用
    vehicle: RideView | None = None  # 此刻在开什么（骑着坐骑也算）
    riding: str | None = None  # 坐在谁开的交通工具上（驾驶者的引用）
    ride_offer: str | None = None  # 谁请他上车、等他点同意（驾驶者的引用）
    boardable: tuple[str, ...] = ()  # 在开的时候：身边能带上车的人（自己的角色、盟友）
    drivable: tuple[str, ...] = ()  # 身边能开的、自己的车（车的 id）
    falling: FallView | None = None  # 在空中失去了飞行、正在坠落
    status: tuple[StatusValue, ...] = ()  # 状态栏（生命值、魔力值之类），按规则包里的顺序


class FallView(Frozen):
    """正在坠落：从多高（米）、玩家写下的应对（还没写是空的）。"""

    height: float
    response: str = ""


class Vehicle(Frozen):
    """一辆具体的交通工具（世界状态 /vehicles/<id>）：哪一种、谁的（玩家）、停在哪、谁在开（没人开是 None）。
    只有主人看得见它停在哪；别人眼里路边的车就是路边的车。"""

    kind: str
    label: str = ""  # 例如“红色的旧摩托”
    owner: str  # 玩家 id
    pos: Point
    inside: str | None = None
    driver: str | None = None


class RideView(Frozen):
    """一个角色此刻在开的交通工具：哪一辆（自带的坐骑是 None）、哪一种、几个座、谁坐着、请了谁还没回。"""

    id: str | None
    kind: str
    label: str
    seats: int
    passengers: tuple[str, ...] = ()
    pending: tuple[str, ...] = ()


class VehicleSeen(Frozen):
    """自己的一辆车（只有主人看得见）：停在哪、谁在开（驾驶者的引用，没人开是 None）。"""

    id: str
    kind: str
    label: str
    pos: Point
    inside: str | None = None
    driver: str | None = None


class Scene(Frozen):
    entities: tuple[OwnEntity, ...]
    map_changes: tuple[MapChange, ...]
    seen: tuple[SeenEntry, ...]  # “见过的人”：感知过的全部实体，不在场时也能 @
    vehicles: tuple[VehicleSeen, ...] = ()  # 自己的车


class Handle(Frozen):
    player_id: str
    entity_id: str
    ref: str
    label: str
    note: str = ""
    auto: bool = True  # 代号由系统生成，尚未被玩家改名
    named: bool = False  # 已由“外观代号”调用命名


OwnEntity.model_rebuild()
