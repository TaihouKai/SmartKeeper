"""联网的公共服务：Overpass（下载 OSM 数据，依次试几个镜像）、Nominatim 和 Photon（查地名）。

都是基于 OpenStreetMap 的免费服务，全世界通用。查地名用两个：Nominatim 认得翻译过的名字（“冬宫”“圣彼得堡”），
但对不带空格的中日文常常查歪（“新宿駅”会给出合肥市）；Photon 对当地文字的名字查得准。请求头只带程序名，不带任何个人信息。
Nominatim 的使用规定：每秒最多一次请求、结果要缓存（缓存在 places.py 里做）。"""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Mapping, Sequence
from typing import Any, Protocol, cast

import httpx

from smartkeeper.mapdata.overpass import OVERPASS_URLS

USER_AGENT = "SmartKeeper-map-importer/0.2"
NOMINATIM_URL = "https://nominatim.openstreetmap.org"
PHOTON_URL = "https://photon.komoot.io/api/"


class OsmSource(Protocol):
    """下载 OSM 数据、查地名。测试用假的（不联网）。"""

    def overpass(self, query: str) -> dict[str, Any]: ...

    def nominatim(self, endpoint: str, params: Mapping[str, str]) -> Any: ...

    def photon(self, params: Mapping[str, str]) -> Any: ...


class HttpOsm:
    def __init__(self, overpass_urls: Sequence[str] = OVERPASS_URLS, tries: int = 6) -> None:
        self._urls = tuple(overpass_urls)
        self._tries = tries
        self._lock = threading.Lock()
        self._last = 0.0

    def overpass(self, query: str) -> dict[str, Any]:
        last: Exception | None = None
        for attempt in range(self._tries):
            for url in self._urls:
                try:
                    resp = httpx.post(
                        url,
                        data={"data": query},
                        headers={"User-Agent": USER_AGENT},
                        timeout=200,
                    )
                    resp.raise_for_status()
                    data = cast(dict[str, Any], resp.json())
                    # 服务器超时或内存不够时仍回 200，只在 remark 里说一句：结果不完整，不能用
                    remark = str(data.get("remark") or "")
                    if "runtime error" in remark or "Query timed out" in remark:
                        raise ValueError(remark)
                    return data
                except (httpx.HTTPError, ValueError) as err:
                    print(f"overpass {url} failed: {err}", file=sys.stderr)
                    last = err
            # 公共镜像偶尔一起忙不过来（502、504）：等一会儿再轮一遍，前后等大约五分钟
            time.sleep(20 * (attempt + 1))
        assert last is not None
        raise last

    def nominatim(self, endpoint: str, params: Mapping[str, str]) -> Any:
        with self._lock:
            wait = self._last + 1.1 - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            try:
                resp = httpx.get(
                    f"{NOMINATIM_URL}/{endpoint}",
                    params={**params, "format": "jsonv2"},
                    headers={"User-Agent": USER_AGENT},
                    timeout=30,
                )
            finally:
                self._last = time.monotonic()
        resp.raise_for_status()
        return resp.json()

    def photon(self, params: Mapping[str, str]) -> Any:
        resp = httpx.get(
            PHOTON_URL, params=dict(params), headers={"User-Agent": USER_AGENT}, timeout=30
        )
        resp.raise_for_status()
        return resp.json()
