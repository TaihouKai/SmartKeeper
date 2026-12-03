"""管理员输入地名生成地图：查地名 → 拼范围 → 按小块取 OSM 数据（有缓存用缓存）→ 转换 → 存成地图文件。

生成在后台线程里做（单进程，不引入队列），同一时间只有一个任务；管理台轮询进度。"""

from __future__ import annotations

import sys
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from smartkeeper.contracts import (
    IllegalState,
    MapJob,
    MapPlan,
    MapStore,
    PlaceCandidate,
    Problem,
    RegionPiece,
    SmartKeeperError,
    ValidationFailed,
)
from smartkeeper.mapdata.fileformat import dump_map
from smartkeeper.mapdata.heights import DEFAULT_HEIGHTS
from smartkeeper.mapdata.importer import convert
from smartkeeper.mapdata.osmhttp import OsmSource
from smartkeeper.mapdata.places import PlaceBook, area_km2
from smartkeeper.mapdata.store import MAP_ID
from smartkeeper.mapdata.tiles import TileCache, merge, tiles_for

DEFAULT_MAX_KM2 = 50.0


class OsmMapMaker:
    """实现 contracts.MapMaker。cache_dir 下放地点（places/、searches/）和 OSM 小块（tiles/）。"""

    def __init__(
        self,
        store: MapStore,
        cache_dir: Path,
        source: OsmSource,
        max_km2: float = DEFAULT_MAX_KM2,
        defaults: Mapping[str, float] = DEFAULT_HEIGHTS,
    ) -> None:
        self._store = store
        self._places = PlaceBook(cache_dir, source)
        self._tiles = TileCache(cache_dir / "tiles", source)
        self._max = max_km2
        self._defaults = defaults
        self._lock = threading.Lock()
        self._job: MapJob | None = None
        self._thread: threading.Thread | None = None

    def search(self, query: str, lang: str) -> list[PlaceCandidate]:
        try:
            return self._places.search(query, lang)
        except SmartKeeperError:
            raise
        except Exception as err:
            raise IllegalState("mapgen.search_failed", error=str(err)[:300]) from err

    def plan(self, pieces: Sequence[RegionPiece]) -> MapPlan:
        region = self._places.region(pieces)
        size = area_km2(region)
        if size > self._max:  # 超过上限的不数小块（整个城市、国家的小块数也数不过来）
            return MapPlan(area_km2=round(size, 3), tiles=0, cached=0, max_km2=self._max)
        tiles = tiles_for(region)
        dates = [d for d in (self._tiles.cached_at(t) for t in tiles) if d is not None]
        return MapPlan(
            area_km2=round(size, 3),
            tiles=len(tiles),
            cached=len(dates),
            oldest=min(dates).date().isoformat() if dates else None,
            max_km2=self._max,
        )

    def job(self) -> MapJob | None:
        with self._lock:
            return self._job

    def _set(self, **changes: Any) -> None:
        with self._lock:
            assert self._job is not None
            self._job = self._job.model_copy(update=changes)

    def start(
        self, map_id: str, name: str, pieces: Sequence[RegionPiece], refresh: bool = False
    ) -> MapJob:
        if not MAP_ID.match(map_id):
            raise ValidationFailed("map.bad_id", id=map_id)
        if map_id in self._store.list_ids():
            raise IllegalState("map.exists", id=map_id)
        region = self._places.region(pieces)
        size = area_km2(region)
        if size > self._max:
            raise ValidationFailed("mapgen.too_big", area=round(size, 1), max=self._max)
        tiles = tiles_for(region)
        if not tiles:
            raise ValidationFailed("mapgen.no_region")
        with self._lock:
            if self._job is not None and self._job.state == "running":
                raise IllegalState("mapgen.busy", id=self._job.map_id)
            self._job = MapJob(
                map_id=map_id, name=name or map_id, state="running", tiles=len(tiles)
            )
            job = self._job

        def run() -> None:
            try:
                chunks: list[list[dict[str, Any]]] = []
                cached = 0
                for k, t in enumerate(tiles):
                    elements, hit = self._tiles.get(t, refresh)
                    chunks.append(elements)
                    cached += hit
                    self._set(done=k + 1, cached=cached)
                self._set(stage="convert")
                w, s, e, n = region.bounds
                m = convert(
                    merge(chunks),
                    map_id=map_id,
                    name=job.name,
                    bbox=(s, w, n, e),
                    defaults=self._defaults,
                    clip=region,
                )
                self._set(stage="save")
                if map_id in self._store.list_ids():  # 下载期间别人用了这个 id
                    raise IllegalState("map.exists", id=map_id)
                self._store.save(map_id, dump_map(m))
                counts: dict[str, int] = {}
                for f in m.features:
                    counts[f.kind] = counts.get(f.kind, 0) + 1
                self._set(state="done", counts=counts)
            except SmartKeeperError as err:
                if (
                    err.problems
                ):  # 转换出来的地图通不过校验（程序的毛病）：把具体问题带上，不然查不了
                    print(f"map generation failed: {err}", file=sys.stderr)
                    error = Problem(code="mapgen.failed", params={"error": str(err)[:300]})
                else:
                    error = Problem(code=err.code, params=err.params)
                self._set(state="failed", error=error)
            except Exception as err:  # 下载失败、数据坏了：记下来给管理员看，不让线程悄悄死掉
                print(f"map generation failed: {err!r}", file=sys.stderr)
                self._set(
                    state="failed",
                    error=Problem(code="mapgen.failed", params={"error": str(err)[:300]}),
                )

        self._thread = threading.Thread(target=run, name=f"mapgen-{map_id}", daemon=True)
        self._thread.start()
        return job

    def wait(self, timeout: float | None = None) -> MapJob | None:
        """等后台任务结束（测试和命令行用）。"""
        if self._thread is not None:
            self._thread.join(timeout)
        return self.job()
