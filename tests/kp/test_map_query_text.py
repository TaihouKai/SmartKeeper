"""看地图的结果给 KP 看时：一行一个地物，不重复写字段名，空值不写（省 token）。"""

from __future__ import annotations

from smartkeeper.contracts import MapRow, SpatialQuery, SpatialQueryResult
from smartkeeper.kp.context import _compact_query  # pyright: ignore[reportPrivateUsage]


def test_the_keeper_sees_one_compact_line_per_place() -> None:
    q = SpatialQuery(query_id="c", kind="map", entity="ent_1", kinds=("building",), limit=2)
    rows = (
        MapRow(
            id="bldg_a",
            kind="building",
            name="Tower",
            area=400,
            height=30,
            distance=64,
            bearing="NE",
        ),
        MapRow(
            id="bldg_b",
            kind="building",
            place="Druid Grove",
            type="building=retail",
            area=1600,
            height=12,
            distance=310,
            bearing="S",
        ),
    )
    res = SpatialQueryResult(query_id="c", kind="map", rows=rows, total=7)
    out = _compact_query(
        {"query": q.model_dump(mode="json"), "result": res.model_dump(mode="json")}
    )
    assert isinstance(out, dict)
    result = out["result"]
    assert isinstance(result, dict)
    assert result["rows"] == [
        "bldg_a | Tower | building | 400m² 30m高 | NE 64m",
        "bldg_b | （Druid Grove） | building building=retail | 1600m² 12m高 | S 310m",
    ]
    assert result["more"] == "共 7 个，只列了前 2 个"
    query = out["query"]
    assert isinstance(query, dict) and "radius" not in query and "shape" not in query
    assert query["kinds"] == ["building"]
