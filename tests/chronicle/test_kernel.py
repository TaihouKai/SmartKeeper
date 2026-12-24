"""在本进程里跑叙事内核：查询、因果回想、谁知道、后果、出错。"""

from __future__ import annotations

from typing import Any, cast

import pytest

from smartkeeper.chronicle import KernelChronicle
from smartkeeper.contracts import ChronicleError

K = KernelChronicle()
WORLD: dict[str, Any] = {
    "predicates": [{"id": "condition", "value_type": "string"}],
    "entities": [
        {"id": "a", "name": "甲", "kind": "person"},
        {"id": "b", "name": "乙", "kind": "person"},
        {"id": "w", "name": "井", "kind": "place"},
    ],
}
LEDGER: list[dict[str, Any]] = [
    {
        "type": "event",
        "at": 10,
        "id": "poison",
        "title": "甲往井里投毒",
        "actors": ["a"],
        "places": ["w"],
        "knownTo": [],
        "changes": [{"entity": "w", "predicate": "condition", "set": "水里有毒"}],
    },
    {
        "type": "consequence",
        "at": 10,
        "id": "c1",
        "what": "喝了井水的人会毒发",
        "because": ["poison"],
        "to": ["w"],
        "comes": 60,
    },
]


def test_the_api_version_is_known() -> None:
    assert K.api_version.startswith("0.22")


def test_a_fact_carries_the_event_that_made_it() -> None:
    fact = cast(dict[str, Any], K.call("query.fact", WORLD, LEDGER, ["w", "condition"]))
    assert fact["value"] == "水里有毒" and fact["event"] == "poison"


def test_who_knows_filters_recall() -> None:
    everyone = cast(list[dict[str, Any]], K.call("query.recall", WORLD, LEDGER, [{"about": ["w"]}]))
    assert [x["id"] for x in everyone] == ["poison"]
    assert K.call("query.recall", WORLD, LEDGER, [{"about": ["w"], "viewer": "b"}]) == []


def test_consequences_come_when_due() -> None:
    assert K.call("query.due", WORLD, LEDGER, [{"to": ["w"], "at": 30}]) == []
    due = cast(list[dict[str, Any]], K.call("query.due", WORLD, LEDGER, [{"to": ["w"], "at": 60}]))
    assert [x["id"] for x in due] == ["c1"]


def test_bad_input_is_an_error() -> None:
    with pytest.raises(ChronicleError) as e:
        K.call("query.fact", WORLD, LEDGER, ["nobody", "condition"])
    assert e.value.code == "invalid_input"
    with pytest.raises(ChronicleError):
        K.call("query.nothing", WORLD, LEDGER, [])
