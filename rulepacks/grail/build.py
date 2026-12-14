"""圣杯战争规则包：以本人的规则书 v2026 为参考，按型月的设定和玩法写成引擎的规则包。

    uv run python rulepacks/grail/build.py      # 写出 rulepacks/grail/pack.json（导入格式）并校验

原则：跑团沙盒，不求平衡，RP、合理、简单优先；规则书只作参考。引擎能执行的都在这里，交给 KP 的写在 RULES_TEXT。

型月里决定玩法的几件事，这里都落到了规则上：
- 御主和英灵一组：御主是弱点（死了英灵就开始消散），英灵靠御主的魔力存在；
- 令咒：三划，绝对命令、空间转移、魔力灌注、自害；
- 情报：陌生人的一切要从蛛丝马迹里拼出来。御主看见英灵就知道它的职阶和参数（“看见就知道”）；
  宝具平时用不暴露名字，解放真名时喊出来，看见的人知道宝具的名字和英灵的真名；其余的线索由 KP 判定、一点一点给；
- 神秘：普通的攻击伤不到英灵，只有魔术、礼装、英灵和宝具的攻击才行；灵体化时人的物理攻击碰不到（英灵的攻击照样打得到）；
- 宝具是“装备”：一件宝具有等级、类型和常驻效果，下面挂几种用法（平时当武器用、开关、解放真名的光炮、结界、召唤……），
  不能写成规则的效果写成说明，由 KP 裁定；
- 职阶技能按职阶出现，等级建角时自己填；魔术师有工房，Caster 有阵地，在里面回魔快；
- 使魔、傀儡兵、宝具召唤的军势是召唤物，由玩家控制，共享感知；
- 感知分视觉和气息：人和英灵都用眼睛看（墙挡得住，灵体化和光学隐身看不见），英灵之间另外互相感得到气息
  （墙挡不住，只感得到英灵，气息遮蔽藏得住）；飞行靠技能给，高度上限按技能等级查表。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from textwrap import dedent
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(__file__).with_name("pack.json")

CLASSES = ["Saber", "Archer", "Lancer", "Rider", "Caster", "Assassin", "Berserker"]
RANKS = ["E=1", "D=2", "C=3", "B=4", "A=5", "EX=10"]
PLUS = ["无=0", "+=1", "++=2", "+++=3"]
LEVELS = '["失败", "成功", "困难成功", "极难成功"]'
BACKGROUNDS = ["普通人", "魔术师", "人造人", "魔术使", "代行者", "其他"]

# 三档：>10 成功、>15 困难成功、>20 极难成功（难度加在需要的点数上；打使魔再难 5）；
# 人类（御主）和英灵、召唤的军势对抗时再难 5；英灵和召唤的军势对人类至少困难成功
_SUPER = '(opponent.template == "servant" or opponent.template == "squad")'
_R = (
    '(roll - difficulty - (5 if opponent.template == "familiar" else 0)'
    f' - (5 if self.template == "master" and {_SUPER} else 0))'
)
TIERS = (
    "level = max(\n"
    f"    0 if {_R} <= 10 else 1 if {_R} <= 15 else 2 if {_R} <= 20 else 3,\n"
    '    2 if (self.template == "servant" or self.template == "squad") '
    'and opponent.template == "master" else 0,\n'
    ")"
)


def code(text: str) -> str:
    return dedent(text).strip("\n")


_VERB_FIELD = re.compile(r"\b(self|target|master|servant)\.(add|sub|set|modify)\((\w+)\b")
_QUOTED = re.compile(r'("(?:[^"\\]|\\.)*")')


def prefixed(text: str, names: set[str]) -> str:
    """角色卡上的名字统一写成 self.<名字>（动作改的那个值写接收者的前缀），玩家看到、照着写的代码都是一个样子。
    引号里的文字、# 后面的注释、函数名、关键字参数（summon 的 per=...）不动。"""
    if not text.strip() or not names:
        return text
    word = re.compile(
        rf"(?<![\w.])({'|'.join(sorted(names, key=len, reverse=True))})\b(?!\s*\()(?!\s*=(?!=))"
    )
    lines: list[str] = []
    for line in text.split("\n"):
        parts = _QUOTED.split(line)
        for i in range(0, len(parts), 2):  # 偶数段在引号外
            body, hash_, comment = parts[i].partition("#")
            body = _VERB_FIELD.sub(r"\1.\2(\1.\3", body)
            body = word.sub(r"self.\1", body)
            parts[i] = body + hash_ + comment
            if hash_:  # 注释之后的都不动
                parts[i + 1 :] = ["".join(parts[i + 1 :])] if i + 1 < len(parts) else []
                break
        lines.append("".join(parts))
    return "\n".join(lines)


def prefix_pack(pack: dict[str, Any]) -> None:
    """规则包里玩家能查看、照着写的代码（各分组的固定条目、它们的用途、用途模板）统一写前缀。"""
    for tpl in pack["templates"]:
        names = {f["name"] for f in tpl["fields"]} | {d["name"] for d in tpl.get("derived", [])}
        for g in tpl.get("groups", []):
            rows = [*g.get("presets", []), *g.get("use_templates", [])]
            rows += [u for p in g.get("presets", []) for u in p.get("uses", [])]
            for row in rows:
                for key in ("config", "script", "bonus"):
                    if key in row:
                        row[key] = prefixed(row.get(key, ""), names)


def check(name: str, label: str, dice: str) -> dict[str, Any]:
    return {"name": name, "config": f'label = "{label}"\ndice = {dice}\n{TIERS}\nlevels = {LEVELS}'}


def field(name: str, label: str, kind: str, cls: str = "player", **kw: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "name": name,
        "label": label,
        "description": kw.pop("description", ""),
        "kind": kind,
        "cls": cls,
        "required": kw.pop("required", True),
        "hidden": kw.pop("hidden", False),
        "choices": kw.pop("choices", []),
        "vital": kw.pop("vital", False),
    }
    out.update(kw)
    return out


# 交通工具（城市里的常识值）：速度米/分钟，飞行高度米，载人数不含驾驶者。会开的条件是种类在 can_drive 里
def vehicle(
    kind: str, label: str, desc: str, speed: str, seats: str, fly: str = "0", fly_speed: str = ""
) -> dict[str, Any]:
    return {
        "kind": kind,
        "label": label,
        "description": desc,
        "speed": speed,
        "fly_altitude": fly,
        "fly_speed": fly_speed,
        "seats": seats,
        "drive": f'"{kind}" in can_drive',
        "intrinsic": "",
    }


VEHICLES = [
    vehicle("bike", "自行车", "城市里骑行，约 15 公里/小时，不能带人。", "250", "0"),
    vehicle("motor", "摩托车", "约 54 公里/小时（市区），后座带 1 人。", "900", "1"),
    vehicle("car", "汽车", "约 48 公里/小时（市区路况），带 4 人。", "800", "4"),
    vehicle(
        "helicopter",
        "直升机",
        "能垂直起降；巡航约 240 公里/小时，最高飞 1500 米，带 5 人。在地上只能慢慢挪。",
        "100",
        "5",
        fly="1500",
        fly_speed="4000",
    ),
    vehicle(
        "plane",
        "飞机",
        "小型飞机：巡航约 360 公里/小时，最高飞 3000 米，带 5 人。在地上只能滑行。",
        "300",
        "5",
        fly="3000",
        fly_speed="6000",
    ),
]
# 英灵自带的坐骑：骑着（riding）就是在开它；速度、飞行高度就是英灵自己的（骑乘技能已经算进去了），
# 默认带 1 人，在骑乘技能的常驻加成里改 self.mount_seats
MOUNT = {
    "kind": "mount",
    "label": "坐骑",
    "description": "英灵自己的坐骑（骑乘技能）：速度和飞行高度就是英灵骑着时的；默认带 1 人，骑乘技能里可以改。",
    "speed": "move_speed",
    "fly_altitude": "fly_altitude",
    "fly_speed": "fly_speed",
    "seats": "mount_seats",
    "drive": "",
    "intrinsic": "riding",
}
# 驾驶能力的标签：普通交通工具的种类（自带的坐骑不算，不用会开）
VEHICLE_KINDS = [v["kind"] for v in VEHICLES]
ALL_VEHICLES = "[" + ", ".join(f'"{k}"' for k in VEHICLE_KINDS) + "]"


def derived(name: str, label: str, formula: str, unit: str | None = None) -> dict[str, Any]:
    return {"name": name, "label": label, "formula": formula, "unit": unit, "hidden": False}


# 持续伤害（DOT）、持续吸魔：平时是 0，技能限时调高，例如
#     with minutes(10):
#         target.hp_drain += 2
# 是 10 分钟里每分钟掉 2 点生命
DRAIN = [
    {**derived("hp_drain", "每分钟流失生命", "0"), "hidden": True},
    {**derived("mp_drain", "每分钟流失魔力", "0"), "hidden": True},
    # 禁止自然恢复 / 禁止治疗：平时是 0，大于 0 时生效，例如诅咒期间
    #     with minutes(60):
    #         target.hp_regen_blocked += 1    # 不再自然回血（治疗照样有效）
    #         target.hp_heal_blocked += 1     # 治疗、补充都加不上去（自然回血照样有）
    {**derived("hp_regen_blocked", "禁止自然回复生命", "0"), "hidden": True},
    {**derived("mp_regen_blocked", "禁止自然回复魔力", "0"), "hidden": True},
    {**derived("hp_heal_blocked", "禁止治疗生命", "0"), "hidden": True},
    {**derived("mp_heal_blocked", "禁止补充魔力", "0"), "hidden": True},
]
HP_HEAL_BLOCKED = "hp_heal_blocked > 0"
MP_HEAL_BLOCKED = "mp_heal_blocked > 0"

# 伤害倍数：平时是 1，所有攻击技能的伤害都乘上它。常驻加成改它就是“近战伤害一直 ×2”，例如
#     self.melee_mult *= 2
MULTS = [
    derived("melee_mult", "近战伤害倍数", "1"),
    derived("ranged_mult", "远程伤害倍数", "1"),
    derived("magic_mult", "魔术伤害倍数", "1"),
]


def use(name: str, desc: str, config: str = "", script: str = "", **kw: Any) -> dict[str, Any]:
    return {"name": name, "description": desc, "config": code(config), "script": code(script), **kw}


def param(name: str, label: str, desc: str, groups: list[str], **kw: Any) -> dict[str, Any]:
    """规则包的默认参数：适用于 groups 里这些分组的每个条目。"""
    return {"name": name, "label": label, "description": desc, "groups": groups, **kw}


def preset(
    name: str, pid: str, desc: str, config: str = "", script: str = "", **kw: Any
) -> dict[str, Any]:
    return {
        "name": name,
        "id": pid,
        "description": desc,
        "fields": kw.pop("fields", {}),
        "effects": kw.pop("effects", []),
        "bonus": code(kw.pop("bonus", "")),
        "config": code(config),
        "script": code(script),
        "when": kw.pop("when", ""),
        "uses": kw.pop("uses", []),
        "params": kw.pop("params", []),
        "kp_part": kw.pop("kp_part", ""),
        "aliases": kw.pop("aliases", []),
        "setting": kw.pop("setting", []),
    }


