"""OSM 数据按小块下载、缓存。

全世界按经纬度切成固定的 0.01° × 0.01° 小块（约 1 公里见方，越往两极东西越窄），每一块用 Overpass 单独下载，
原样（压缩）存进缓存目录。一张地图要哪些小块就取哪些：缓存里有的直接读，没有的才下载。几张地图重叠的
地方（例如先做了涩谷 + 新宿，再做新宿 + 池袋）只下载一次。

- 缓存存的是 Overpass 的原始数据，不是转换好的地图：导入规则改进了，用缓存重新生成就能得到新的结果。
- 查询语句改了（多取了别的东西）缓存自动作废：目录名是查询语句的指纹。
- 一条线、一个多边形关系跨好几块时每块都会带上完整的它（Overpass 的 `out geom`），合并时按 OSM 的 id 去重。
- 缓存不会自己过期：OSM 数据变化慢，要最新的就在生成时选“重新下载”。
"""

from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from shapely.geometry import box
from shapely.geometry.base import BaseGeometry
from shapely.prepared import prep

from smartkeeper.mapdata.osmhttp import OsmSource
from smartkeeper.mapdata.overpass import overpass_query

STEP = 100  # 每度切成这么多块：0.01°
type Tile = tuple[
    int, int
]  # (纬度序号, 经度序号)：这一块是 [i/STEP, (i+1)/STEP] × [j/STEP, (j+1)/STEP]


def tile_bbox(t: Tile) -> tuple[float, float, float, float]:
    """(south, west, north, east)。"""
    i, j = t
    return (i / STEP, j / STEP, (i + 1) / STEP, (j + 1) / STEP)


def tiles_for(region: BaseGeometry) -> list[Tile]:
    """和这个范围（经纬度）有重叠的小块，按纬度、经度排好。"""
    if region.is_empty:
        return []
    w, s, e, n = region.bounds
    p = prep(region)
    out: list[Tile] = []
    for i in range(math.floor(s * STEP), math.ceil(n * STEP)):
        for j in range(math.floor(w * STEP), math.ceil(e * STEP)):
            ts, tw, tn, te = tile_bbox((i, j))
            cell = box(tw, ts, te, tn)
            if p.intersects(cell) and not p.touches(cell):  # 只碰到边的不算
                out.append((i, j))
    return out


def query_version() -> str:
    """查询语句的指纹：语句一改，旧缓存就不用了。"""
    return hashlib.sha1(overpass_query(0, 0, 0, 0).encode("utf-8")).hexdigest()[:12]


class TileCache:
    def __init__(self, directory: Path, source: OsmSource) -> None:
        self._dir = directory / query_version()
        self._source = source

    def _path(self, t: Tile) -> Path:
        return self._dir / f"{t[0]}_{t[1]}.json.gz"

    def cached_at(self, t: Tile) -> datetime | None:
        path = self._path(t)
        if not path.is_file():
            return None
        return datetime.fromtimestamp(path.stat().st_mtime, UTC)

    def get(self, t: Tile, refresh: bool = False) -> tuple[list[dict[str, Any]], bool]:
        """这一块的 OSM 元素，和是不是来自缓存。"""
        path = self._path(t)
        if not refresh and path.is_file():
            with gzip.open(path, "rt", encoding="utf-8") as f:
                return cast(list[dict[str, Any]], json.load(f)), True
        data = self._source.overpass(overpass_query(*tile_bbox(t)))
        elements = cast(list[dict[str, Any]], data.get("elements", []))
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        with gzip.open(tmp, "wt", encoding="utf-8") as f:
            json.dump(elements, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, path)
        return elements, False


_ORDER = {"node": 0, "way": 1, "relation": 2}


def merge(chunks: Iterable[Sequence[dict[str, Any]]]) -> dict[str, Any]:
    """几块的元素合在一起：按 OSM 的 id 去重，按类型和 id 排序（同样的数据不管怎么分块，结果都一样）。"""
    seen: dict[tuple[str, int], dict[str, Any]] = {}
    for chunk in chunks:
        for el in chunk:
            seen.setdefault((str(el.get("type")), int(el.get("id", 0))), el)
    keys = sorted(seen, key=lambda k: (_ORDER.get(k[0], 3), k[1]))
    return {"elements": [seen[k] for k in keys]}
