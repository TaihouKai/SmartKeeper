"""按行政区导入（命令行）：取几个区的边界（Overpass 按行政级别查），数据按小块取（tiles.py），只保留落在这些区里的地物。

uv run python -m smartkeeper.mapdata --areas 港区,渋谷区,新宿区 --within 東京都 --id tokyo3 --name "港区·涩谷区·新宿区"
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from typing import Any, cast

from shapely.geometry import LineString
from shapely.geometry.base import BaseGeometry
from shapely.ops import polygonize, unary_union

from smartkeeper.mapdata.osmhttp import OsmSource


def fetch_boundaries(
    names: Sequence[str], within: str, source: OsmSource, admin_level: int = 7
) -> BaseGeometry:
    """行政区边界的并集（经纬度）。"""
    pattern = "|".join(names)
    query = f"""[out:json][timeout:180];
area["name"="{within}"]["boundary"="administrative"]->.outer;
relation["boundary"="administrative"]["admin_level"="{admin_level}"]["name"~"^({pattern})$"](area.outer);
out geom;"""
    data = source.overpass(query)
    polys: list[BaseGeometry] = []
    found: list[str] = []
    for rel in cast(list[dict[str, Any]], data.get("elements", [])):
        lines = [
            LineString([(p["lon"], p["lat"]) for p in m["geometry"]])
            for m in cast(list[dict[str, Any]], rel.get("members", []))
            if m.get("type") == "way"
            and m.get("role") in ("outer", "")
            and len(m.get("geometry") or []) >= 2
        ]
        parts = list(polygonize(lines))
        if parts:
            polys.append(unary_union(parts))
            found.append(str(cast(dict[str, Any], rel.get("tags", {})).get("name")))
    missing = set(names) - set(found)
    if missing:
        raise RuntimeError(f"boundaries not found: {sorted(missing)}")
    print(f"boundaries: {found}", file=sys.stderr)
    return unary_union(polys)