# 分组给建角的玩家看的说明（[[标题]] 引用规则书的一节）
GROUP_DESC = {
    "magic": "普通人以外的出身都会下面这些魔术；出身特有的魔术（炼金术、教会的秘迹……）自己加在下面。[[御主的魔术]]",
    "master_action": "[[令咒]] [[据点]]",
    "klass_skill": "按职阶自动获得，等级自己填。[[职阶技能]]",
    "personal_skill": "英灵本人的技能，自己设计；写不成规则的只写说明，由 KP 裁定。[[保有技能]]",
    "servant_magic": "生前会魔术的英灵（不限职阶：卢恩、投影、咒术……）把自己的魔术写在这里，由 KP 按传说审核；"
    "这里的伤害都是魔力伤害，会被对魔力减免。Caster 另外自动会下面这些。[[英灵魔术]]",
    "noble_phantasm": "[[宝具]] [[宝具伤害]]",
}


def group(name: str, label: str, presets: list[dict[str, Any]], **kw: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "name": name,
        "label": label,
        "description": kw.pop("description", GROUP_DESC.get(name, "")),
        "fields": kw.pop("fields", []),
        "presets": presets,
        "min_count": 0,
        "max_count": kw.pop("max_count", 0),
        "effects": kw.pop("effects", True),
        "shapes": {"allowed": kw.pop("shapes", [])},
        "hidden": kw.pop("hidden", False),
        "placements": kw.pop("placements", False),
        "timing": kw.pop("timing", True),
        "reactions": kw.pop("reactions", False),
        "damage_kind": kw.pop("damage_kind", ""),
        "use_templates": kw.pop("use_templates", []),
    }
    out.update(kw)
    return out


def table(name: str, rows: list[tuple[Any, float]], kind: str = "exact") -> dict[str, Any]:
    return {"name": name, "kind": kind, "rows": [list(r) for r in rows]}


def by_class(values: list[float]) -> list[tuple[Any, float]]:
    return list(zip(CLASSES, values, strict=True))


def by_rank(values: list[float]) -> list[tuple[Any, float]]:
    """E~A、EX 的表。按范围查：被“+”或狂化抬高到两档之间的等级取低的那一档。"""
    return list(zip([1, 2, 3, 4, 5, 10], values, strict=True))


def is_class(*names: str) -> str:
    return " or ".join(f'klass == "{n}"' for n in names)


# ======================= 通用动作 =======================
# 跑团里谁都能做的动作：行动栏里直接点。只掷检定、不写脚本的，结果由 KP 按检定等级裁定。


def common_actions(servant: bool) -> dict[str, Any]:
    acts = [
        preset(
            "侦查",
            "scout",
            "仔细观察周围：发现藏起来的人、异常的痕迹、不对劲的地方。检定等级越高看到的越多。",
            """
            target = "none"
            check = "scout"
            cast_time = 1
            """,
        ),
        preset(
            "聆听",
            "listen",
            "竖起耳朵听一分钟周围的动静（谈话的内容、脚步、远处的打斗、车声），隔着墙也行："
            "成功听得清听力范围 × 2 米以内的声音，困难成功 × 3，极难成功 × 4；失败只听得到平时的听力范围以内的。"
            "范围外的只知道“那个方向有动静”。",
            """
            target = "none"
            check = "scout"
            cast_time = 1
            """,
        ),
        preset(
            "搜索",
            "search_area",
            "仔细搜查所在的房间或一小片地方：藏起来的东西、机关、线索。",
            """
            target = "none"
            check = "scout"
            cast_time = 5
            """,
        ),
        preset(
            "潜行",
            "sneak",
            "放轻动作、藏住身形，不让别人察觉（和移动一起用就是悄悄过去）。检定等级越高越难被发现。",
            """
            target = "self"
            check = "agility"
            """,
        ),
        preset(
            "追踪",
            "track",
            "跟上一个看得见的人或顺着痕迹追下去，不被对方甩掉、也不被发现。",
            """
            target = "single"
            visible = True
            check = "scout"
            cast_time = 1
            """,
        ),
        preset(
            "交涉",
            "persuade",
            "说服、讨价还价、套话：让对方按你说的做或者说出你想知道的。对方的立场和你开的条件由 KP 一起考虑。",
            """
            target = "single"
            visible = True
            range = 10
            check = "social"
            cast_time = 1
            """,
        ),
        preset(
            "威吓",
            "intimidate",
            "用气势或威胁压住对方，让他退缩、屈服或者说实话。",
            """
            target = "single"
            visible = True
            range = 10
            check = "social"
            noise = 20
            """,
        ),
        preset(
            "欺瞒",
            "deceive",
            "撒谎、伪装、演戏，让对方相信不是真的事。",
            """
            target = "single"
            visible = True
            range = 10
            check = "social"
            """,
        ),
        preset(
            "攀爬 / 跳跃",
            "athletics",
            "爬墙、翻越、跳过缝隙、从高处跳下。",
            """
            target = "none"
            check = best("strength", "agility")
            """,
        ),
    ]
    if not servant:
        acts += [
            preset(
                "急救",
                "first_aid",
                "给伤者止血包扎，稳住伤势（不是魔术治疗）。检定等级越高处理得越好，具体恢复多少由 KP 裁定。",
                """
                target = "single"
                range = 2
                check = "intelligence"
                cast_time = 5
                """,
            ),
            preset(
                "查资料",
                "research",
                "查书、上网、翻档案、打听：找某个人、地方或传说的资料。",
                """
                target = "none"
                check = "intelligence"
                cast_time = 30
                """,
            ),
        ]
    return group("common_action", "通用动作", acts, hidden=True, effects=False)


# ======================= 共用的战斗动作 =======================

MELEE_CONFIG = """
    target = "single"
    range = 3                              # 近战：3 米内
    visible = True
    noise = 30
    requires = {requires}
    check = best("strength", "agility")    # 力量（筋力）和敏捷都掷，取等级高的
    reactions = ["counter", "dodge", "特殊应对"]   # 对方可以反击、闪避，或用带“特殊应对”标签的技能
    hit = level >= 1 and level >= opp_level   # 平手算打中（被反击时只造成一半伤害；闪避平手算闪开，由闪避作废）
"""

DODGE = preset(
    "闪避",
    "dodge",
    "被攻击时躲开：敏捷检定，等级不低于对方就闪开（平手算闪开）。",
    """
    target = "self"
    check = "agility"
    reaction_only = True
    """,
    """
    if reacting and level >= 1 and level >= opp_level:
        self.negate()
    """,
)


def counter(damage: str) -> dict[str, Any]:
    return preset(
        "反击",
        "counter",
        "被近战攻击时迎击：力量（筋力）检定，等级高过对方就挡下这次攻击，并反过来打中对方；平手时对方打中、只造成一半伤害。",
        """
        target = "self"
        check = "strength"
        reaction_only = True
        """,
        f"""
        if reacting and level >= 1 and level > opp_level:
            self.negate()
            target.damage(({damage}) * self.melee_mult)
        """,
    )


def defense_group(dmg: str) -> dict[str, Any]:
    return group("defense", "应对", [counter(dmg), DODGE], reactions=True, effects=False)


KP_USE = use(
    "特殊效果",
    "（任意规则）把这个用法的效果写清楚，由 KP 读了以后裁定：引擎只记下“用了”，消耗和冷却照写在设置里的算。",
)
PLUS_COL = field(
    "plus",
    "＋",
    "number",
    choices=PLUS,
    required=False,
    initial="0",
    description="每天一次让效果 ×(1 + 0.5 × 个数)，由幸运决定成不成功。[[＋]]",
)

# ======================= 御主 =======================

MASTER_MELEE_DMG = "(dice(1, str) if str > 0 else 0) + (dice(1, weapon_db) if weapon_db > 0 else 0)"
NOT_MUGGLE = 'background != "普通人"'
HOMUNCULUS = 'background == "人造人"'
# 属性范围：一般 -2～5；普通人（补偿点数）和人造人（牺牲身体）放宽到 -4～6；人造人的力量、敏捷、体质最多 1
WIDE = f'background == "普通人" or {HOMUNCULUS}'
ATTR_MIN = f"-4 if {WIDE} else -2"
ATTR_MAX = f"6 if {WIDE} else 5"
BODY_MAX = f"1 if {HOMUNCULUS} else {ATTR_MAX}"
MASTER_ATTRS = ["str", "agi", "con", "int", "per", "cha"]
MASTER_BUDGETS = [
    {
        "name": "attr_points",
        "label": "属性点",
        "description": "六项属性合计：10 点自由属性点，降到 0 以下的退回点数；普通人多 3 点，人造人多 1 点。[[属性点]]",
        "fields": MASTER_ATTRS,
        "total": f"10 + 3 * muggle + (1 if {HOMUNCULUS} else 0)",
    },
    {
        "name": "homunculus_body",
        "label": "人造人的身体",
        "description": "人造人的力量、敏捷、体质合计要牺牲 5 点以上（合计不大于 -5）。[[出身]]",
        "fields": ["str", "agi", "con"],
        "total": "-5",
        "when": HOMUNCULUS,
    },
]


def command_spell(name: str, pid: str, desc: str, script: str) -> dict[str, Any]:
    return preset(
        f"令咒：{name}",
        pid,
        desc + " 用一次消去一划令咒。",
        """
        target = "none"
        requires = command_spells >= 1
        noise = 5
        """,
        script + "\nself.command_spells -= 1",
    )


COMMAND_SPELLS = [
    command_spell(
        "绝对命令",
        "cs_order",
        "对自己的英灵下一道必须服从的命令（越具体越有效）；也可以让英灵做到平时做不到的一件事。效果由 KP 裁定。",
        "",
    ),
    command_spell(
        "空间转移", "cs_recall", "无视距离，把自己的英灵瞬间召到身边。", "servant.teleport(self)"
    ),
    command_spell(
        "魔力灌注",
        "cs_mana",
        "把令咒里的魔力灌给英灵：英灵的魔力补满。",
        "servant.mp += servant.mp_max",
    ),
    command_spell("自害", "cs_suicide", "命令自己的英灵自尽。", "servant.hp = 0"),
]

