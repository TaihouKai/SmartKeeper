"""标签集合：["a", "b"]、in / not in、union、without；常驻加成里 .append / .remove。"""

from __future__ import annotations

import pytest

from smartkeeper.lang import FormulaError, evaluate, parse, parse_bonus


def run(text: str, **names: float | str) -> float | str:
    return evaluate(parse(text), lambda n: names[n.removeprefix("self.")], lambda t, k: 0.0)


def test_tag_lists_membership_and_sets() -> None:
    assert run('["motor", "bike", "car", "car"]') == "bike, car, motor"
    assert run('"car" in ["bike", "car"]') == 1.0
    assert run('"plane" not in self.d', d="bike, car") == 1.0
    assert run('union(d, ["plane"], "boat")', d="car") == "boat, car, plane"
    assert run('without(d, "car")', d="bike, car") == "bike"
    assert run("[]") == ""
    with pytest.raises(FormulaError) as err:
        parse('["a,b"]')
    assert err.value.code == "formula.tag_list"
    with pytest.raises(FormulaError):
        parse("[1, 2]")


def test_bonus_append_and_remove_change_the_tag_set_in_order() -> None:
    lines = parse_bonus(
        'self.can_drive.append("helicopter")\nif riding:\n    self.can_drive.remove("bike")'
    )
    assert [b.target for b in lines] == ["can_drive", "can_drive"]
    value = "bike, car, motor"
    for b in lines:
        assert b.formula is not None
        value = str(run(b.formula, can_drive=value, riding=1))
    assert value == "car, helicopter, motor"
