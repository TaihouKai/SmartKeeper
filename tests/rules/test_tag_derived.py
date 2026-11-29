"""标签集合类的推导值（kind = tags）：公式给一组标签，常驻加成 .append / .remove，引擎读成集合。"""

from __future__ import annotations

from pydantic import JsonValue

from smartkeeper.contracts import DerivedDef, GroupPreset, RulePack
from smartkeeper.rules import RulesService
from tests.fixtures import load_pack

SHEET: dict[str, JsonValue] = {
    "name": "X",
    "fields": {"appearance": "a", "occupation": "doctor", "str": 50, "dex": 60, "per": 40},
}


def pack_with(bonus: str) -> RulePack:
    pack = load_pack("single")
    tpl = pack.templates[0]
    g = next(g for g in tpl.groups if g.name == "skills")
    pilot = GroupPreset.model_validate({"name": "pilot", "fields": {"level": 1}, "bonus": bonus})
    g = g.model_copy(update={"presets": (pilot,)})
    tpl = tpl.model_copy(
        update={
            "groups": tuple(g if x.name == "skills" else x for x in tpl.groups),
            "derived": (
                *tpl.derived,
                DerivedDef(
                    name="can_drive", label="drives", formula='["bike", "car"]', kind="tags"
                ),
            ),
        }
    )
    return pack.model_copy(update={"templates": (tpl, *pack.templates[1:])})


def test_tags_come_from_the_formula_and_the_bonuses() -> None:
    rules = RulesService()
    pack = pack_with('self.can_drive.append("helicopter")\nself.can_drive.remove("bike")')
    assert rules.validate_pack(pack) == []
    assert rules.derived_tags(pack, "person", SHEET, "can_drive") == {"car", "helicopter"}
    shown = {d.name: d for d in rules.derive(pack, "person", SHEET)}
    assert shown["can_drive"].text == "car, helicopter"
    assert shown["can_drive"].modifiers  # 看得出是哪一条加的
    # 公式里用：有没有某个标签
    assert rules.derived_tags(pack, "person", SHEET, "nothing") == frozenset()


def test_a_number_where_tags_are_expected_is_reported() -> None:
    pack = pack_with("self.can_drive = 3")
    codes = {p.code for p in RulesService().validate_pack(pack)}
    assert "formula.tags_result" in codes