MASTER = {
    "name": "master",
    "label": "御主",
    "description": "你的御主：先想好出身和来历，再分配属性点。[[出身]] [[属性点]]",
    "appearance_field": "appearance",
    "fields": [
        field("appearance", "外观", "text", description="角色的外观"),
        field(
            "background",
            "出身",
            "text",
            choices=BACKGROUNDS,
            description="决定你会不会魔术、魔力有多少。[[出身]]",
        ),
        field(
            "story",
            "来历",
            "text",
            required=False,
            description="你是谁、从哪来、为什么卷进这场战争、手里的圣遗物是什么来历。"
            "只有你和 KP 看得到；开场时 KP 按这里安排你的起点和线索",
        ),
        field(
            "hp",
            "生命值",
            "resource",
            "runtime",
            status=True,
            min="0",
            max="hp_max",
            initial="hp_max",
            # 自然回血：体质再低也只是不回血，不会倒扣
            per_minute="(0 if hp_regen_blocked > 0 else max(0, 0.1 + con / 20)) - hp_drain",
            gain_blocked=HP_HEAL_BLOCKED,
            vital=True,
            description="生命值",
        ),
        field(
            "mp",
            "魔力值",
            "resource",
            "runtime",
            status=True,
            min="0",
            max="mp_max",
            initial="mp_max",
            # 在自己的据点（魔术工房）里休息时回复得快
            per_minute='(0 if mp_regen_blocked > 0 else (0.1 + ap / 20) * (3 if inside("据点") else 1)) - mp_drain',
            gain_blocked=MP_HEAL_BLOCKED,
            description="魔力值。在自己的据点里回复速度是平时的 3 倍",
        ),
        field(
            "shield",
            "护盾值",
            "resource",
            "runtime",
            min="0",
            initial="0",
            description="护盾值",
            status=True,
        ),
        field(
            "command_spells",
            "令咒",
            "number",
            "runtime",
            status=True,
            min="0",
            max="3",
            initial="3",
            description="剩下几划令咒",
        ),
        field(
            "str",
            "力量",
            "number",
            min=ATTR_MIN,
            max=BODY_MAX,
            description="运动能力、近战格斗能力、力气",
        ),
        field(
            "agi",
            "敏捷",
            "number",
            min=ATTR_MIN,
            max=BODY_MAX,
            description="身体灵活性、回避攻击的能力、远程射击能力、隐藏技巧、小技巧等",
        ),
        field(
            "con",
            "体质",
            "number",
            min=ATTR_MIN,
            max=BODY_MAX,
            description="身体健康程度、直接关系HP和对毒素等的耐受能力",
        ),
        field(
            "int",
            "智力",
            "number",
            min=ATTR_MIN,
            max=ATTR_MAX,
            description="记忆力、推理分析能力、魔力（符文、魔法道具等有明确技法传承的魔术）",
        ),
        field(
            "per",
            "感知",
            "number",
            min=ATTR_MIN,
            max=ATTR_MAX,
            description="感官的敏锐度、对幻术的耐受能力、魔力（借助自然地脉或神灵力量的魔术）",
        ),
        field(
            "cha",
            "魅力",
            "number",
            min=ATTR_MIN,
            max=ATTR_MAX,
            description="影响他人的能力、魔力（血缘性魔术、各种超能力）",
        ),
        field(
            "mp_mult",
            "魔力倍数",
            "number",
            # 范围随出身：魔术师 3~4、人造人 20~30、魔术使 2~3；代行者和其他由 KP 审核（1~30）
            min='lookup(mp_mult_min, background) if background != "" else 1',
            max='lookup(mp_mult_max, background) if background != "" else 30',
            required=False,
            initial='lookup(mp_mult_min, background) if background != "" else 1',
            description="魔力回路的多少，范围随出身（不填按出身的下限算，由 KP 审核）。[[出身]]",
        ),
        field(
            "weapon_db",
            "武器伤害骰",
            "number",
            min="0",
            max="12",
            description="近战时拿武器（或礼装）砸人、砍人的物理伤害：伤害骰面数（1d 几），空手填 0。不是越高越好。"
            "礼装的特殊能力（扇出风刃、展开结界……）不算在这里，写在“魔术”里。[[武器]]",
        ),
        field(
            "weapon_mystic",
            "武器是魔术礼装",
            "boolean",
            required=False,
            description="勾了以后近战这一下带神秘：伤得到英灵（灵体化的也碰得到），不被对魔力减免。"
            "普通的武器伤不到英灵；魔术礼装、附了魔的武器、黑键可以（由 KP 审核）。[[神秘]]",
        ),
        field("silenced", "沉默", "boolean", "runtime", initial="False", hidden=True),
        # 光学隐身：技能脚本开关它（例如 self.optical_camo = 1）；开着时别人看不见你（只挡视觉）
        field("optical_camo", "光学隐身", "boolean", "runtime", initial="False", hidden=True),
    ],
    "budgets": MASTER_BUDGETS,
    "derived": [
        # 人类没有气息感知，也没有英灵的气息；有特殊技能的自己复写公式。[[感知]]
        derived("sight_radius", "视觉半径", "50 + per * 10", "m"),
        derived("walk_slope", "能走的坡度", "45", "°"),
        derived("step_height", "能迈过的坎", "0.5", "m"),
        derived("concealment", "匿踪系数", "1"),
        derived("presence_radius", "气息感知半径", "0", "m"),
        derived("presence", "气息", "0"),
        derived("invisible", "隐形", "1 if optical_camo else 0"),
        derived("fly_altitude", "飞行高度上限", "0", "m"),
        derived("move_speed", "移动速度", "80 + agi * 10", "m/min"),
        # 普通人都会骑自行车、摩托车，开汽车；会别的（直升机……）在技能的常驻加成里 self.can_drive.append("helicopter")
        {**derived("can_drive", "会驾驶", '["bike", "motor", "car"]'), "kind": "tags"},
        derived("fly_multiplier", "飞行速度系数", "1"),
        derived("fly_speed", "飞行速度", "fly_multiplier * move_speed", "m/min"),
        derived("hear_multiplier", "听力系数", "1"),
        derived("hear_distance", "听力范围", "(10 + per * 4) * hear_multiplier", "m"),
        # 内部开关：出身是普通人时是 1（公式里判断用），不给玩家看
        {**derived("muggle", "普通人", f"0 if {NOT_MUGGLE} else 1"), "hidden": True},
        derived("hp_max", "生命值上限", "30 + con * 4"),
        *DRAIN,
        *MULTS,
        derived(
            "mp_max", "魔力值上限", "0 if muggle else (10 + (max(int, per) + cha) * 2) * mp_mult"
        ),
        derived("ap", "魔术能力", "0 if muggle else max(int, per, cha)"),
    ],
    "damage_taken": "",
    "stealth": "",
    "search": "1d20 + per",
    "on_death": code(
        """
        # 御主死了：英灵断了魔力供给，开始消散（有单独行动的按天数，否则 1d(幸运) 小时）
        if not servant.masterless:
            servant.masterless = 1
            servant.remaining = servant.independent_minutes if servant.independent_minutes > 0 else dice(1, servant.luk) * 60
        # 被英灵杀死的人：凶手回魔力，杀得越多收益越少
        if target.template == "servant":
            target.mp += lookup(kill_mp, target.kills)
            target.kills += 1
        """
    ),
    "groups": [
        common_actions(False),
        group(
            "magic",
            "魔术",
            [
                preset(
                    "攻击魔术",
                    "attack_magic",
                    "对 100 米内看得见的一个目标，每投入满 5 点魔力打出一颗 1d(4 + 魔术能力) 的魔力伤害；对方可以闪避。",
                    """
                    target = "single"
                    range = 100
                    visible = True
                    requires = not silenced
                    noise = range
                    check = "magecraft"
                    difficulty = floor(distance / 500)    # 远程：每 500 米难度加 1
                    reactions = ["dodge", "特殊应对"]
                    """,
                    """
                    # 5MP = 1d(4+魔术能力) 伤害；每满 5MP 多一颗
                    target.damage(dice(max(1, floor(this.mp_spent / 5)), 4 + self.ap) * self.magic_mult)
                    """,
                    when=NOT_MUGGLE,
                ),
                preset(
                    "治疗魔术",
                    "heal_magic",
                    "恢复 100 米内看得见的一个单位的生命值：每 1 点魔力恢复 2 + 魔术能力 ÷ 2 点。",
                    """
                    target = "single"
                    range = 100
                    visible = True
                    requires = not silenced
                    noise = range / 10
                    """,
                    """
                    # 每 1MP 回复 2 + 魔术能力/2 点生命值
                    target.hp += (2 + floor(self.ap / 2)) * this.mp_spent
                    """,
                    when=NOT_MUGGLE,
                ),
                preset(
                    "防护魔术",
                    "shield_magic",
                    "给 100 米内看得见的一个单位加护盾：每 1 点魔力 5 + 魔术能力 ÷ 2 点，持续的分钟数等于投入的魔力。",
                    """
                    target = "single"
                    range = 100
                    visible = True
                    requires = not silenced
                    noise = range / 10
                    """,
                    """
                    # 每 1MP 加 5 + 魔术能力/2 点护盾，护盾持续的分钟数等于投入的 MP
                    with minutes(this.mp_spent):
                        target.shield += (5 + floor(self.ap / 2)) * this.mp_spent
                    """,
                    when=NOT_MUGGLE,
                ),
                preset(
                    "警戒结界",
                    "alert_field",
                    "在脚下布置看不见的结界：投入 X 点魔力，半径 (50 + 魔术能力) × X ÷ 4 米，持续 10 × X 分钟；"
                    "布下时已经在结界里的人和之后闯入的人，你都会知道。",
                    """
                    target = "none"
                    range = 1
                    visible = False
                    requires = not silenced
                    placement = placement(radius=(50 + ap) * this.mp_spent / 4, perceive=0, duration=this.mp_spent * 10, notify=True, present=True)
                    """,
                    when=NOT_MUGGLE,
                ),
                preset(
                    "补魔魔术",
                    "mp_regen_magic",
                    "把自己的魔力分给 10 米内看得见的一个单位：每 1 点魔力，英灵恢复 2 点，其他人恢复 1 点。没有动静。",
                    """
                    target = "single"
                    range = 10
                    visible = True
                    requires = not silenced
                    """,
                    """
                    if target.template == "servant":
                        target.mp += 2 * this.mp_spent
                    else:
                        target.mp += this.mp_spent
                    """,
                    when=NOT_MUGGLE,
                ),
                preset(
                    "暗示",
                    "suggestion",
                    "对一个普通人下达命令。危险或复杂的命令由 KP 判定是否执行；检定失败时对方不受影响。",
                    """
                    target = "single"
                    range = 10
                    visible = True
                    requires = not silenced and target.template == "master" and target.muggle
                    check = "charisma"
                    """,
                    when=NOT_MUGGLE,
                ),
                preset(
                    "使魔",
                    "summon_familiar",
                    "放出小型使魔（鸟、猫、虫……）：每只 1MP，最多 3 + 魔术能力 只，存在一天。使魔和你共享知觉，只有 1 点生命值，攻击它的难度 +5。",
                    """
                    target = "none"
                    requires = not silenced and this.mp_spent <= 3 + ap
                    cast_time = 1
                    """,
                    'self.summon(familiar, this.mp_spent, 1440, appearance="一只不起眼的小动物", flight=60, per=ap)',
                    when=NOT_MUGGLE,
                ),
                preset(
                    "强化",
                    "reinforcement",
                    "（任意规则）强化一件物品或自己的身体：变得更坚固、更锋利、更快。效果按投入的魔力由 KP 裁定。",
                    when=NOT_MUGGLE,
                ),
            ],
            damage_kind="magic",
            placements=True,
            max_count=None,
            reactions=True,  # 带“特殊应对”之类标签的技能能拿来应对攻击（瞬发的才行）
        ),
        group(
            "master_action",
            "御主行动",
            [
                *COMMAND_SPELLS,
                preset(
                    "近战攻击",
                    "master_melee",
                    "徒手或用武器近身攻击。普通的武器伤不到英灵，魔术礼装可以。",
                    MELEE_CONFIG.format(requires="None"),
                    f"""
                    # 平手（被反击时）只造成一半伤害
                    half = opposed and level == opp_level
                    target.damage(({MASTER_MELEE_DMG}) * self.melee_mult / (2 if half else 1), "mystic" if weapon_mystic else "mundane")
                    """,
                ),
                preset(
                    "设立据点",
                    "base",
                    "把自己所在的这栋建筑设为据点（魔术师叫它工房）：有人闯入时你会知道，在里面休息时魔力回复是平时的 3 倍。",
                    """
                    target = "none"
                    cast_time = 60
                    placement = placement(building=True, perceive=0.3, notify=True)
                    """,
                ),
                preset(
                    "补魔",
                    "mp_regen",
                    "普通人可以通过身体层面的亲密接触恢复英灵一半的魔力（请铺垫好坚实的剧情基础）",
                    """
                    target = "single"
                    range = 1
                    visible = True
                    cast_time = 120
                    cooldown = 1440
                    """,
                    """
                    # 每天一次，花 2 小时，恢复对方魔力上限的一半
                    target.mp += target.mp_max * 0.5
                    """,
                    when=f"not ({NOT_MUGGLE})",
                ),
                preset(
                    "缔结契约",
                    "contract",
                    "和失去御主的英灵缔结契约（要有令咒）：英灵停止消散，成为你的英灵。",
                    """
                    target = "single"
                    range = 10
                    visible = True
                    requires = target.template == "servant" and target.masterless and command_spells >= 1
                    cast_time = 1
                    """,
                    """
                    target.masterless = 0
                    target.remaining = 1
                    """,
                ),
            ],
            placements=True,
            damage_kind="mundane",
        ),
        defense_group(MASTER_MELEE_DMG),
    ],
}

