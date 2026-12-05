"""技能设置、脚本、常驻加成写成句子：名字换成显示名，局部变量代回去，没有代码。"""

from pydantic import JsonValue

from smartkeeper.rules import RulesService
from tests.fixtures import load_pack

WORDS = {
    "ex.self": "自己",
    "ex.target": "对象",
    "ex.of": "{who}的{what}",
    "ex.this_of": "{what}",
    "ex.c.range": "射程 {x} 米",
    "ex.c.check": "命中：掷{x}检定",
    "ex.c.cooldown": "冷却 {x}",
    "ex.c.cast_time": "施放要 {x}",
    "ex.unit.minutes": "{x} 分钟",
    "ex.fn.seconds": "{x} 秒",
    "ex.s.damage": "对{who}造成 {x} 点伤害",
    "ex.s.add": "{what}增加 {x}",
    "ex.s.if": "如果{c}：",
    "ex.s.minutes": "，持续 {x}",
    "ex.fn.floor": "{x}（向下取整）",
    "ex.b.line": "常驻：{what}变为 {x}",
    "ex.is_not": "{who}不是{what}",
    "ex.list_sep": "、",
    "ex.params": "使用时可以选：{x}",
}


def test_config_script_and_bonus_become_sentences(rules: RulesService) -> None:
    pack = load_pack("single")
    tpl = pack.templates[0]
    hp = next(f for f in tpl.fields if f.name == "hp")
    str_label = next(f for f in tpl.fields if f.name == "str").label or "str"
    entry: JsonValue = {
        "config": "range = 30\ncooldown = range / 3",
        "script": (
            "n = floor(self.str / 10)\n"
            'if target.template != "person":\n'
            "    target.damage(n * 2)\n"
            "with minutes(5):\n"
            "    target.hp += 1"
        ),
        "bonus": "self.str += 1",
    }
    lines = rules.explain(pack, "person", "skills", entry, WORDS)
    text = [(x.depth, x.text) for x in lines]
    assert (0, "射程 30 米") in text
    assert (0, "冷却 10 分钟") in text  # 设置的各项互相引用：代回去，只有数字的先算出来
    damage = next(t for d, t in text if t.startswith("对对象造成"))
    assert "（向下取整）" in damage and "n" not in damage.replace("（向下取整）", "")
    assert any(t.startswith("如果") and "不是" in t for _, t in text)
    assert any(d == 1 for d, t in text if t.startswith("对对象造成"))
    assert (0, f"对象的{hp.label or 'hp'}增加 1，持续 5 分钟") in text
    assert (0, f"常驻：{str_label}变为 {str_label} + 1") in text
    for code in ("self.", "target.", "floor(", "+=", "minutes("):
        assert all(code not in t for _, t in text)


def test_broken_code_is_skipped(rules: RulesService) -> None:
    pack = load_pack("single")
    assert (
        rules.explain(pack, "person", "skills", {"config": "range = (", "script": "x("}, WORDS)
        == []
    )


def test_params_show_their_values_and_fixed_ones_their_names(rules: RulesService) -> None:
    pack = load_pack("single")
    words = {
        **WORDS,
        "ex.param": "{name}（{x}）",
        "ex.choice_sep": "／",
        "ex.range": "{lo}～{hi}",
        "ex.params_kp": "由 KP 按局面定：{x}",
        "ex.c.fixed": "{name}固定为 {x}",
    }
    entry: JsonValue = {
        "config": "power = 1",
        "script": "target.damage(this.boost_kind + this.foe)",
        "params": [
            {"name": "power", "label": "全力", "choices": ["不用=0", "用=1"]},
            {"name": "boost_kind", "label": "加强", "choices": ["弱=1", "强=2"]},
            {"name": "foe", "label": "宿敌", "choices": ["否=0", "是=1"], "by_kp": True},
        ],
    }
    text = [x.text for x in rules.explain(pack, "person", "skills", entry, words)]
    assert "全力固定为 用" in text
    assert "使用时可以选：加强（弱／强）" in text  # 写定了的“全力”不再列出
    assert "由 KP 按局面定：宿敌（否／是）" in text
    assert any("加强 + 宿敌" in t for t in text)


def test_durations_say_their_own_unit(rules: RulesService) -> None:
    pack = load_pack("single")
    entry: JsonValue = {"config": "cast_time = seconds(3)\ncooldown = 10", "script": ""}
    text = [x.text for x in rules.explain(pack, "person", "skills", entry, WORDS)]
    assert "施放要 3 秒" in text
    assert "冷却 10 分钟" in text


MORE = {
    **WORDS,
    "ex.c.reactions": "对方可以用{x}应对",
    "ex.c.reactions_default": "对方可以用{x}应对（规则书默认）",
    "ex.c.reactions_none": "对方不能应对",
    "ex.c.tags": "标签：{x}",
    "ex.tagged": "带「{x}」标签的技能",
    "ex.c.shape_sphere": "范围：半径 {radius} 米",
    "ex.c.escape": "；正中的人以 {v} 米/秒跑出去约要 {x} 秒",
}


def test_reactions_tags_and_the_rulebook_default(rules: RulesService) -> None:
    pack = load_pack("single").model_copy(update={"default_reactions": ("special",)})

    def said(config: str) -> list[str]:
        entry: JsonValue = {"config": config, "script": ""}
        return [x.text for x in rules.explain(pack, "person", "skills", entry, MORE)]

    assert "对方可以用带「special」标签的技能应对（规则书默认）" in said("range = 10")
    assert "对方可以用带「special」标签的技能应对（规则书默认）" in said("reactions = None")
    assert "对方不能应对" in said("reactions = []")
    assert not any("应对" in x for x in said('target = "self"'))  # 只对自己用的：不说应对
    assert "标签：special" in said('tags = ["special"]\ntarget = "self"')
    assert "对方可以用带「special」标签的技能应对" in said('reactions = ["special"]')


def test_area_skills_say_how_long_it_takes_to_run_out(rules: RulesService) -> None:
    pack = load_pack("single").model_copy(update={"escape_speed": 40.0})
    entry: JsonValue = {"config": "shape = sphere(radius=500)", "script": ""}
    text = [x.text for x in rules.explain(pack, "person", "skills", entry, MORE)]
    assert "范围：半径 500 米；正中的人以 40 米/秒跑出去约要 13 秒" in text
    plain = load_pack("single")
    text = [x.text for x in rules.explain(plain, "person", "skills", entry, MORE)]
    assert "范围：半径 500 米" in text  # 规则包没定参考速度：不写
