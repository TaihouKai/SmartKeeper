"""管理员输入地名生成地图：候选地点、地图范围的组成、生成前的估算、生成任务的进度。"""

from __future__ import annotations

from typing import Literal

from smartkeeper.contracts.base import Frozen
from smartkeeper.contracts.errors import Problem


class PlaceCandidate(Frozen):
    """查地名得到的一个候选地点。

    id 是 OSM 的对象（"R123" 关系、"W123" 线、"N123" 点），直接输入的坐标是 "@纬度,经度"。
    area_km2 是它的边界有多大；0 表示只是一个点（没有边界），只能取它周围一圈。"""

    id: str
    name: str
    type: str = ""  # OSM 的分类，例如 "boundary=administrative"、"railway=station"
    lon: float
    lat: float
    area_km2: float = 0.0


class RegionPiece(Frozen):
    """地图范围的一块：一个地点的边界，或者它周围 radius_m 米的圆。"""

    place: str
    radius_m: float | None = None  # None：取这个地点的边界


class MapPlan(Frozen):
    """生成前的估算：这些块合起来多大、要下载多少小块、其中多少已经缓存。"""

    area_km2: float
    tiles: int
    cached: int
    oldest: str | None = None  # 缓存里最早下载的那一小块的日期（ISO）；没有缓存是空的
    max_km2: float


class MapJob(Frozen):
    """生成地图的任务。同一时间只有一个。"""

    map_id: str
    name: str
    state: Literal["running", "done", "failed"]
    stage: Literal["download", "convert", "save"] = "download"
    tiles: int = 0
    done: int = 0  # 已经处理完的小块
    cached: int = 0  # 其中直接用了缓存的
    counts: dict[str, int] = {}  # 生成好的地图里各种地物有多少
    error: Problem | None = None