# ======================= 英灵 =======================

SERVANT_MELEE_DMG = 'dice(agi if klass == "Assassin" else str, lookup(class_melee, klass))'
# 日常耗魔（每天，按分钟扣）：基础 2；EX/A/B 级的技能各 4/2/1；开着的宝具各 1；狂战士再加狂化等级
_SKILLS = ("klass_skill", "personal_skill")
UPKEEP = (
    "(2"
    + "".join(
        f" + 4 * count({g}.level, 10) + 2 * count({g}.level, 5) + count({g}.level, 4)"
        for g in _SKILLS
    )
    + ' + toggled("noble_phantasm") + servant.madness.level) / 1440'
)
STEALTH = code(
    """
    max(
        (10 + min(servant.presence_concealment.level, 6) * ceil(max(distance, 1) / 40) if distance <= 200 else 999) if servant.presence_concealment.level > 0 else 0,
    )
    """
)
# 神秘：普通的攻击伤不到英灵；英灵本身就是灵体，英灵的攻击（servant）不管对方灵体化没有都打得到；
# 人对灵体化的英灵只有魔力伤害和带神秘的物理伤害（mystic，例如礼装）碰得到；宝具本身就是神秘，也碰得到；
# 对魔力只挡魔力伤害（魔术），不挡带神秘的物理伤害、英灵的攻击和宝具
SERVANT_DAMAGE = code(
    """
    0 if kind == "mundane" or (spirit_form and kind != "magic" and kind != "mystic" and kind != "noble_phantasm" and kind != "servant") else max(0, amount - 5 * servant.anti_magic.level) if kind == "magic" else amount
    """
)
RANGED = """
    target = "single"
    range = 1000
    visible = True
    noise = 10
    requires = not spirit_form
    check = "{check}"
    difficulty = floor(distance / 500)    # 远程：每 500 米难度加 1
    reactions = ["dodge", "特殊应对"]
"""
ATTRS = [("str", "筋力"), ("agi", "敏捷"), ("con", "耐久"), ("int", "魔力"), ("luk", "幸运")]


def attr_plus(name: str, label: str) -> dict[str, Any]:
    return preset(
        f"发动＋：{label}",
        f"plus_{name}",
        f"每天一次、持续 10 分钟：{label} ×（1 + 0.5 × “+”的个数），最高到 9；由幸运决定成不成功。",
        """
        target = "self"
        check = "luck"
        hit = level >= 1
        cooldown = 1440
        """,
        f"with minutes(10):\n    self.{name} = min(9, self.{name} * (1 + 0.5 * self.{name}_plus))",
        when=f"{name}_plus > 0",
    )


# 宝具的用法模板：玩家给自己的宝具加用法时可以照抄
NP_COST = "lookup(skill_cost, this.level) * lookup(np_cost, this.np_type)"
NP_DAMAGE = (
    "(dice(lookup(np_dice_count, this.level), lookup(np_dice_sides, this.level))"
    " + lookup(np_bonus, this.level))"
)


# 单体：只能闪避（或特殊应对），按距离定难度；范围：不能闪避，放出去那一刻在范围里的人都被打到（特殊应对除外）
SINGLE_DEFENSE = (
    'reactions = ["dodge", "特殊应对"]\n'
    '        auto_level = ((3 if distance <= 100 else 2) if this.np_type == "对人" or this.np_type == "对军" else (2 if distance <= 100 else 3))'
)
AREA_DEFENSE = (
    'reactions = ["特殊应对"]   # 范围：不能闪避，只能事先跑出范围，或用带“特殊应对”标签的技能'
)


def beam(name: str, shape: str, desc: str) -> dict[str, Any]:
    area = bool(shape)
    defense = AREA_DEFENSE if area else SINGLE_DEFENSE
    rule = (
        " 不能闪避：放出去那一刻（喊出真名 1 秒，加上蓄力）还在范围里的人都被打到，只有带“特殊应对”标签的技能能应对。"
        if area
        else " 只能闪避（或用带“特殊应对”标签的技能）；100 米内对人、对军默认极难成功，对城、对界默认困难成功，更远时反过来。"
    )
    return use(
        name,
        desc + rule + "消耗：技能消耗（按宝具等级）× 类型倍数。",
        f"""
        target = "single"
        visible = True
        noise = 1000
        release = 1                # 解放真名：每次都扣魔力，喊出宝具的名字
        cast_time = seconds(1 + 0)   # 喊出真名 1 秒 + 蓄力秒数：要蓄力 3 秒就写 seconds(1 + 3)
        requires = not spirit_form and mp >= cost
        {defense}
        {shape}
        """,
        f"""
        cost = {NP_COST}
        target.damage({NP_DAMAGE})
        """,
    )


NP_TEMPLATES = [
    use(
        "当作武器",
        "不解放真名，只把宝具当成手里的武器：和英灵的近战攻击一样算，对方可以反击或闪避，不暴露宝具的名字。",
        MELEE_CONFIG.format(requires="not spirit_form") + "    release = 0    # 不解放真名\n",
        f"""
        half = opposed and level == opp_level
        target.damage({SERVANT_MELEE_DMG} * self.melee_mult / (2 if half else 1))
        """,
    ),
    beam("真名解放·对人", "", "解放真名，对一个人的必杀一击。"),
    beam(
        "真名解放·对军",
        "shape = capsule(length=200, width=20)",
        "解放真名，扫过一条 200 米长、20 米宽的范围，范围里的每个人各自闪避。",
    ),
    beam(
        "真名解放·对城",
        "shape = capsule(length=1000, width=80)",
        "解放真名，扫过一条 1 公里长、80 米宽的范围。",
    ),
    beam(
        "真名解放·对界",
        "shape = sphere(radius=500)",
        "解放真名，以瞄准的地方为中心、半径 500 米的一切。",
    ),
    beam(
        "真名解放·定点",
        "range = 300                # 瞄准的地方离自己最远多少米\n        shape = cube(size=100)",
        "解放真名，在自己 300 米内选一点，以它为中心、边长 100 米的立方体里的每个人各自闪避（例如从天而降的一击）。",
    ),
    use(
        "开关",
        "打开或关上宝具（例如隐藏武器的风之结界、封印自己的眼罩）：开着的时候下面的修正生效；可以设定一开始开着还是关着。"
        "打开时按宝具等级消耗魔力，开着的宝具每天多耗 1 点魔力。",
        'target = "self"\nrelease = 0    # 不解放真名；解放真名的开关改成 1（打开时扣解放的魔力、喊出名字），并删掉下面脚本里的耗魔',
        """
        if turning_on:
            self.mp -= lookup(skill_cost, this.level)
        """,
        toggle=True,
        default_on=False,
        effects=[],
    ),
    use(
        "召唤",
        "解放真名，召唤宝具里的坐骑或军势：由你控制，存在 1 小时。要改数量、强弱就改脚本里的 rank 和 size。",
        """
        target = "none"
        noise = 300
        release = 1    # 解放真名
        requires = mp >= cost
        """,
        f"""
        cost = {NP_COST}
        self.summon(squad, 1, 60, appearance="宝具召唤出的军势", rank=this.level, size=10)
        """,
    ),
    use(
        "结界",
        "解放真名，展开一个结界（例如固有结界、吸取生命的血之神殿）：半径随宝具等级，持续 10 分钟，有人进出你会知道。结界里发生什么写在说明里，由 KP 裁定。",
        """
        target = "none"
        noise = 200
        release = 1    # 解放真名
        requires = mp >= cost
        placement = placement(radius=50 * this.level, perceive=1, duration=10, notify=True)
        """,
        f"""
        cost = {NP_COST}
        """,
    ),
    KP_USE,
]

NP_FIELDS = [
    field("level", "等级", "number", choices=RANKS),
    field(
        "np_type",
        "类型",
        "text",
        choices=["对人", "对军", "对城", "对界"],
        description="决定解放真名时的范围和消耗倍数（对人 1、对军 3、对城 5、对界 10）",
    ),
    PLUS_COL,
]

SKILL_COLS = [field("level", "等级", "number", choices=RANKS), PLUS_COL]


def klass_skill(name: str, pid: str, desc: str, when: str, *args: str, **kw: Any) -> dict[str, Any]:
    return preset(name, pid, desc, *args, when=when, **kw)


# 狂化：按等级提升各项（E 筋力 +1、幸运和魔力 -1；D 加耐久；C 加敏捷；B 加魔力；A 力量 +2）
MADNESS = """
self.str += 2 if this.level >= 5 else 1  # 狂化：筋力
if this.level >= 2:
    self.con += 1  # 狂化：耐久
if this.level >= 3:
    self.agi += 1  # 狂化：敏捷
if this.level >= 4:
    self.int += 1  # 狂化：魔力
elif this.level <= 2:
    self.int -= 1  # 狂化：魔力
if this.level == 1:
    self.luk -= 1  # 狂化：幸运
"""
ATTR_DESC = [
    "决定近战攻击和近战物理伤害",
    "决定速度、远程物理伤害、闪避",
    "决定生命值",
    "决定魔力值、魔力豁免",
    "天意；幸运豁免、发动“+”、失去御主后还能存在多久",
]

SERVANT = {
    "name": "servant",
    "label": "英灵",
    "description": "你的英灵：想好他是谁，按他的事迹定参数，再选职阶。[[英灵的构成]] [[英灵参数]]",
    "appearance_field": "appearance",
    "name_label": "真名",
    "name_hint": "英灵的真名：只有你和 KP 看得到。真名暴露了，弱点和传说也就跟着暴露了；解放宝具的真名时，看得见的人会知道",
    # 真名保密：游戏页上显示代号（没填就是职阶）
    "name_secret": True,
    "alias_label": "代号",
    "alias_hint": "（可不填）你和御主平时怎么称呼他，当众也这么喊，例如 Saber、骑士大人；不填就是职阶。只有你们和 KP 看得到",
    "alias_from": "klass",
    "fields": [
        field("appearance", "外观", "text", description="别人看到的样子（不要写出真名）"),
        # 英灵是谁（只有自己和 KP 看得到）：分几栏写，免得漏掉。KP 据此判断别人能从样子、战法、言行里认出什么
        field(
            "legend",
            "出处与生平",
            "text",
            description="出自哪个传说或历史；生平和关键事件。只有你和 KP 看得到",
        ),
        field(
            "weapons",
            "武器与战法",
            "text",
            description="标志性的武器、招式、战斗方式。别人最容易从这里认出你，只有你和 KP 看得到",
        ),
        field(
            "weakness",
            "弱点",
            "text",
            description="传说里的死因、克星、忌讳、性格上的破绽。真名暴露以后，对手会拿它对付你。只有你和 KP 看得到",
        ),
        field(
            "manner",
            "性格与言行",
            "text",
            required=False,
            description="（可不填）说话方式、口头禅、习惯。别人也可能从这里认出你；只有你和 KP 看得到",
        ),
        field(
            "hp",
            "生命值",
            "resource",
            "runtime",
            status=True,
            min="0",
            max="hp_max",
            initial="hp_max",
            per_minute="(0 if hp_regen_blocked > 0 else hp_max * 0.05 * lookup(class_heal, klass)) - hp_drain",
            gain_blocked=HP_HEAL_BLOCKED,
            vital=True,
            description="生命值",
        ),
        field(
            "mp",
            "魔力值",
            "resource",
            "runtime",
            status=True,
            min="0",
            max="mp_max",
            initial="mp_max",
            # 日常消耗按分钟扣；Caster 在自己的阵地里每分钟回复阵地作成等级点
            per_minute=f'-{UPKEEP} + (0 if mp_regen_blocked > 0 else servant.territory.level if inside("阵地作成") else 0) - mp_drain',
            gain_blocked=MP_HEAL_BLOCKED,
            vital=True,
            description="魔力值。每天的日常消耗按分钟扣：基础 2，加上 EX/A/B 级技能各 4/2/1，开着的宝具各 1；降到 0 会消失",
        ),
        field(
            "shield",
            "护盾值",
            "resource",
            "runtime",
            min="0",
            initial="0",
            description="护盾值",
            status=True,
        ),
        field(
            "klass",
            "职阶",
            "text",
            choices=CLASSES,
            description="英灵的职阶。御主看见你就知道；别人要靠你自报，或者从你的打法里猜。[[职阶]]",
        ),
        *[
            field(n, label, "number", choices=RANKS, description=desc)
            for (n, label), desc in zip(ATTRS, ATTR_DESC, strict=True)
        ],
        field(
            "np",
            "宝具",
            "number",
            choices=RANKS,
            description="参数表上的宝具等级（主要宝具的等级；每个宝具在宝具栏里各有自己的等级）",
        ),
        *[
            field(
                f"{n}_plus",
                f"{label}＋",
                "number",
                choices=PLUS,
                required=False,
                initial="0",
                description=f"{label}的爆发力：每天一次，10 分钟内 {label} ×(1 + 0.5 × 个数)",
            )
            for n, label in ATTRS
        ],
        field("spirit_form", "灵体化中", "boolean", "runtime", initial="False", status=True),
        # 光学隐身：技能脚本开关它（例如 self.optical_camo = 1）；开着时别人看不见你（只挡视觉，英灵照样感到气息）
        field("optical_camo", "光学隐身", "boolean", "runtime", initial="False", hidden=True),
        field("riding", "骑乘中", "boolean", "runtime", initial="False", status=True),
        field("masterless", "失去御主", "boolean", "runtime", initial="False", status=True),
        field(
            "remaining",
            "失去御主后的剩余时间",
            "number",
            "runtime",
            min="0",
            initial="1",
            unit="min",
            per_minute="-1 if masterless else 0",
            vital=True,
            description="失去御主后按分钟倒数，到 0 消散；重新缔结契约后停止",
        ),
        field(
            "kills",
            "杀人数",
            "number",
            "runtime",
            min="0",
            initial="0",
            hidden=True,
            description="靠杀人回魔力时，杀得越多收益越少",
        ),
    ],
    "budgets": [
        {
            "name": "plus",
            "label": "＋",
            "description": "属性、技能和宝具上的“＋”合计最多 3 个。[[＋]]",
            "fields": [f"{n}_plus" for n, _ in ATTRS],
            "columns": ["klass_skill.plus", "personal_skill.plus", "noble_phantasm.plus"],
            "total": "3",
        }
    ],
    "derived": [
        # 视觉 200 米，千里眼按表（多个取最高，写在技能的常驻加成里）；气息只感得到英灵（只有英灵有气息）。[[感知]]
        derived("sight_radius", "视觉半径", "200", "m"),
        derived("walk_slope", "能走的坡度", "45", "°"),
        derived("step_height", "能迈过的坎", "0.5", "m"),
        derived("concealment", "匿踪系数", "1"),
        derived("presence_radius", "气息感知半径", "150 + 30 * max(agi, int)", "m"),
        derived("presence", "气息", "1"),
        # 灵体化、光学隐身：看不见（灵体化的英灵照样有气息）
        derived("invisible", "隐形", "1 if spirit_form or optical_camo else 0"),
        derived("fly_altitude", "飞行高度上限", "0", "m"),
        derived("move_speed", "移动速度", "(3 + lookup(class_speed, klass)) * agi * 60", "m/min"),
        # 有骑乘技能的英灵会驾驶一切交通工具（写在这里，不写在骑乘的加成里：改过骑乘加成的卡也算）
        {**derived("can_drive", "会驾驶", "all_vehicles if servant.ride else []"), "kind": "tags"},
        # 自带坐骑除了自己还能带几个人；骑乘技能的常驻加成里可以改，例如 self.mount_seats = 2
        derived("mount_seats", "坐骑载人", "1"),
        derived("fly_multiplier", "飞行速度系数", "4"),
        derived("fly_speed", "飞行速度", "fly_multiplier * move_speed", "m/min"),
        derived("hear_multiplier", "听力系数", "3"),
        derived("hear_distance", "听力范围", "(10 + agi * 4) * hear_multiplier", "m"),
        derived("hp_max", "生命值上限", "con * lookup(class_hp, klass)"),
        *DRAIN,
        *MULTS,
        derived("mp_max", "魔力值上限", "int * 30"),
        derived(
            "independent_minutes",
            "单独行动",
            "lookup(independent_days, servant.independent_action.level) * 1440"
            " if servant.independent_action.level > 0 else 0",
            "min",
        ),
    ],
    "damage_taken": SERVANT_DAMAGE,
    "stealth": STEALTH,
    "search": "1d20 + int + agi",
    "on_death": "",
    "groups": [
        common_actions(True),
        group(
            "servant_action",
            "英灵动作",
            [
                preset(
                    "骑上 / 跳下坐骑",
                    "mount",
                    "骑上坐骑或者跳下来：骑在坐骑上时速度按“骑乘”等级提升；骑上时按骑乘等级消耗魔力。灵体化时不能骑。",
                    """
                    target = "self"
                    requires = not self.spirit_form
                    toggle = self.riding
                    """,
                    """
                    if not self.riding:
                        self.mp -= lookup(skill_cost, self.ride.level)
                    self.riding = 0 if self.riding else 1
                    """,
                    when=is_class("Rider", "Saber"),
                ),
                preset(
                    "灵体化",
                    "spirit",
                    "进入或解除灵体化：谁都看不见你，只有别的英灵感得到你的气息（不知道样子），人（包括魔术师）察觉不到，你自己的御主当然知道你在哪；人的普通物理攻击碰不到你（英灵的攻击和宝具照样打得到），你也不能攻击，速度提升 30%。不消耗魔力。",
                    """
                    target = "self"
                    toggle = self.spirit_form
                    """,
                    """
                    self.spirit_form = 0 if self.spirit_form else 1
                    if not self.spirit_form:
                        self.riding = 0
                    """,
                    bonus="""
                    if self.spirit_form:
                        self.move_speed *= 1.3  # 灵体化时速度提升 30%
                    """,
                ),
                preset(
                    "近战攻击",
                    "servant_melee_attack",
                    "英灵的近战攻击：伤害 (筋力)d(职阶伤害骰)；刺客是 (敏捷)d6，对方没发现时 d12",
                    MELEE_CONFIG.format(requires="not spirit_form"),
                    """
                    x = agi if klass == "Assassin" else str
                    y = 12 if klass == "Assassin" and unseen else lookup(class_melee, klass)
                    # 平手（被反击时）只造成一半伤害
                    half = opposed and level == opp_level
                    target.damage(dice(x, y) * self.melee_mult / (2 if half else 1))
                    """,
                ),
                preset(
                    "远程攻击",
                    "servant_range_attack",
                    "英灵的远程攻击：敏捷 + 1d(职阶伤害骰)",
                    RANGED.format(check="agility"),
                    "target.damage((self.agi + dice(1, lookup(class_melee, self.klass))) * self.ranged_mult)",
                    when='klass != "Archer" and klass != "Caster"',
                ),
                preset(
                    "Archer远程攻击",
                    "archer_range_attack",
                    "Archer 的远程攻击：(敏捷)d8",
                    RANGED.format(check="agility"),
                    "target.damage(dice(self.agi, lookup(class_melee, self.klass)) * self.ranged_mult)",
                    when='klass == "Archer"',
                ),
                *[attr_plus(n, label) for n, label in ATTRS],
            ],
            hidden=True,
            damage_kind="servant",
        ),
        group(
            "klass_skill",
            "职阶技能",
            [
                klass_skill(
                    "骑乘",
                    "ride",
                    "驾驭坐骑的本事：骑在坐骑上时速度 + 骑乘等级 × 5 米/秒（骑上、跳下坐骑是动作“骑上 / 跳下坐骑”）。参考：Rider 上升 3 级、Saber 上升 1 级。",
                    is_class("Rider", "Saber"),
                    bonus="""
                    if self.riding:
                        self.move_speed += this.level * 300  # 骑乘时速度 + 骑乘等级 × 5 米/秒
                    """,
                ),
                klass_skill(
                    "对魔力",
                    "anti_magic",
                    "受到魔力伤害（魔术、魔术攻击）时，无视其中 5/10/15/20/25 点（E~A），EX 为 50 点。宝具伤害不算魔力伤害。参考：Saber 上升 3 级、Lancer 2 级、Archer 和 Rider 1 级。",
                    is_class("Saber", "Archer", "Lancer", "Rider"),
                ),
                klass_skill(
                    "单独行动",
                    "independent_action",
                    "没有御主也能存在 1/3/6/10/15 天（E~A，EX 30 天）。参考：等级为耐久和魔力中较高的一个。",
                    is_class("Archer"),
                ),
                klass_skill(
                    "气息遮蔽",
                    "presence_concealment",
                    "隐藏自己的气息（只藏气息，别人照样看得见你）：别人感到你的气息要掷出 10 + 等级 × ⌈距离÷40 米⌉（EX 按 6 算）；200 米外发现不了。"
                    "御主用 1d20+感知，英灵用 1d20+魔力+敏捷。攻击会暴露给对象；对方没发现你时，近战伤害骰变成 d12，对方也躲不开。参考：等级为敏捷。",
                    is_class("Assassin"),
                ),
                klass_skill(
                    "阵地作成",
                    "territory",
                    "花一天布置自己的阵地：以自己为中心画一个圆，或者把自己所在的整栋建筑做成阵地。有人闯入时你会知道；"
                    "在阵地里每分钟额外回复等级点魔力。参考：等级为魔力，有布阵的事迹再 +1 级。",
                    is_class("Caster"),
                    """
                    target = "none"
                    cast_time = 1440
                    placement = placement(building=this.form == 1, radius=125, perceive=0.2, notify=True)
                    """,
                    params=[
                        {
                            "name": "form",
                            "label": "形式",
                            "description": "以自己为中心、半径 125 米的圆，或者把自己所在的整栋建筑（不论多大）做成阵地",
                            "choices": ["圆形=0", "整栋建筑=1"],
                        }
                    ],
                ),
                klass_skill(
                    "道具作成",
                    "item_construction",
                    "（任意规则）制作魔术道具：花时间和魔力，做出符合自己传说的道具。做出什么、效果多强由 KP 按等级裁定。",
                    is_class("Caster"),
                    """
                    target = "none"
                    cast_time = 60
                    """,
                    "self.mp -= lookup(skill_cost, this.level)",
                ),
                klass_skill(
                    "狂化",
                    "madness",
                    "以理性为代价提升能力：E 筋力 +1 级、幸运和魔力 -1 级；D 筋力和耐久 +1 级、魔力 -1 级；C 筋力、耐久、敏捷 +1 级；"
                    "B 筋力、耐久、敏捷、魔力 +1 级；A 筋力 +2 级，耐久、敏捷、魔力 +1 级。等级越高越难沟通，C 以上几乎不能说话。"
                    "每天的魔力消耗多出狂化等级点。等级由御主决定。",
                    is_class("Berserker"),
                    bonus=MADNESS,
                ),
            ],
            fields=SKILL_COLS,
            placements=True,
            # 技能没有名字可喊：别人只看到效果，认不认得出由 KP 给线索
            reveal="False",
            damage_kind="servant",
            reactions=True,  # 带“特殊应对”之类标签的技能能拿来应对攻击（瞬发的才行）
        ),
        group(
            "personal_skill",
            "保有技能",
            [],
            fields=SKILL_COLS,
            max_count=None,
            placements=True,
            reveal="False",
            damage_kind="servant",
            reactions=True,  # 带“特殊应对”之类标签的技能能拿来应对攻击（瞬发的才行）
        ),
        group(
            "servant_magic",
            "英灵魔术",
            [
                preset(
                    "Caster远程魔术",
                    "caster_magic_attack",
                    "Caster 的魔术攻击：(魔力)d4 的魔力伤害，射程 1000 米。",
                    RANGED.format(check="intelligence"),
                    "target.damage(dice(self.int, lookup(class_melee, self.klass)) * self.magic_mult)",
                    when='klass == "Caster"',
                ),
                preset(
                    "咏唱攻击魔术",
                    "caster_chant",
                    "咏唱的攻击魔术：每 3MP 一小节，造成 1d4 魔力伤害，最多 15 小节。",
                    """
                    target = "single"
                    range = 1000
                    visible = True
                    noise = 100
                    requires = not spirit_form and this.mp_spent <= 45
                    check = "intelligence"
                    difficulty = floor(distance / 500)
                    reactions = ["dodge", "特殊应对"]
                    """,
                    "target.damage(dice(max(1, floor(this.mp_spent / 3)), 4) * self.magic_mult)",
                    when='klass == "Caster"',
                ),
                preset(
                    "治疗",
                    "caster_heal",
                    "支付魔力恢复一个单位的生命值：1MP 恢复 10HP。",
                    """
                    target = "single"
                    range = 25
                    visible = True
                    noise = 10
                    """,
                    "target.hp += 10 * this.mp_spent",
                    when='klass == "Caster"',
                ),
                preset(
                    "防护魔术",
                    "caster_shield",
                    "为一个单位制造防护罩：每 1MP 获得 10 点护盾，最多持续 3 小时。",
                    """
                    target = "single"
                    range = 25
                    visible = True
                    noise = 10
                    """,
                    "with minutes(180):\n    target.shield += 10 * this.mp_spent",
                    when='klass == "Caster"',
                ),
                preset(
                    "暗示",
                    "caster_suggestion",
                    "对普通人下达的命令必定被执行；对魔术师下达命令要做魔力检定，危险或复杂的命令由 KP 判定难度。",
                    """
                    target = "single"
                    range = 25
                    visible = True
                    requires = target.template == "master"
                    check = "intelligence"
                    hit = target.muggle or level >= 1    # 对普通人必定生效
                    """,
                    when='klass == "Caster"',
                ),
                preset(
                    "警戒结界",
                    "caster_alert",
                    "花 3 分钟布置一个半径 250 米的结界：布下时已经在结界里的和之后闯入的任何实体，都会通知你。",
                    """
                    target = "none"
                    range = 1
                    cast_time = 3
                    placement = placement(radius=250, perceive=0, notify=True, present=True)
                    """,
                    when='klass == "Caster"',
                ),
                preset(
                    "使魔",
                    "caster_familiar",
                    "放出 10 只使魔：和你共享知觉，能瞬间移动，只有 1 点生命值，攻击它的难度 +5。存在一天，消耗 5MP。",
                    """
                    target = "none"
                    requires = mp >= 5
                    cast_time = 1
                    """,
                    """
                    self.mp -= 5
                    self.summon(familiar, 10, 1440, appearance="Caster 的使魔", flight=120, per=int)
                    """,
                    when='klass == "Caster"',
                ),
                preset(
                    "傀儡兵",
                    "caster_puppets",
                    "叫出一队傀儡兵：每个兵消耗 5MP，最多 5 × 魔力 个；全部能力等于魔力 - 2 级（至少 E），存在一天，由你指挥。",
                    """
                    target = "none"
                    requires = this.mp_spent >= 5 and this.mp_spent <= 25 * int
                    cast_time = 1
                    """,
                    'self.summon(squad, 1, 1440, appearance="一队傀儡兵", rank=max(1, int - 2), size=floor(this.mp_spent / 5))',
                    when='klass == "Caster"',
                ),
                preset(
                    "飞行",
                    "caster_flight",
                    "飞在空中：每 5MP 飞 1 分钟，最高飞到按魔力等级查[[飞行]]的高度。",
                    """
                    target = "self"
                    requires = this.mp_spent >= 5
                    noise = 20
                    """,
                    "with minutes(this.mp_spent / 5):\n    self.fly_altitude = max(self.fly_altitude, lookup(fly_ceiling, int))",
                    when='klass == "Caster"',
                ),
                preset(
                    "瞬间移动",
                    "caster_blink",
                    "（任意规则）花一个动作瞬间出现在别处：每 1MP 移动 5 米。移到哪里由 KP 按距离裁定。",
                    'target = "none"',
                    when='klass == "Caster"',
                ),
                preset(
                    "强化",
                    "caster_enhance",
                    "（任意规则）把一件物品升级为宝具，等级为魔力 - 1 级。效果由 KP 裁定。",
                    'target = "none"\ncast_time = 10',
                    when='klass == "Caster"',
                ),
            ],
            damage_kind="magic",
            placements=True,
            # 不只 Caster 会魔术：生前会魔术的英灵（卢恩、投影……）自己把魔术写在这里，由 KP 按传说审核
            max_count=None,
            reactions=True,  # 带“特殊应对”之类标签的技能能拿来应对攻击（瞬发的才行）
        ),
        group(
            "noble_phantasm",
            "宝具",
            [],
            fields=NP_FIELDS,
            damage_kind="noble_phantasm",
            max_count=None,
            placements=True,
            shapes=["capsule", "box", "sphere", "cone", "cube"],
            uses=True,
            use_templates=NP_TEMPLATES,
            # 平时不暴露宝具的名字；解放真名时喊出来，看见的人就知道了宝具的名字和英灵的真名
            reveal="this.release",
            reveal_fields=["name"],  # 卡上的名字就是真名
            reactions=True,  # 带“特殊应对”之类标签的技能能拿来应对攻击（瞬发的才行）
        ),
        defense_group(SERVANT_MELEE_DMG),
    ],
}

# ======================= 召唤物 =======================

FAMILIAR = {
    "name": "familiar",
    "label": "使魔",
    "appearance_field": "appearance",
    "fields": [
        field("appearance", "外观", "text"),
        field(
            "flight",
            "飞行高度上限",
            "number",
            min="0",
            description="米：召唤时按召唤它的技能定；0 是不能飞",
        ),
        field("per", "感知", "number", description="使魔的感官（召唤时按主人的能力定）"),
        field("hp", "生命值", "resource", "runtime", min="0", max="1", initial="1", vital=True),
    ],
    "derived": [
        derived("sight_radius", "视觉半径", "30 + per * 10", "m"),
        derived("walk_slope", "能走的坡度", "45", "°"),
        derived("step_height", "能迈过的坎", "0.5", "m"),
        derived("concealment", "匿踪系数", "0.3"),
        derived("presence_radius", "气息感知半径", "0", "m"),
        derived("presence", "气息", "0"),
        derived("invisible", "隐形", "0"),
        derived("fly_altitude", "飞行高度上限", "flight", "m"),
        derived("move_speed", "移动速度", "300", "m/min"),
        {**derived("can_drive", "会驾驶", "[]"), "kind": "tags"},
        derived("fly_multiplier", "飞行速度系数", "2"),
        derived("fly_speed", "飞行速度", "fly_multiplier * move_speed", "m/min"),
        derived("hear_multiplier", "听力系数", "1"),
        derived("hear_distance", "听力范围", "(10 + per * 4) * hear_multiplier", "m"),
        derived("agi", "敏捷", "per"),
    ],
    "damage_taken": "",
    "stealth": "",
    "search": "1d20 + per",
    "on_death": "",
    "groups": [group("defense", "应对", [DODGE], reactions=True, effects=False)],
}

SQUAD_DMG = "dice(rank, 6) + troops"
SQUAD = {
    "name": "squad",
    "label": "召唤兵团",
    "appearance_field": "appearance",
    "fields": [
        field("appearance", "外观", "text"),
        field("rank", "等级", "number", choices=RANKS, description="每个兵的全部能力等级"),
        field("size", "人数", "number", min="1", description="召唤时有几个兵"),
        field(
            "hp",
            "生命值",
            "resource",
            "runtime",
            min="0",
            max="hp_max",
            initial="hp_max",
            vital=True,
            description="全队的生命值：每个兵 等级 × 10 点，打掉的折算成减员",
        ),
        field(
            "shield", "护盾值", "resource", "runtime", min="0", initial="0", description="护盾值"
        ),
    ],
    "derived": [
        derived("sight_radius", "视觉半径", "100 + rank * 10", "m"),
        derived("walk_slope", "能走的坡度", "45", "°"),
        derived("step_height", "能迈过的坎", "0.5", "m"),
        derived("concealment", "匿踪系数", "1"),
        derived("presence_radius", "气息感知半径", "0", "m"),
        derived("presence", "气息", "0"),
        derived("invisible", "隐形", "0"),
        derived("fly_altitude", "飞行高度上限", "0", "m"),
        derived("move_speed", "移动速度", "(3 + 6) * rank * 60", "m/min"),
        {**derived("can_drive", "会驾驶", "[]"), "kind": "tags"},
        derived("fly_multiplier", "飞行速度系数", "4"),
        derived("fly_speed", "飞行速度", "fly_multiplier * move_speed", "m/min"),
        derived("hear_multiplier", "听力系数", "1"),
        derived("hear_distance", "听力范围", "(10 + rank * 4) * hear_multiplier", "m"),
        derived("hp_max", "生命值上限", "size * rank * 10"),
        *MULTS,
        derived("troops", "还剩几个兵", "ceil(hp / (rank * 10))"),
        derived("str", "筋力", "rank"),
        derived("agi", "敏捷", "rank"),
    ],
    # 召唤出来的神秘：普通的攻击伤不到
    "damage_taken": '0 if kind == "mundane" else amount',
    "stealth": "",
    "search": "1d20 + rank",
    "on_death": "",
    "groups": [
        group(
            "squad_action",
            "兵团行动",
            [
                preset(
                    "围攻",
                    "squad_attack",
                    "整队一起扑上去：伤害 (等级)d6 + 剩下的人数。",
                    MELEE_CONFIG.format(requires="None"),
                    f"""
                    half = opposed and level == opp_level
                    target.damage(({SQUAD_DMG}) * self.melee_mult / (2 if half else 1))
                    """,
                )
            ],
            hidden=True,
        ),
        defense_group(SQUAD_DMG),
    ],
}

TABLES = [
    table("class_hp", by_class([16, 14, 14, 14, 10, 12, 18])),
    table("class_melee", by_class([10, 8, 10, 10, 4, 6, 12])),
    table("class_speed", by_class([6, 8, 7, 9, 5, 8, 6])),
    table("class_heal", by_class([1, 1, 1.1, 1, 1.2, 0.9, 1.3])),
    # 技能施放的魔力：E~A 1~5，EX 8
    table("skill_cost", by_rank([1, 2, 3, 4, 5, 8]), kind="range"),
    table("np_cost", [("对人", 1), ("对军", 3), ("对城", 5), ("对界", 10)]),
    # 飞行高度上限（米，相对地面）：E~A、EX。按让人飞的那个技能的等级查。[[飞行]]
    table("fly_ceiling", by_rank([30, 60, 120, 250, 500, 1000]), kind="range"),
    # 视觉距离（米）：千里眼之类的视觉强化技能按等级查；没有的英灵是 200 米。[[感知]]
    table("sight_by_rank", by_rank([400, 600, 800, 1200, 2000, 4000]), kind="range"),
    # 魔力倍数的范围（按出身）
    table("mp_mult_min", list(zip(BACKGROUNDS, [1, 3, 20, 2, 1, 1], strict=True))),
    table("mp_mult_max", list(zip(BACKGROUNDS, [1, 4, 30, 3, 30, 30], strict=True))),
    table("np_dice_count", by_rank([3, 3, 4, 5, 5, 6]), kind="range"),
    table("np_dice_sides", by_rank([6, 10, 10, 10, 12, 12]), kind="range"),
    table("np_bonus", by_rank([1, 3, 5, 7, 9, 15]), kind="range"),
    # 豁免的修正：E~A -4/-2/0/+2/+4，EX +8
    table("save_mod", by_rank([-4, -2, 0, 2, 4, 8]), kind="range"),
    # 单独行动：没有御主也能存在的天数
    table("independent_days", by_rank([1, 3, 6, 10, 15, 30]), kind="range"),
    # 杀人回魔：杀了几个人以后，再杀一个回多少
    table("kill_mp", [(0, 5), (10, 4), (30, 3), (60, 2), (100, 1)], kind="range"),
]

CHECKS = [
    check("strength", "力量 / 筋力", "1d20 + str"),
    check("agility", "敏捷", "1d20 + agi"),
    check("constitution", "体质 / 耐久", "1d20 + con"),
    check("intelligence", "智力 / 魔力", "1d20 + int"),
    check("perception", "感知", "1d20 + per"),
    check("charisma", "魅力", "1d20 + cha"),
    check("luck", "幸运", "1d20 + luk"),
    check("magecraft", "魔术", "1d20 + ap"),
    # 侦查：御主用感知；英灵没有感知，用魔力 + 敏捷
    check("scout", "侦查", '1d20 + (int + agi if self.template == "servant" else per)'),
    # 交涉、威吓、欺瞒：御主用魅力；英灵没有魅力，用幸运
    check("social", "交涉", '1d20 + (luk if self.template == "servant" else cha)'),
    # 宝具特效的豁免：对 10 + 宝具等级（技能设置里 difficulty 写宝具等级）
    check(
        "magic_save",
        "魔力豁免",
        '1d20 + (lookup(save_mod, int) if self.template == "servant" else int)',
    ),
    check(
        "luck_save",
        "幸运豁免",
        '1d20 + (lookup(save_mod, luk) if self.template == "servant" else 0)',
    ),
]

RULES_TEXT = code(
    """
    引擎已经执行的规则（检定、对抗、伤害、神秘、魔力、隐匿、令咒、召唤、阵地、死亡）不用 KP 再算。下面这些由 KP 按型月的设定处理：

    1. 情报：陌生人的名字、身份、职阶、能力都要从蛛丝马迹里拼出来，玩家左右不了。引擎自动处理两件事：
       御主看见别人的英灵时得知它的职阶和六项参数（“看见就知道”的“御主的透视”）；宝具解放真名时，看得见的人得知宝具的名字和英灵的真名。
       御主和自己的英灵是一组（两张卡是同一个玩家写的），彼此知道对方的一切：真名、来历、技能、宝具。英灵召唤出来时就向御主报了真名，叙述里不要写英灵对自己的御主隐瞒真名。
       其余的由 KP 在裁定的 intel 里给线索：武器的样子、战斗风格、口音和言行、技能和宝具的效果，都可能让人联想到某个传说（英灵卡上的出处与生平、武器与战法、弱点、性格与言行写了它是谁）。
       观察者的学识决定他能认出多少：魔术师、代行者、英灵认得出的东西，普通人未必。一次只多给一点，别人已经知道的不重复；
       对方亲口承认、被查到铁证时，才直接给出真名（intel 的 fields 写 name：英灵卡上的名字就是真名）。英灵通常对外自称职阶或代号，但不是非报不可。
    2. 神秘的隐匿：魔术和英灵的存在要对普通人保密；在普通人面前大打出手、留下痕迹会招来监督者和其他御主的注意。
    3. 通讯：御主和英灵之间可以用念话交流，不受距离限制。任何一方进入战斗，另一方没有别的观测手段时，视作双方共感、同时进入战斗状态。战斗中不准和队友交流。
    4. 令咒的“绝对命令”：命令越具体越有效（“立刻撤退”比“永远服从我”强）；也可以让英灵做到平时做不到的一件事（例如瞬间跨越很远的距离、在必死的一击下活下来）。
       令咒用完以后，英灵不必再服从御主；英灵可能因此背叛。
    5. 宝具和保有技能：玩家可以自己设计，须经过 KP 审核。用法里写成“任意规则”的（只有说明、没有设置和脚本），由 KP 按说明裁定效果；
       宝具特效需要对抗魔力或幸运时，技能设置写 save = "magic_save" 或 "luck_save"，difficulty 写 10 + 宝具等级。其他特效依照 Fate 原作的宝具效果比对。
    6. 结界宝具（例如固有结界）：结界里发生什么按宝具的说明裁定；引擎负责范围、持续时间和进出的通知。
    7. 狂化：等级越高越难沟通，C 以上几乎不能说话；狂化的英灵用技能和宝具时，复杂的用法由 KP 判断能不能做到。
    8. 暗示、强化、瞬间移动、道具作成等写成“任意规则”的魔术，叙事效果由 KP 裁定；写在设置和脚本里的消耗照常扣。
    """
)

# 示例：一个剑士和她的两件宝具（演示宝具的几种用法）
SAMPLE_NP = {
    "name": "誓约的胜利之剑",
    "id": "",
    "description": "被看不见的风包裹着的圣剑。平时用风藏起剑身，解放真名时放出光的洪流。",
    "fields": {"level": 5, "np_type": "对城", "plus": 0},
    "effects": [],
    "config": "",
    "script": "",
    "uses": [NP_TEMPLATES[0], next(t for t in NP_TEMPLATES if t["name"] == "真名解放·对城")],
}
SAMPLE_WIND = {
    "name": "风王结界",
    "id": "",
    "description": "把武器包裹在风里，让人看不出它的长短和形状：开着的时候近战更难应对。",
    "fields": {"level": 3, "np_type": "对人", "plus": 0},
    "effects": [],
    "config": "",
    "script": "",
    "uses": [
        {
            **next(t for t in NP_TEMPLATES if t["name"] == "开关"),
            "default_on": True,
            "bonus": "self.str += 1  # 开着的时候筋力像高一级",
        }
    ],
}

_SERVANT_SKILLS = ["klass_skill", "personal_skill", "servant_magic", "noble_phantasm"]
PARAMS = [
    param(
        "mp_spent",
        "投入魔力",
        "这次投入多少魔力",
        ["magic"],
        min="1",
        max="mp_max",
        spends="mp",
    ),
    param(
        "mp_spent",
        "投入魔力",
        "这次投入多少魔力（不需要魔力的填 0）",
        ["servant_magic"],
        min="0",
        max="mp_max",
        spends="mp",
    ),
    param(
        "release",
        "解放真名",
        "解放真名：解放才能用宝具的全力，但附近的人会听到宝具的名字，看得见你的人会知道你的真名。"
        "解放就要耗魔（技能消耗按宝具等级 × 类型倍数），打没打中都扣。"
        "用途的“怎么用”里写了 release = 1（一定解放）或 release = 0（不解放）的，用的时候不用选；没写的每次自己选。"
        "开关类用途只在打开时算",
        ["noble_phantasm"],
        choices=["不解放=0", "解放=1"],
        requires=f"self.mp >= {NP_COST}",
        script=f"self.mp -= {NP_COST}",
    ),
    param(
        "use_plus",
        "用＋",
        "每天一次，由幸运决定成不成功：这次的效果 ×(1 + 0.5 × ＋的个数)；用在被动的技能上时，10 分钟内技能的等级这样放大",
        ["klass_skill", "personal_skill", "noble_phantasm"],
        choices=["不用=0", "用=1"],
        requires="this.plus > 0",
        check="luck",
        cooldown="1440",
        multiplier="1 + 0.5 * this.plus",
        duration="10",
    ),
    param(
        "command_spell",
        "令咒加强",
        "御主用一划令咒大幅加强这一次：效果 ×3；用在被动的技能上时，10 分钟内技能的等级 ×3",
        _SERVANT_SKILLS,
        choices=["不用=0", "用=1"],
        requires="master.command_spells >= 1",
        script="master.command_spells -= 1",
        multiplier="3",
        duration="10",
    ),
]

PACK = {
    "world": {
        "name": "圣杯战争",
        "description": "以 Fate 系列的圣杯战争为基础，设定以原作为准。\n"
        "七名御主召唤七骑英灵，为了能实现一切愿望的圣杯互相厮杀。\n"
        "基调：严肃、紧张的异能战斗，伴随阴谋与背叛。死亡是真实的，没有复活。",
        "canon": "Type-Moon 圣杯战争",
        "reference_sites": ["https://www.tmdict.com/zh/"],
    },
    "templates": [MASTER, SERVANT, FAMILIAR, SQUAD],
    "player_entities": [
        {"template": "master", "min": 1, "max": 1},
        {"template": "servant", "min": 1, "max": 1},
    ],
    "formulas": [{"name": "all_vehicles", "formula": ALL_VEHICLES, "label": "全部交通工具"}],
    "vehicles": [*VEHICLES, MOUNT],
    "tables": TABLES,
    # 设置里写了 enable_fly = True 的技能：默认按它的等级查飞行高度表（技能自己写了 fly_altitude 就用技能的）
    "fly_default": "lookup(fly_ceiling, this.level)",
    # 飞的时候可以直接从楼外进出任意一层（不用先落地再走进去）
    "fly_into_floors": True,
    # 技能设置里没写 reactions 的，对方可以用带“特殊应对”标签的技能应对（写了 reactions 的照写的；不想被应对就写 reactions = []）
    "default_reactions": ["特殊应对"],
    # 范围技能的说明里写“范围正中的人以 40 米/秒跑出去要几秒”（敏捷 B～A 的英灵是 36～50 米/秒），定蓄力时参考
    "escape_speed": 40,
    "checks": CHECKS,
    "params": PARAMS,
    "rules_text": RULES_TEXT,
    "handbook": Path(__file__).with_name("handbook.md").read_text(encoding="utf-8"),
    "insights": [
        {
            "name": "御主的透视",
            "description": "御主看见别人的英灵时，看得到它的职阶和六项参数；看不到真名、技能和宝具。自己的英灵不受这个限制：御主和自己的英灵是一组，彼此知道对方的一切。",
            "observers": ["master"],
            "subjects": ["servant"],
            "when": "",
            "fields": ["klass", "str", "agi", "con", "int", "luk", "np"],
            "groups": [],
        }
    ],
    "samples": [
        {
            "name": "示例御主",
            "template": "master",
            "sheet": {
                "name": "示例御主",
                "fields": {
                    "appearance": "穿红色外套的少女，双马尾",
                    "background": "魔术师",
                    "str": 0,
                    "agi": 1,
                    "con": 1,
                    "int": 4,
                    "per": 2,
                    "cha": 2,
                    "mp_mult": 3,
                    "weapon_db": 0,
                    "weapon_mystic": False,
                },
            },
            "expected": {"hp_max": 34, "mp_max": 66, "ap": 4, "sight_radius": 70},
        },
        {
            "name": "示例英灵",
            "template": "servant",
            "sheet": {
                "name": "（示例）亚瑟王",
                "fields": {
                    "appearance": "身穿蓝银铠甲、手持看不见的剑的少女骑士",
                    "legend": "（示例）不列颠传说中的骑士王，拔出石中剑的少年王，圆桌骑士之首。",
                    "weapons": "（示例）手持被风包裹、看不见剑身的圣剑，剑术是正统的西洋骑士剑。",
                    "weakness": "（示例）死于卡姆兰之丘，倒在叛逆的骑士莫德雷德手下；圣剑的光一旦放出，谁都认得出她是谁。",
                    "klass": "Saber",
                    "str": 4,
                    "agi": 3,
                    "con": 3,
                    "int": 4,
                    "luk": 5,
                    "np": 5,
                },
                "groups": {"noble_phantasm": [SAMPLE_NP, SAMPLE_WIND]},
                "preset_fields": {
                    "klass_skill": {"骑乘": {"level": 4}, "对魔力": {"level": 5}},
                },
            },
            "expected": {
                "hp_max": 48,
                "mp_max": 120,
                "move_speed": 1620,
                "sight_radius": 200,
                "presence_radius": 270,
                "independent_minutes": 0,
            },
        },
        {
            "name": "示例使魔",
            "template": "familiar",
            "sheet": {
                "name": "使魔",
                "fields": {"appearance": "一只乌鸦", "flight": 60, "per": 3},
            },
            "expected": {"sight_radius": 60},
        },
        {
            "name": "示例兵团",
            "template": "squad",
            "sheet": {
                "name": "傀儡兵",
                "fields": {"appearance": "一队骷髅兵", "rank": 3, "size": 10},
            },
            "expected": {"hp_max": 300, "troops": 10},
        },
    ],
}


# 型月设定集只收 Fate 通用的设定：某一部作品（手游）专属的组织、剧情、职阶、机制和编辑注记一律不收。
# 构建时检查正文和关键词，出现就报错；设定图谱里写了前提（只在某些条件下成立）的节点不查（2026-11-28 清理过一遍，见 docs/plan-lorebook.md）
LORE_BANNED = (
    "迦勒底",
    "人理",
    "特异点",
    "异闻",
    "灵基再临",
    "灵子转移",
    "藤丸",
    "立香",
    "玛修",
    "咕哒",
    "FGO",
    "Grand Order",
    "FATE系统",
    "白纸化",
    "空想树",
    "Crypter",
    "冠位",
    "影之边境",
    "泳装",
    "圣诞",
    "灵衣",
    "魔神柱",
    "盖提亚",
    "异星之神",
    "ORT",
    "新宿",
    "活体行星",
    "剪定",
    "编纂事象",
    "泛人类史",
    "纹理",
    "Pretender",
    "伪装者",
    "Foreigner",
    "降临者",
    "Alter Ego",
    "Shielder",
    "Moon Cancer",
    "月癌",
    "Saver",
    "职阶卡",
    "芙芙",
    "第一部",
    "第二部",
    "世界书",
    "量子时间锁",
    "仅供参考",
    "存疑",
    "机神",
    "外宇宙",
    "水星之型",
    "id_es",
    "行星咆哮",
    "鬼种之魔",
    "灵基保存",
    "灵基改造",
    "托勒密",
    "月之迪拜",
)


# 设定图谱（setting.json）的总说明：这个世界靠什么运转、判断时先看什么
SETTING_BASIS = (
    "这是型月世界观下的一场圣杯战争。七名御主各自召唤一骑从者，相互厮杀争夺圣杯。判断一件事时："
    "先看双方是什么（从者、御主、魔术师、代行者、普通人，还是死徒、神灵这类别的存在），同是从者再看职阶、"
    "参数与技能；再看宝具的效果、条件与代价，以及传说带来的相性和弱点（真名一旦暴露，生前的死因就是要害）。"
    "从者靠御主的魔力存在，灵核被毁或魔力耗尽就会消灭，所以御主是从者的要害，令咒是御主手里的王牌。"
    "魔术是有代价的技术：靠魔术回路把魔力转成效果，等价交换，更强、更古老的神秘压倒更弱的；"
    "魔术师必须向普通人隐匿神秘，在人前公然用魔术会招来协会、教会和其他御主的注意。"
    "设定里写了前提的条目（亚从者、冠位、异闻带、英灵召唤系统等），只在前提成立的地方适用（剧本本来如此，"
    "或故事里有人把条件凑齐了都算）；前提不成立的地方照通常的规矩。"
    "规则书写了数值和代码的（检定、伤害、魔力消耗、射程）以规则书为准，这里只管规则书没写的事。"
)

# 规则书给的固定条目在设定里属于什么（节点名字）；说明里写着由 KP 定的，把那部分写进 kp_part
PRESET_SETTING: dict[str, dict[str, Any]] = {
    "攻击魔术": {"setting": ["魔术"]},
    "治疗魔术": {"setting": ["治愈魔术"]},
    "防护魔术": {"setting": ["魔术"]},
    "警戒结界": {"setting": ["结界"]},
    "补魔魔术": {"setting": ["魔力供给与契约"]},
    "暗示": {"setting": ["暗示与记忆操作"], "kp_part": "危险或复杂的命令对方会不会执行、难度多高"},
    "使魔": {"setting": ["使魔", "感觉共享"]},
    "强化": {"setting": ["强化魔术"], "kp_part": "强化以后的效果"},
    "令咒：绝对命令": {"setting": ["令咒"], "kp_part": "命令让英灵做到的事和效果"},
    "令咒：空间转移": {"setting": ["令咒"]},
    "令咒：魔力灌注": {"setting": ["令咒"]},
    "令咒：自害": {"setting": ["令咒"]},
    "设立据点": {"setting": ["工房与灵地"]},
    "补魔": {"setting": ["魔力供给与契约"]},
    "缔结契约": {"setting": ["魔力供给与契约"]},
    "灵体化": {"setting": ["灵体化"]},
    "骑上 / 跳下坐骑": {"setting": ["骑乘"]},
    "骑乘": {"setting": ["骑乘"]},
    "对魔力": {"setting": ["对魔力"]},
    "单独行动": {"setting": ["单独行动"]},
    "气息遮蔽": {"setting": ["气息遮断"]},
    "阵地作成": {"setting": ["阵地建造"]},
    "道具作成": {"setting": ["道具作成"], "kp_part": "做出什么道具、效果多强"},
    "狂化": {"setting": ["狂化"]},
    "Caster远程魔术": {"setting": ["魔术"]},
    "咏唱攻击魔术": {"setting": ["魔术", "咏唱"]},
    "治疗": {"setting": ["治愈魔术"]},
    "傀儡兵": {"setting": ["魔像术"]},
    "飞行": {"setting": ["魔术"]},
    "瞬间移动": {"setting": ["魔术"], "kp_part": "能移到哪里"},
    "交涉": {"kp_part": "对方的立场和你开的条件够不够让他照做"},
    "急救": {"kp_part": "具体恢复多少"},
}


def apply_preset_setting(pack: dict[str, Any], names: set[str]) -> list[str]:
    """把 PRESET_SETTING 写进各分组的固定条目；返回写错的节点名字（构建时报错）。"""
    bad: list[str] = []
    for tpl in pack["templates"]:
        for g in tpl["groups"]:
            for p in g.get("presets", []):
                extra = PRESET_SETTING.get(p["name"])
                if extra:
                    p.update(extra)
                    bad += [f"{p['name']}: {n}" for n in extra.get("setting", []) if n not in names]
    return bad


# 构建时用叙事内核按这些话取设定，取不到后面的节点就报错（设定图谱的名字、别名和连线写坏了的话）
SETTING_SAMPLES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "开启结界，用魔术回路强化身体，派使魔去侦察",
        ("结界", "魔术回路", "强化魔术", "使魔", "魔术", "感觉共享"),
    ),
    ("我用阴阳术占卜那个包裹的去向", ("占卜", "阴阳道")),
    ("Lancer 灵体化跟在我身后", ("灵体化", "Lancer（枪兵）", "灵体")),
    ("我在大街上当着路人的面放魔术", ("魔术", "神秘的隐匿")),
    ("对他下暗示，让他忘了刚才看到的", ("暗示与记忆操作", "神秘的隐匿", "对魔术的抗性")),
    ("用令咒命令 Saber 解放宝具的真名", ("令咒", "宝具与真名解放", "真名", "Saber（剑士）")),
    ("我其实是亚从者，体内寄宿着一位英灵", ("亚从者", "英灵", "从者")),
    ("拿着圣遗物开始召唤英灵", ("英灵召唤", "英灵")),
)


def setting_sample_problems(setting: dict[str, Any]) -> list[str]:
    from smartkeeper.chronicle import KernelChronicle

    world: dict[str, Any] = {
        "entities": [],
        "places": [],
        "language": "zh",
        "setting": setting,
    }
    kernel = KernelChronicle()
    out: list[str] = []
    for text, want in SETTING_SAMPLES:
        got = kernel.call("query.inPlay", world, [], [{"texts": [text], "chars": None}])
        names = {str(n["name"]) for n in got["nodes"]}  # type: ignore[index,union-attr]
        out += [f"setting sample {text!r}: 没有取到 {w}" for w in want if w not in names]
    return out


def setting_problems(nodes: list[dict[str, Any]]) -> list[str]:
    """处处成立的节点不许说到手游的舞台（同资料库的禁词）；只在某些条件下成立的，写在前提（premise）里，可以说。"""
    out: list[str] = []
    for n in nodes:
        if str(n.get("premise") or "").strip():
            continue
        text = json.dumps(n, ensure_ascii=False)
        out += [f"setting {n['name']}: {t}" for t in LORE_BANNED if t in text]
    return out


def lore_problems(lore_src: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for e in lore_src["entries"].values():
        text = e["content"] + " " + " ".join(e["key"])
        out += [f"lore {e['comment']}: {t}" for t in LORE_BANNED if t in text]
    return out


def main() -> int:
    sys.path.insert(0, str(ROOT))
    from smartkeeper.contracts import RulePack
    from smartkeeper.rules import RulesService, from_world_info
    from smartkeeper.rules.store import export_pack

    prefix_pack(PACK)
    # 资料库：型月设定集（世界书格式的源文件，见 docs/plan-lorebook.md）
    lore_src = json.loads(
        Path(__file__).with_name("lore_worldinfo.json").read_text(encoding="utf-8")
    )
    banned = lore_problems(lore_src)
    for x in banned:
        print(x)
    if banned:
        return 1
    PACK["lore"] = [x.model_dump(mode="json") for x in from_world_info(lore_src)]
    # 设定图谱：从型月设定集整理的概念、规律、能力和连线（CanonEngine 资料包的格式）
    graph = json.loads(Path(__file__).with_name("setting.json").read_text(encoding="utf-8"))
    nodes = [{**n, "source_refs": n.get("source_refs", [])} for n in graph["nodes"]]
    names = {n["name"] for n in nodes}
    bad = setting_problems(nodes) + apply_preset_setting(PACK, names)
    for x in bad:
        print(x)
    if bad:
        return 1
    PACK["setting"] = {"basis": SETTING_BASIS, "nodes": nodes, "links": graph["links"]}
    bad = setting_sample_problems(PACK["setting"])
    for x in bad:
        print(x)
    if bad:
        return 1
    pack = RulePack.model_validate(PACK)
    problems = RulesService().validate_pack(pack)
    for p in problems:
        print(p.code, p.path, p.params)
    OUT.write_text(export_pack(pack) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {OUT.relative_to(ROOT)}; {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
