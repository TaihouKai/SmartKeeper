"""规则包与角色卡的校验。全部返回 Problem 列表，不抛异常。"""

from __future__ import annotations

import keyword
import re
from collections.abc import Iterable, Sequence

from pydantic import JsonValue
from pydantic import ValidationError as PydanticError

from smartkeeper import lang as f
from smartkeeper.contracts import (
    HP_FIELD,
    NAME_FIELD,
    REQUIRED_DERIVED,
    USE_SEP,
    Effect,
    EntityTemplate,
    EntryUse,
    FieldDef,
    GroupDef,
    GroupEntry,
    InsightRule,
    ParamDef,
    Peers,
    Problem,
    RulePack,
    Sheet,
)
from smartkeeper.rules import budgets, checkconfig, choices, skillconfig, stealth
from smartkeeper.rules.bonus import effects_of
from smartkeeper.rules.evaluator import CLOCK_VARS, EntityContext, open_columns
from smartkeeper.rules.lore import check_lore
from smartkeeper.rules.sheets import init_sheet

# 受到伤害的公式里能用的：原始伤害和伤害类型
DAMAGE_VARS = ("amount", "kind")
CHECK_VARS = ("roll", "natural", "target", "difficulty", "opp_roll", "opp_target")
_ID = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
RESERVED_IDS = {"self", "this", "target", "template"}


def _keyword(name: str) -> bool:
    """Python 的关键字（if、and、class……）不能当名字：公式用 Python 的语法读。"""
    return keyword.iskeyword(name)


def known_names(pack: RulePack, template: EntityTemplate | None) -> set[str]:
    out = {x.name for x in pack.formulas} | set(CLOCK_VARS)
    if template is not None:
        out |= {x.name for x in template.fields}
        out |= {x.name for x in template.derived}
    return out


def check_formula(
    pack: RulePack,
    template: EntityTemplate | None,
    text: str,
    path: str,
    *,
    entry_fields: Iterable[str] | None = None,
    extra: Iterable[str] = (),
    dice: bool = False,
) -> list[Problem]:
    try:
        node = f.parse(text)
    except f.FormulaError as e:
        return [Problem(code=e.code, path=path, params={"formula": text, **e.params})]
    problems: list[Problem] = []
    if not dice and f.has_dice(node):
        problems.append(Problem(code="formula.dice_not_allowed", path=path))
    allowed = known_names(pack, template) | set(extra)
    entry = set(entry_fields) if entry_fields is not None else None
    for name in sorted(f.names(node)):
        ref = name
        if name.startswith("self.") and template is not None:
            ref = f"{template.name}.{name[5:]}"  # self.x：自己的，和写自己的模板名一样
        if name in allowed:
            continue  # 调用方明确允许的名字（例如检定条件里的 opponent.template）
        if "." in name and not name.startswith("this."):
            bad = _check_dotted(pack, ref, set(extra))
            if bad:
                problems.append(Problem(code=bad, path=path, params={"name": name}))
            continue
        if name.startswith("this."):
            if entry is None or name[5:] not in entry:
                problems.append(
                    Problem(code="formula.unknown_name", path=path, params={"name": name})
                )
        elif entry is not None and name in entry:
            # 条目自己的列或参数，漏写了 this.
            problems.append(Problem(code="formula.needs_this", path=path, params={"name": name}))
        elif name not in allowed:
            problems.append(_unknown_name(name, allowed, path))
    for ref in sorted(f.lists(node)):
        bad = _check_list(pack, template, ref)
        if bad:
            problems.append(Problem(code=bad, path=path, params={"name": ref}))
    table_names = {t.name for t in pack.tables}
    for t in sorted(f.tables(node)):
        if t not in table_names:
            problems.append(Problem(code="formula.unknown_table", path=path, params={"name": t}))
    return problems


def runtime_names(pack: RulePack) -> set[str]:
    """会变动的数值（生命、魔力、护盾……）：脚本可以直接改；别的只能限时修正。"""
    return {
        x.name
        for t in pack.templates
        for x in t.fields
        if x.cls == "runtime" and x.kind in ("number", "resource", "boolean")
    }


def check_script(
    pack: RulePack,
    template: EntityTemplate,
    text: str,
    path: str,
    entry_fields: list[str],
    config: str = "",
) -> list[Problem]:
    """技能脚本：语法，每句的字段是不是能改的值，参数公式里的名字。问题的 params 里带 line。"""
    # 对象可以是任何模板的角色，所以字段在任何一个模板里有就行
    runtime = runtime_names(pack)
    try:
        # 改数值的写法（target.hp -= 10、with minutes(…)）按字段是不是运行值换成 add / sub / set / modify
        nodes = f.lower(f.parse_script(text), runtime)
    except f.FormulaError as e:
        return [Problem(code=e.code, path=path, params={"formula": text, **e.params})]
    derived = {d.name for t in pack.templates for d in t.derived}
    numeric = {  # 建角时填的数值字段也能限时修正（运行值用 add 加限时）
        x.name
        for t in pack.templates
        for x in t.fields
        if x.cls == "player" and x.kind in ("number", "boolean")
    }
    problems: list[Problem] = []

    def at(line: int, found: list[Problem]) -> None:
        problems.extend(p.model_copy(update={"params": {**p.params, "line": line}}) for p in found)

    # 到这一句为止定义过的局部变量；设置的各项在哪里都能用
    settings = [n for n in skillconfig.names(config, "") if n in skillconfig.KEYS]
    defined: list[str] = [*settings, *skillconfig.SCRIPT_VARS]
    for n in nodes:
        if isinstance(n, f.Let) and n.name in skillconfig.KEYS:
            at(n.line, [Problem(code="script.setting_name", path=path, params={"name": n.name})])

    def walk(body: tuple[f.ScriptNode, ...]) -> None:
        for node in body:
            if isinstance(node, f.Let):
                # 局部变量不掷骰（掷出来的点数没处记）；之后的句子可以用它
                at(
                    node.line,
                    check_formula(
                        pack, template, node.value, path, entry_fields=entry_fields, extra=defined
                    ),
                )
                defined.append(node.name)
                continue
            if isinstance(node, f.If):
                for b in node.branches:
                    if b.condition is not None:
                        # 条件在声明使用时算，不掷骰（掷出来的点数没处记）
                        at(
                            b.line,
                            check_formula(
                                pack,
                                template,
                                b.condition,
                                path,
                                entry_fields=entry_fields,
                                extra=defined,
                            ),
                        )
                    walk(b.body)
                continue
            st = node
            found: list[Problem] = []
            if st.receiver not in f.RECEIVERS and pack.template(st.receiver) is None:
                found.append(
                    Problem(code="script.unknown_receiver", path=path, params={"name": st.receiver})
                )
            if (
                st.verb == "teleport"
                and st.to not in f.RECEIVERS
                and pack.template(st.to or "") is None
            ):
                found.append(
                    Problem(code="script.unknown_receiver", path=path, params={"name": st.to})
                )
            if st.verb == "summon":
                summoned = pack.template(st.template or "")
                if summoned is None:
                    found.append(
                        Problem(
                            code="script.unknown_template", path=path, params={"name": st.template}
                        )
                    )
                else:
                    names = {x.name for x in summoned.fields}
                    for k, v in st.values:
                        if k not in names:
                            found.append(
                                Problem(code="script.unknown_field", path=path, params={"name": k})
                            )
                        found += check_formula(
                            pack,
                            template,
                            v,
                            path,
                            entry_fields=entry_fields,
                            extra=defined,
                            dice=True,
                        )
                if st.count is not None:
                    found += check_formula(
                        pack, template, st.count, path, entry_fields=entry_fields, extra=defined
                    )
            col = st.field[5:] if st.field and st.field.startswith("this.") else None
            if col is not None and (col not in entry_fields or st.receiver != "self"):
                found.append(
                    Problem(code="script.unknown_column", path=path, params={"name": st.field})
                )
            elif col is None and st.verb in ("add", "sub", "set") and st.field not in runtime:
                found.append(
                    Problem(code="script.not_runtime", path=path, params={"name": st.field})
                )
            if st.verb == "modify" and col is None and st.field not in derived | numeric:
                found.append(
                    Problem(code="script.not_derived", path=path, params={"name": st.field})
                )
            if st.kind is not None:
                found += check_formula(
                    pack, template, st.kind, path, entry_fields=entry_fields, extra=defined
                )
            for arg in (st.amount, st.minutes):
                if arg is not None:
                    found += check_formula(
                        pack,
                        template,
                        arg,
                        path,
                        entry_fields=entry_fields,
                        extra=defined,
                        dice=True,
                    )
            if st.formula is not None and st.field is not None:
                # 被修正的推导值自己的名字指带着这条修正的角色的值，其余名字取使用者
                found += check_formula(
                    pack,
                    template,
                    st.formula,
                    path,
                    entry_fields=entry_fields,
                    extra=[st.field, *defined],
                )
            at(st.line, found)

    walk(nodes)
    return problems


def check_config(
    pack: RulePack,
    template: EntityTemplate,
    g: GroupDef | None,
    text: str,
    path: str,
    entry_fields: list[str],
    script: str = "",
) -> list[Problem]:
    """技能设置：名字和值的类型、分组允不允许（范围形状、设置物、施放时间和冷却），各个公式。问题带 line。"""
    try:
        cfg = skillconfig.read_config(text, script)
    except f.FormulaError as e:
        return [Problem(code=e.code, path=path, params={"formula": text, **e.params})]
    problems: list[Problem] = []
    # 写定的参数：只能是这个条目的参数（不是列）；不是的就是写错了的设置项
    columns = {x.name for x in g.fields} if g is not None else set[str]()
    params = [x for x in entry_fields if x not in columns]
    lines = {s.name: s.line for s in skillconfig.settings(text, script)}
    for name in cfg.fixed:
        if name not in params:
            problems.append(
                Problem(
                    code="config.unknown_key",
                    path=path,
                    params={"formula": text, "name": name, "line": lines.get(name, 1)},
                )
            )
    for line, name, formula in skillconfig.formulas(text, script):
        if name in cfg.fixed and name not in params:
            continue
        extra = skillconfig.HIT_VARS if name == "hit" else skillconfig.CONFIG_VARS
        found = check_formula(pack, template, formula, path, entry_fields=entry_fields, extra=extra)
        problems += [p.model_copy(update={"params": {**p.params, "line": line}}) for p in found]
    if g is not None:
        settings = {s.name: s.line for s in skillconfig.settings(text, script)}

        def off(name: str, code: str) -> None:
            problems.append(
                Problem(
                    code=code,
                    path=path,
                    params={"name": name, "line": settings.get(name, 1)},
                )
            )

        if cfg.shape is not None and cfg.shape.kind not in g.shapes.allowed:
            off("shape", "sheet.shape_not_allowed")
        if cfg.placement is not None and not g.placements:
            off("placement", "sheet.placement_not_allowed")
        if cfg.guard and cfg.aura is None:
            off("guard", "config.guard_needs_aura")
        if cfg.destroys_buildings and cfg.shape is None:
            off("destroys_buildings", "config.destroys_needs_shape")
        for key, name in [*(("check", x) for x in cfg.check), ("save", cfg.save)]:
            if name and pack.check(name) is None:
                problems.append(
                    Problem(
                        code="config.unknown_check",
                        path=path,
                        params={"name": name, "line": settings.get(key, 1)},
                    )
                )
        # 可以应对的：检定、规则包里写好的应对技能（ID 或名字），或规则包默认的应对里有的（例如一个标签）
        entries = (
            set(pack.default_reactions)
            | {
                x
                for t in pack.templates
                for g2 in t.groups
                for p in g2.presets
                for x in (p.id, p.name)
            }
            | {
                f"{p.name}{USE_SEP}{u.name}"
                for t in pack.templates
                for g2 in t.groups
                for p in g2.presets
                for u in p.uses
            }
        )
        for name in cfg.reactions or ():
            if pack.check(name) is None and name not in entries:
                problems.append(
                    Problem(
                        code="config.unknown_reaction",
                        path=path,
                        params={"name": name, "line": settings.get("reactions", 1)},
                    )
                )
        if (cfg.cast_time.strip() or cfg.cooldown.strip()) and not g.timing:
            off("cast_time" if cfg.cast_time.strip() else "cooldown", "sheet.timing_not_allowed")
    return problems


def preset_ids(tpl: EntityTemplate) -> dict[str, list[str]]:
    """模板里固定条目的 ID -> 那个分组里可以引用的列（“使用时填写”的列不能引用）。"""
    out: dict[str, list[str]] = {}
    for g in tpl.groups:
        cols = [x.name for x in g.fields]
        for p in g.presets:
            if p.id:
                out[p.id] = cols
    return out


def _check_dotted(pack: RulePack, name: str, extra: set[str]) -> str | None:
    """<模板>.x / <模板>.<条目ID>.<列> / target.x 的名字是否说得通。返回问题代码。"""
    head, *rest = name.split(".")
    if not rest or len(rest) > 2:
        return "formula.unknown_name"
    if head == "target":
        templates = list(pack.templates)
    else:
        tpl = pack.template(head)
        if tpl is None:
            return "formula.unknown_name"
        templates = [tpl]
    if rest == ["template"]:
        return None
    for tpl in templates:
        plain = known_names(pack, tpl)
        ids = preset_ids(tpl)
        if len(rest) == 1 and (rest[0] in plain or rest[0] in ids or rest[0] in extra):
            return None
        if len(rest) == 2:
            if rest[0] in ids and rest[1] in ids[rest[0]]:
                return None
            if rest[0] in extra:
                return None  # 这张卡上玩家写的条目：列在求值时再看
            group_cols = {c for g in tpl.groups for c in [x.name for x in g.fields]}
            if rest[0] in ids and rest[1] in group_cols:
                return "formula.param_not_referenceable"
    return "formula.unknown_name"


def _check_list(pack: RulePack, template: EntityTemplate | None, ref: str) -> str | None:
    """count/sum 的分组引用：[<模板>. 或 target.]分组[.列]。"""
    head, *rest = ref.split(".")
    if head == "target":
        templates = list(pack.templates)
    elif pack.template(head) is not None:
        templates = [t for t in [pack.template(head)] if t is not None]
    else:
        templates = [template] if template is not None else list(pack.templates)
        rest = [head, *rest]
    if not rest or len(rest) > 2:
        return "formula.unknown_group"
    for tpl in templates:
        g = next((x for x in tpl.groups if x.name == rest[0]), None)
        if g is None:
            continue
        if len(rest) == 1:
            return None
        col = next((x for x in g.fields if x.name == rest[1]), None)
        if col is not None:
            return None
    return "formula.unknown_group"


def _unknown_name(name: str, allowed: set[str], path: str) -> Problem:
    """未知名字；如果它其实是“名字d名字”连写的掷骰，提示在 d 两边加空格。"""
    for i, ch in enumerate(name):
        if ch in "dD" and 0 < i < len(name) - 1:
            a, b = name[:i], name[i + 1 :]
            if (a in allowed or a.isdigit()) and (b in allowed or b.isdigit()):
                return Problem(
                    code="formula.dice_needs_space",
                    path=path,
                    params={"name": name, "fixed": f"dice({a}, {b})"},
                )
    return Problem(code="formula.unknown_name", path=path, params={"name": name})


def _dupes(names: Iterable[str]) -> set[str]:
    seen: set[str] = set()
    out: set[str] = set()
    for n in names:
        (out if n in seen else seen).add(n)
    return out


def _check_field_def(
    pack: RulePack,
    tpl: EntityTemplate | None,
    fd: FieldDef,
    path: str,
    entry_fields: list[str] | None = None,
) -> list[Problem]:
    problems: list[Problem] = []
    if fd.choices and fd.kind not in ("text", "number"):
        problems.append(Problem(code="pack.choices_need_text", path=path))
    if fd.choices and fd.kind == "number":
        try:
            choices.parse(fd.choices)
        except ValueError as e:
            problems.append(
                Problem(code="pack.bad_number_choice", path=path, params={"item": str(e)})
            )
    if fd.cls == "runtime" and fd.kind not in ("text", "boolean", "formula") and fd.initial is None:
        problems.append(Problem(code="pack.runtime_needs_initial", path=path))
    for attr in ("min", "max", "initial"):
        text = getattr(fd, attr)
        if text is not None:
            problems += check_formula(pack, tpl, text, f"{path}.{attr}", entry_fields=entry_fields)
    if fd.kind == "boolean" and fd.initial is not None and fd.initial.strip():
        # 是/否的初值：True / False、0 / 1 或一个条件；别的数字和文字多半是填错了
        try:
            node = f.parse(fd.initial)
        except f.FormulaError:
            node = None
        if isinstance(node, f.Str) or (isinstance(node, f.Num) and node.value not in (0.0, 1.0)):
            problems.append(
                Problem(
                    code="pack.boolean_initial",
                    path=f"{path}.initial",
                    params={"value": fd.initial},
                )
            )
    if fd.vital and (fd.cls != "runtime" or fd.kind not in ("number", "resource")):
        problems.append(Problem(code="pack.vital_needs_runtime", path=path))
    if fd.per_minute is not None:
        if fd.cls != "runtime" or fd.kind not in ("number", "resource"):
            problems.append(Problem(code="pack.per_minute_needs_runtime", path=path))
        problems += check_formula(pack, tpl, fd.per_minute, f"{path}.per_minute")
    if fd.gain_blocked is not None:
        if fd.cls != "runtime" or fd.kind not in ("number", "resource"):
            problems.append(Problem(code="pack.gain_blocked_needs_runtime", path=path))
        problems += check_formula(pack, tpl, fd.gain_blocked, f"{path}.gain_blocked")
    return problems


def _check_group(pack: RulePack, tpl: EntityTemplate, g: GroupDef, path: str) -> list[Problem]:
    problems: list[Problem] = []
    for name in _dupes(x.name for x in g.fields):
        problems.append(Problem(code="pack.duplicate_name", path=path, params={"name": name}))
    for i, fd in enumerate(g.fields):
        if fd.cls == "runtime" and fd.kind not in ("number", "boolean"):
            # 条目的运行中会变的列：只能是数或是/否（例如护盾开着没有、还剩几发）
            problems.append(Problem(code="pack.group_runtime_kind", path=f"{path}.fields[{i}]"))
        problems += _check_field_def(
            pack, tpl, fd, f"{path}.fields[{i}]", entry_fields=[x.name for x in g.fields]
        )
    if g.max_count is not None and g.max_count < g.min_count:
        problems.append(Problem(code="pack.bad_count", path=path))
    derived = {d.name for d in tpl.derived}
    field_names = [x.name for x in tpl.fields]
    for pid in sorted(_dupes(p.id for g2 in tpl.groups for p in g2.presets if p.id)):
        problems.append(Problem(code="pack.duplicate_name", path=path, params={"name": pid}))
    for name in sorted(_dupes(p.name for p in g.presets)):
        problems.append(Problem(code="pack.duplicate_name", path=path, params={"name": name}))
    for i, p in enumerate(g.presets):
        pp = f"{path}.presets[{i}]"
        if p.when.strip():
            # 条件只看这张卡的字段：固定条目会影响推导值，条件再引用推导值就绕成圈了
            problems += check_formula(pack, None, p.when, f"{pp}.when", extra=field_names)
        problems += _check_entry(pack, tpl, g, p, derived, pp, required_fields=False)
    if g.use_templates and not g.uses:
        problems.append(Problem(code="pack.use_templates_need_uses", path=f"{path}.use_templates"))
    for i, u in enumerate(g.use_templates):
        problems += _check_use(pack, tpl, g, "", u, f"{path}.use_templates[{i}]")
    if g.reveal.strip():
        problems += check_formula(
            pack,
            tpl,
            g.reveal,
            f"{path}.reveal",
            entry_fields=[
                *(x.name for x in g.fields),
                *(p.name for p in group_params(pack, g.name)),
            ],
        )
    own = {x.name for x in tpl.fields} | derived
    for name in [x for x in g.reveal_fields if x != NAME_FIELD]:
        if name not in own:
            problems.append(
                Problem(
                    code="pack.unknown_field", path=f"{path}.reveal_fields", params={"name": name}
                )
            )
    return problems


def _check_use(
    pack: RulePack,
    tpl: EntityTemplate,
    g: GroupDef,
    base: str,
    u: EntryUse,
    path: str,
    names: list[str] | None = None,
    derived: set[str] | None = None,
) -> list[Problem]:
    """物品的一个用途：设置、脚本、只有它有的参数、开关和开着时的修正。"""
    problems: list[Problem] = []
    cols = [x.name for x in g.fields]
    names = [
        *(names or [*cols, *(p.name for p in group_params(pack, g.name))]),
        *(p.name for p in u.params),
    ]
    if not u.name.strip():
        problems.append(Problem(code="sheet.required", path=f"{path}.name"))
    elif USE_SEP in u.name:
        problems.append(Problem(code="sheet.bad_use_name", path=f"{path}.name"))
    for j, prm in enumerate(u.params):
        problems += check_param(pack, tpl, prm, f"{path}.params[{j}]", cols, names)
    config = f.merge_config(base, u.config)
    if u.script.strip():
        problems += check_script(pack, tpl, u.script, f"{path}.script", names, config)
    if u.config.strip():
        problems += check_config(pack, tpl, g, config, f"{path}.config", names, u.script)
    if (u.effects or u.bonus.strip()) and not u.toggle:
        problems.append(Problem(code="sheet.effects_need_toggle", path=path))
    fdefs = {x.name: x for x in g.fields}
    all_derived = derived if derived is not None else {d.name for d in tpl.derived}
    for j, eff in enumerate(u.effects):
        problems += _check_effect(pack, tpl, eff, fdefs, all_derived, f"{path}.effects[{j}]")
    problems += check_bonus(pack, tpl, u.bonus, f"{path}.bonus", list(fdefs), all_derived, names)
    return problems


def group_params(pack: RulePack, group: str) -> list[ParamDef]:
    """规则包里适用于这个分组的默认参数。"""
    return [p for p in pack.params if group in p.groups]


_PARAM_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def check_param(
    pack: RulePack,
    tpl: EntityTemplate | None,
    prm: ParamDef,
    path: str,
    cols: list[str],
    names: list[str],
) -> list[Problem]:
    """一个参数：名字（英文，不能和条目的列重名）、可选值、各个公式、检定、选了执行的句子。"""
    problems: list[Problem] = []
    if not _PARAM_NAME.fullmatch(prm.name) or _keyword(prm.name):
        problems.append(
            Problem(code="pack.bad_param_name", path=f"{path}.name", params={"name": prm.name})
        )
    elif prm.name in cols:
        problems.append(
            Problem(code="pack.param_name_clash", path=f"{path}.name", params={"name": prm.name})
        )
    if prm.choices:
        try:
            choices.parse(prm.choices)
        except ValueError as e:
            problems.append(
                Problem(
                    code="pack.bad_number_choice", path=f"{path}.choices", params={"item": str(e)}
                )
            )
    for attr in ("min", "max", "requires", "cooldown", "multiplier", "duration"):
        text = getattr(prm, attr)
        if text is not None and text.strip():
            problems += check_formula(pack, tpl, text, f"{path}.{attr}", entry_fields=names)
    if prm.check and pack.check(prm.check) is None:
        problems.append(
            Problem(code="config.unknown_check", path=f"{path}.check", params={"name": prm.check})
        )
    if prm.script.strip() and tpl is not None:
        problems += check_script(pack, tpl, prm.script, f"{path}.script", names)
    if prm.spends is not None and tpl is not None:
        target = next((x for x in tpl.fields if x.name == prm.spends), None)
        if target is None or target.kind not in ("number", "resource"):
            problems.append(
                Problem(
                    code="pack.unknown_spend_target",
                    path=f"{path}.spends",
                    params={"name": prm.spends},
                )
            )
    return problems


def _check_pack_params(pack: RulePack) -> list[Problem]:
    """默认参数：适用的分组要存在；在每个有这个分组的模板上检查公式。"""
    problems: list[Problem] = []
    groups = {g.name for t in pack.templates for g in t.groups}
    for i, prm in enumerate(pack.params):
        path = f"params[{i}]"
        for name in prm.groups:
            if name not in groups:
                problems.append(
                    Problem(code="pack.unknown_group", path=f"{path}.groups", params={"name": name})
                )
        for tpl in pack.templates:
            for g in tpl.groups:
                if g.name not in prm.groups:
                    continue
                cols = [x.name for x in g.fields]
                names = [*cols, *(p.name for p in group_params(pack, g.name))]
                problems += check_param(pack, tpl, prm, path, cols, names)
    for gname in sorted({g.name for t in pack.templates for g in t.groups}):
        for name in sorted(_dupes(p.name for p in group_params(pack, gname))):
            problems.append(
                Problem(code="pack.duplicate_name", path="params", params={"name": name})
            )
    return problems


def _check_template(pack: RulePack, tpl: EntityTemplate, path: str) -> list[Problem]:
    problems: list[Problem] = []
    all_names = (
        [x.name for x in tpl.fields]
        + [x.name for x in tpl.derived]
        + [x.name for x in pack.formulas]
    )
    for name in sorted(_dupes(all_names)):
        problems.append(Problem(code="pack.duplicate_name", path=path, params={"name": name}))
    for name in sorted(_dupes(g.name for g in tpl.groups)):
        problems.append(Problem(code="pack.duplicate_name", path=path, params={"name": name}))
    if tpl.on_death.strip():
        problems += check_script(pack, tpl, tpl.on_death, f"{path}.on_death", [])
    for key in ("stealth", "search"):
        text = str(getattr(tpl, key))
        if text.strip():
            problems += check_stealth(pack, tpl, text, f"{path}.{key}", key)
    if tpl.damage_taken.strip():
        problems += check_formula(
            pack, tpl, tpl.damage_taken, f"{path}.damage_taken", extra=DAMAGE_VARS
        )
    if tpl.alias_from and tpl.alias_from not in {x.name for x in tpl.fields}:
        problems.append(
            Problem(
                code="pack.unknown_field",
                path=f"{path}.alias_from",
                params={"name": tpl.alias_from},
            )
        )
    problems += budgets.check_pack(tpl, path)
    for i, b in enumerate(tpl.budgets):
        for key in ("total", "when"):
            text = str(getattr(b, key))
            if text.strip():
                problems += check_formula(pack, tpl, text, f"{path}.budgets[{i}].{key}")
    for name in [tpl.name, *(g.name for g in tpl.groups)]:
        if _keyword(name):
            problems.append(Problem(code="pack.reserved_name", path=path, params={"name": name}))
    reserved = set(CHECK_VARS)
    for name in all_names:
        if (
            name in reserved
            or name in f.FUNCTIONS
            or "." in name
            or f.is_die_name(name)
            or _keyword(name)
        ):
            problems.append(Problem(code="pack.reserved_name", path=path, params={"name": name}))
    derived = {d.name for d in tpl.derived}
    for req in REQUIRED_DERIVED:
        if req not in derived:
            problems.append(
                Problem(code="pack.missing_required_derived", path=path, params={"name": req})
            )
    app = next((x for x in tpl.fields if x.name == tpl.appearance_field), None)
    if app is None or app.kind != "text":
        problems.append(
            Problem(
                code="pack.missing_appearance", path=path, params={"name": tpl.appearance_field}
            )
        )
    hp = next((x for x in tpl.fields if x.name == HP_FIELD), None)
    if hp is None or hp.kind not in ("number", "resource") or hp.cls != "runtime":
        problems.append(Problem(code="pack.missing_hp", path=path, params={"name": HP_FIELD}))
    for i, fd in enumerate(tpl.fields):
        problems += _check_field_def(pack, tpl, fd, f"{path}.fields[{i}]")
    for i, d in enumerate(tpl.derived):
        problems += check_formula(pack, tpl, d.formula, f"{path}.derived[{i}]")
    for i, g in enumerate(tpl.groups):
        problems += _check_group(pack, tpl, g, f"{path}.groups[{i}]")
    problems += _check_cycles(pack, tpl, path)
    return problems


def _refs(text: str) -> set[str]:
    try:
        return set(f.names(f.parse(text)))
    except f.FormulaError:
        return set()  # 语法错误另有报告


def _check_cycles(pack: RulePack, tpl: EntityTemplate, path: str) -> list[Problem]:
    """推导值、命名公式、固定条目的效果之间的循环引用，不用等到算的时候才发现。

    效果公式里引用目标自己的名字表示“到上一步为止的值”，不算循环。
    """
    deps: dict[str, set[str]] = {d.name: _refs(d.formula) for d in tpl.derived}
    for x in pack.formulas:
        deps.setdefault(x.name, set()).update(_refs(x.formula))
    for g in tpl.groups:
        for preset in g.presets:
            for eff in effects_of(preset.bonus, preset.effects):
                if eff.is_mechanical and eff.target in deps:
                    assert eff.formula is not None
                    deps[eff.target] |= _refs(eff.formula) - {eff.target}
    nodes = set(deps)
    graph = {k: sorted(v & nodes) for k, v in deps.items()}
    problems: list[Problem] = []
    seen_cycles: set[frozenset[str]] = set()
    state: dict[str, int] = {}  # 1 = 正在走，2 = 走完了
    stack: list[str] = []

    def visit(n: str) -> None:
        state[n] = 1
        stack.append(n)
        for m in graph[n]:
            if state.get(m) == 1:
                loop = [*stack[stack.index(m) :], m]
                key = frozenset(loop)
                if key not in seen_cycles:
                    seen_cycles.add(key)
                    problems.append(
                        Problem(code="formula.cycle", path=path, params={"name": " -> ".join(loop)})
                    )
            elif m not in state:
                visit(m)
        stack.pop()
        state[n] = 2

    for n in sorted(graph):
        if n not in state:
            visit(n)
    return problems


def validate_pack(pack: RulePack) -> list[Problem]:
    problems: list[Problem] = []
    if not pack.templates:
        problems.append(Problem(code="pack.no_templates", path="templates"))
    for name in sorted(_dupes(t.name for t in pack.templates)):
        problems.append(
            Problem(code="pack.duplicate_name", path="templates", params={"name": name})
        )
    for name in sorted(_dupes(t.name for t in pack.tables)):
        problems.append(Problem(code="pack.duplicate_name", path="tables", params={"name": name}))
    for name in sorted(_dupes(c.name for c in pack.checks)):
        problems.append(Problem(code="pack.duplicate_name", path="checks", params={"name": name}))
    for i, x in enumerate(pack.formulas):
        problems += check_formula(
            pack, None, x.formula, f"formulas[{i}]", extra=all_field_names(pack)
        )
    for i, tpl in enumerate(pack.templates):
        problems += _check_template(pack, tpl, f"templates[{i}]")
    # 交通工具：种类不重复；公式在驾驶者身上算（名字是任一模板里的字段、推导值）
    for name in sorted(_dupes(v.kind for v in pack.vehicles)):
        problems.append(Problem(code="pack.duplicate_name", path="vehicles", params={"name": name}))
    for i, v in enumerate(pack.vehicles):
        for key in ("speed", "fly_altitude", "fly_speed", "seats", "drive", "intrinsic"):
            text = str(getattr(v, key))
            if text.strip():
                problems += check_formula(
                    pack, None, text, f"vehicles[{i}].{key}", extra=all_field_names(pack)
                )
    if not pack.player_entities:
        problems.append(Problem(code="pack.no_player_entities", path="player_entities"))
    for i, pe in enumerate(pack.player_entities):
        p = f"player_entities[{i}]"
        if pack.template(pe.template) is None:
            problems.append(
                Problem(code="pack.unknown_template", path=p, params={"name": pe.template})
            )
        if pe.min < 0 or pe.max < max(pe.min, 1):
            problems.append(Problem(code="pack.bad_count", path=p))
    for i, c in enumerate(pack.checks):
        p = f"checks[{i}]"
        problems += check_check(pack, c.config, f"{p}.config")
    for i, rule in enumerate(pack.insights):
        problems += _check_insight(pack, rule, f"insights[{i}]")
    # enable_fly 的默认高度：在各个条目上算（this.<列> 随条目而定），这里只查写法
    if pack.fly_default.strip():
        try:
            f.parse(pack.fly_default)
        except f.FormulaError as e:
            problems.append(
                Problem(
                    code=e.code,
                    path="fly_default",
                    params={"formula": pack.fly_default, **e.params},
                )
            )
    problems += _check_pack_params(pack)
    problems += _check_handbook_refs(pack)
    problems += check_lore(pack.lore)
    if problems:
        return problems
    # 结构没问题之后才验算例题，否则错误会重复
    for i in range(len(pack.samples)):
        problems += _check_sample(pack, i)
    return problems


HANDBOOK_REF = re.compile(r"\[\[([^\[\]]+)\]\]")
HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*#*\s*$")


def handbook_titles(text: str) -> set[str]:
    """规则书里的标题（去掉 Markdown 的加粗记号）。"""
    out: set[str] = set()
    for line in text.splitlines():
        m = HEADING.match(line)
        if m:
            out.add(m.group(1).replace("*", "").strip())
    return out


def _check_handbook_refs(pack: RulePack) -> list[Problem]:
    """说明里的 [[标题]] 要在规则书里有这个标题。"""
    titles = handbook_titles(pack.handbook)
    problems: list[Problem] = []

    def scan(text: str, path: str) -> None:
        for m in HANDBOOK_REF.finditer(text):
            name = m.group(1).strip()
            if name not in titles:
                problems.append(
                    Problem(code="pack.unknown_handbook_section", path=path, params={"name": name})
                )

    for ti, tpl in enumerate(pack.templates):
        tp = f"templates[{ti}]"
        scan(tpl.description, f"{tp}.description")
        for i, fd in enumerate(tpl.fields):
            scan(fd.description, f"{tp}.fields[{i}].description")
        for gi, g in enumerate(tpl.groups):
            gp = f"{tp}.groups[{gi}]"
            scan(g.description, f"{gp}.description")
            for i, fd in enumerate(g.fields):
                scan(fd.description, f"{gp}.fields[{i}].description")
            for i, p in enumerate(g.presets):
                scan(p.description, f"{gp}.presets[{i}].description")
                for j, u in enumerate(p.uses):
                    scan(u.description, f"{gp}.presets[{i}].uses[{j}].description")
            for i, u in enumerate(g.use_templates):
                scan(u.description, f"{gp}.use_templates[{i}].description")
    scan(pack.handbook, "handbook")
    return problems


def _check_insight(pack: RulePack, rule: InsightRule, path: str) -> list[Problem]:
    """看见就知道：模板要存在；字段、分组要在对象的每个模板上都有；条件在观察者身上算，target.<名字> 读对象。"""
    problems: list[Problem] = []
    if not rule.name.strip():
        problems.append(Problem(code="sheet.required", path=f"{path}.name"))
    for key in ("observers", "subjects"):
        for name in getattr(rule, key):
            if pack.template(name) is None:
                problems.append(
                    Problem(
                        code="pack.unknown_template", path=f"{path}.{key}", params={"name": name}
                    )
                )
    subjects = [t for t in pack.templates if not rule.subjects or t.name in rule.subjects]
    for name in [x for x in rule.fields if x != NAME_FIELD]:
        if any(
            name not in {x.name for x in t.fields} | {d.name for d in t.derived} for t in subjects
        ):
            problems.append(
                Problem(code="pack.unknown_field", path=f"{path}.fields", params={"name": name})
            )
    for name in rule.groups:
        if any(name not in {g.name for g in t.groups} for t in subjects):
            problems.append(
                Problem(code="pack.unknown_group", path=f"{path}.groups", params={"name": name})
            )
    if rule.when.strip():
        observers = [t for t in pack.templates if not rule.observers or t.name in rule.observers]
        tpl = observers[0] if len(observers) == 1 else None
        problems += check_formula(
            pack, tpl, rule.when, f"{path}.when", extra=all_field_names(pack) if tpl is None else ()
        )
    return problems


def check_stealth(
    pack: RulePack, tpl: EntityTemplate | None, text: str, path: str, key: str
) -> list[Problem]:
    """隐匿难度（stealth：可以用 distance、observer.<名字>）或侦查骰（search：可以用 distance，可以掷骰）。"""
    if key == "search":
        return check_formula(pack, tpl, text, path, extra=stealth.VARS, dice=True)
    try:
        text = stealth.text_as_target(text)
    except f.FormulaError as e:
        return [Problem(code=e.code, path=path, params={"formula": text, **e.params})]
    return check_formula(pack, tpl, text, path, extra=stealth.VARS)


def check_check(pack: RulePack, text: str, path: str) -> list[Problem]:
    """一个检定的代码：名字和值的类型、骰子（可以掷骰）、目标值、三个结果条件（用 roll、natural……）、对抗检定。"""
    try:
        spec = checkconfig.read_check(text)
    except f.FormulaError as e:
        return [Problem(code=e.code, path=path, params={"formula": text, **e.params})]
    lines = checkconfig.lines(text)
    problems: list[Problem] = []

    def at(key: str, found: list[Problem]) -> None:
        line = lines.get(key, 1)
        problems.extend(p.model_copy(update={"params": {**p.params, "line": line}}) for p in found)

    fields = all_field_names(pack) | set(checkconfig.SELF_NAMES)
    if not spec.dice.strip():
        at("dice", [Problem(code="pack.check_needs_dice", path=path)])
    else:
        at("dice", check_formula(pack, None, spec.dice, path, extra=fields, dice=True))
    at("target", check_formula(pack, None, spec.target, path, extra=fields))
    if not spec.success.strip() and not spec.level.strip():
        at("success", [Problem(code="pack.check_needs_success", path=path)])
    for key in ("success", "level"):
        cond = str(getattr(spec, key))
        if cond.strip():
            at(key, check_formula(pack, None, cond, path, extra=checkconfig.VARS))
    if spec.opposed_by and pack.check(spec.opposed_by) is None:
        at(
            "opposed_by",
            [Problem(code="pack.unknown_check", path=path, params={"name": spec.opposed_by})],
        )
    return problems


def all_field_names(pack: RulePack) -> set[str]:
    out: set[str] = set()
    for t in pack.templates:
        out |= {x.name for x in t.fields} | {x.name for x in t.derived}
    return out


def _check_sample(pack: RulePack, i: int) -> list[Problem]:
    sample = pack.samples[i]
    path = f"samples[{i}]"
    tpl = pack.template(sample.template)
    if tpl is None:
        return [Problem(code="pack.unknown_template", path=path, params={"name": sample.template})]
    try:
        filled = init_sheet(pack, tpl, sample.sheet)
    except f.FormulaError as e:
        return [Problem(code=e.code, path=path, params=dict(e.params))]
    problems = validate_sheet(pack, tpl, filled, creation=True)
    if problems:
        return [p.model_copy(update={"path": f"{path}.{p.path}"}) for p in problems]
    ctx = EntityContext(pack, tpl, Sheet.model_validate(filled))
    for name, expected in sorted(sample.expected.items()):
        try:
            got = ctx.derived(name).value
            if ctx.derived(name).text is not None:
                continue  # 标签集合不在例题的预期值里比
        except f.FormulaError as e:
            problems.append(Problem(code=e.code, path=f"{path}.{name}", params=dict(e.params)))
            continue
        if abs(got - expected) > 1e-6 * max(1.0, abs(expected)):
            problems.append(
                Problem(
                    code="pack.sample_mismatch",
                    path=f"{path}.{name}",
                    params={"expected": expected, "got": got},
                )
            )
    return problems


# ---------------- 角色卡 ----------------


def _check_value(
    ctx: EntityContext | None,
    fd: FieldDef,
    value: JsonValue,
    path: str,
) -> list[Problem]:
    if fd.kind == "boolean":
        if not isinstance(value, bool):
            return [Problem(code="sheet.type", path=path, params={"expected": "boolean"})]
        return []
    if fd.kind == "formula":
        if not isinstance(value, str):
            return [Problem(code="sheet.type", path=path, params={"expected": "formula"})]
        if fd.required and fd.cls == "player" and not value.strip():
            return [Problem(code="sheet.required", path=path)]
        return []  # 公式本身由 _check_formula_fields 按模板和条目校验
    if fd.kind == "text":
        if not isinstance(value, str):
            return [Problem(code="sheet.type", path=path, params={"expected": "text"})]
        if fd.choices and value not in fd.choices:
            return [Problem(code="sheet.choice", path=path, params={"value": value})]
        if fd.required and fd.cls == "player" and not value.strip():
            return [Problem(code="sheet.required", path=path)]
        return []
    if isinstance(value, bool) or not isinstance(value, int | float):
        return [Problem(code="sheet.type", path=path, params={"expected": "number"})]
    if fd.choices and fd.kind == "number":
        try:
            ok = choices.allowed(fd.choices, float(value))
        except ValueError:
            ok = True  # 可选值本身写错了：规则包校验会报
        if not ok:
            return [Problem(code="sheet.choice", path=path, params={"value": value})]
    if ctx is None:
        return []
    problems: list[Problem] = []
    try:
        if fd.min is not None and value < ctx.eval_num(fd.min):
            problems.append(
                Problem(
                    code="sheet.below_min",
                    path=path,
                    params={"value": value, "min": ctx.eval_num(fd.min)},
                )
            )
        if fd.max is not None and value > ctx.eval_num(fd.max):
            problems.append(
                Problem(
                    code="sheet.above_max",
                    path=path,
                    params={"value": value, "max": ctx.eval_num(fd.max)},
                )
            )
    except f.FormulaError as e:
        problems.append(Problem(code=e.code, path=path, params=dict(e.params)))
    return problems


def validate_sheet(
    pack: RulePack,
    tpl: EntityTemplate,
    raw: JsonValue,
    peers: Peers | None = None,
    *,
    creation: bool = False,
) -> list[Problem]:
    try:
        sheet = Sheet.model_validate(raw)
    except PydanticError as e:
        return [
            Problem(
                code="sheet.malformed",
                path=".".join(str(x) for x in err["loc"]),
                params={"msg": err["type"]},
            )
            for err in e.errors()
        ]
    problems: list[Problem] = []
    if not sheet.name.strip():
        problems.append(Problem(code="sheet.required", path="name"))
    fields = {x.name: x for x in tpl.fields}
    derived = {x.name for x in tpl.derived}
    for name in sorted(sheet.fields):
        if name in derived:
            problems.append(Problem(code="sheet.derived_not_writable", path=f"fields.{name}"))
        elif name not in fields:
            problems.append(Problem(code="sheet.unknown_field", path=f"fields.{name}"))
    for name, fd in fields.items():
        if name not in sheet.fields and (
            (fd.required and not (fd.cls == "player" and fd.initial)) or fd.cls == "runtime"
        ):
            problems.append(Problem(code="sheet.missing_field", path=f"fields.{name}"))
    groups = {g.name: g for g in tpl.groups}
    for gname in sorted(sheet.groups):
        if gname not in groups:
            problems.append(Problem(code="sheet.unknown_group", path=f"groups.{gname}"))
    # 先在没有上下文的情况下检查类型，类型都对了才能求值上下限
    for name, fd in fields.items():
        if name in sheet.fields:
            problems += _check_value(None, fd, sheet.fields[name], f"fields.{name}")
    problems += _check_formula_fields(pack, tpl, tpl.fields, sheet.fields, "", in_entry=False)
    own_ids = [e.id for entries in sheet.groups.values() for e in entries if e.id]
    for eid in sorted(_dupes([*own_ids, *preset_ids(tpl)])):
        problems.append(Problem(code="sheet.duplicate_entry_id", path="groups", params={"id": eid}))
    for g in groups.values():
        problems += _check_group_entries(pack, tpl, g, sheet, derived)
    problems += _check_preset_fields(tpl, sheet)
    problems += _check_priorities(sheet)
    for i, st in enumerate(sheet.statuses):
        if st.modifier is not None:
            problems += _check_effect(
                pack, tpl, st.modifier, None, derived, f"statuses[{i}].modifier"
            )
    if problems:
        return problems
    ctx = EntityContext(pack, tpl, sheet, peers=peers or {})
    for name, fd in fields.items():
        if name in sheet.fields:
            problems += _check_value(ctx, fd, sheet.fields[name], f"fields.{name}")
    problems += _check_active_presets(ctx, tpl, sheet)
    problems += _check_preset_edits(pack, ctx, tpl, sheet, derived)
    if creation:
        # 合计上限（属性点等）是建角的规则：玩家提交、表单预览时查；剧本的 NPC、召唤物、游戏中的状态不受它限制
        problems += budgets.check_sheet(ctx)
    if problems:
        return problems
    for d in tpl.derived:
        try:
            ctx.derived(d.name)
        except f.FormulaError as e:
            problems.append(Problem(code=e.code, path=f"derived.{d.name}", params=dict(e.params)))
    return problems


def _check_preset_fields(tpl: EntityTemplate, sheet: Sheet) -> list[Problem]:
    """玩家给固定条目填的列：分组、条目、列都要存在且是留空的列；先只查类型。"""
    problems: list[Problem] = []
    for gname, by_name in sorted(sheet.preset_fields.items()):
        g = next((x for x in tpl.groups if x.name == gname), None)
        for pname, values in sorted(by_name.items()):
            p = next((x for x in g.presets if x.name == pname), None) if g else None
            cols = {x.name: x for x in open_columns(g, p)} if g and p else {}
            if g and p:
                cols |= {x.name: x for x in g.fields if x.cls == "runtime"}
            for col, v in sorted(values.items()):
                path = f"preset_fields.{gname}.{pname}.{col}"
                fd = cols.get(col)
                if fd is None:
                    problems.append(Problem(code="sheet.unknown_field", path=path))
                else:
                    problems += _check_value(None, fd, v, path)
    return problems


def _check_active_presets(ctx: EntityContext, tpl: EntityTemplate, sheet: Sheet) -> list[Problem]:
    """按现在的填写会出现的固定条目：留空的必填列要填，值在上下限和可选值之内。"""
    problems: list[Problem] = []
    active = ctx.active_presets()
    for g in tpl.groups:
        names = {e.name for e in active.get(g.name, ())}
        for p in g.presets:
            if p.name not in names:
                continue
            values = sheet.preset_fields.get(g.name, {}).get(p.name, {})
            for fd in open_columns(g, p):
                path = f"preset_fields.{g.name}.{p.name}.{fd.name}"
                if fd.name in values:
                    problems += _check_value(ctx, fd, values[fd.name], path)
                elif fd.required:
                    problems.append(Problem(code="sheet.missing_field", path=path))
    return problems


def _check_preset_edits(
    pack: RulePack, ctx: EntityContext, tpl: EntityTemplate, sheet: Sheet, derived: set[str]
) -> list[Problem]:
    """玩家改过的固定条目：条目要存在；生效的按改过以后的样子和玩家写的条目一样查。"""
    problems: list[Problem] = []
    active = ctx.active_presets()
    for gname, by_name in sorted(sheet.preset_edits.items()):
        g = next((x for x in tpl.groups if x.name == gname), None)
        for pname in sorted(by_name):
            path = f"preset_edits.{gname}.{pname}"
            if g is None or all(p.name != pname for p in g.presets):
                problems.append(Problem(code="sheet.unknown_preset", path=path))
                continue
            entry = next((e for e in active.get(gname, ()) if e.name == pname), None)
            if entry is None:
                continue  # 现在不生效（例如条件不成立了），改的内容留着、不查
            # ID 是规则包的，不按玩家起的 ID 查重名
            plain = entry.model_copy(update={"id": ""})
            problems += _check_entry(pack, tpl, g, plain, derived, path, required_fields=False)
    return problems


def _check_group_entries(
    pack: RulePack, tpl: EntityTemplate, g: GroupDef, sheet: Sheet, derived: set[str]
) -> list[Problem]:
    entries = sheet.groups.get(g.name, ())
    path = f"groups.{g.name}"
    problems: list[Problem] = []
    if len(entries) < g.min_count or (g.max_count is not None and len(entries) > g.max_count):
        problems.append(
            Problem(code="sheet.group_count", path=path, params={"count": len(entries)})
        )
    for i, entry in enumerate(entries):
        problems += _check_entry(pack, tpl, g, entry, derived, f"{path}[{i}]")
    return problems


def _check_formula_fields(
    pack: RulePack,
    tpl: EntityTemplate,
    defs: Iterable[FieldDef],
    values: dict[str, JsonValue],
    base: str,
    *,
    in_entry: bool,
    params: Iterable[str] = (),
) -> list[Problem]:
    """掷骰公式字段的值：语法、引用的名字（条目里可以用 this.<字段> 和这次使用的参数），允许掷骰。"""
    defs = list(defs)
    entry_fields = [*(x.name for x in defs), *params] if in_entry else None
    problems: list[Problem] = []
    for fd in defs:
        v = values.get(fd.name)
        if fd.kind != "formula" or not isinstance(v, str) or not v.strip():
            continue
        path = f"{base}.fields.{fd.name}" if base else f"fields.{fd.name}"
        problems += check_formula(pack, tpl, v, path, entry_fields=entry_fields, dice=True)
    return problems


def _check_priorities(sheet: Sheet) -> list[Problem]:
    """玩家写的效果的 priority 可以不填（按分组、条目、写的先后算）；填了的同一张卡上不能重复。"""
    problems: list[Problem] = []
    seen: dict[int, str] = {}
    for gname, entries in sorted(sheet.groups.items()):
        for i, entry in enumerate(entries):
            for j, eff in enumerate(entry.effects):
                if not eff.is_mechanical:
                    continue
                path = f"groups.{gname}[{i}].effects[{j}].priority"
                if eff.priority is None:
                    continue
                if eff.priority in seen:
                    problems.append(
                        Problem(
                            code="sheet.effect_priority_duplicate",
                            path=path,
                            params={"priority": eff.priority, "other": seen[eff.priority]},
                        )
                    )
                else:
                    seen[eff.priority] = entry.name
    return problems


def _check_entry(
    pack: RulePack,
    tpl: EntityTemplate,
    g: GroupDef,
    entry: GroupEntry,
    derived: set[str],
    ep: str,
    *,
    required_fields: bool = True,
) -> list[Problem]:
    """一个条目：玩家写的，或规则包里的固定条目（固定条目的字段可以留空）。"""
    problems: list[Problem] = []
    fdefs = {x.name: x for x in g.fields}
    if entry.id and (not _ID.fullmatch(entry.id) or entry.id in RESERVED_IDS or _keyword(entry.id)):
        problems.append(
            Problem(code="sheet.bad_entry_id", path=f"{ep}.id", params={"id": entry.id})
        )
    elif entry.id and entry.id in known_names(pack, tpl) | {t.name for t in pack.templates}:
        problems.append(
            Problem(code="sheet.entry_id_clash", path=f"{ep}.id", params={"id": entry.id})
        )
    if not entry.name.strip():
        problems.append(Problem(code="sheet.required", path=f"{ep}.name"))
    for name in sorted(entry.fields):
        if name not in fdefs:
            problems.append(Problem(code="sheet.unknown_field", path=f"{ep}.fields.{name}"))
    for name, fd in fdefs.items():
        if name in entry.fields:
            problems += _check_value(None, fd, entry.fields[name], f"{ep}.fields.{name}")
        elif fd.required and required_fields and fd.cls != "runtime" and not fd.initial:
            problems.append(Problem(code="sheet.missing_field", path=f"{ep}.fields.{name}"))
    problems += _check_formula_fields(
        pack,
        tpl,
        g.fields,
        entry.fields,
        ep,
        in_entry=True,
        params=[*(p.name for p in group_params(pack, g.name)), *(p.name for p in entry.params)],
    )
    if (entry.effects or entry.bonus.strip()) and not g.effects:
        problems.append(Problem(code="sheet.effects_not_allowed", path=ep))
    # 公式和脚本里 this.<名字>：条目的列，加上这次使用的参数（默认的 + 条目上加的）
    names = [*fdefs, *(p.name for p in group_params(pack, g.name)), *(p.name for p in entry.params)]
    for j, prm in enumerate(entry.params):
        problems += check_param(pack, tpl, prm, f"{ep}.params[{j}]", list(fdefs), names)
    if g.uses and (entry.config.strip() or entry.script.strip()):
        # 物品本身不能直接用，只能用它的用途
        problems.append(Problem(code="sheet.item_not_usable", path=ep))
    if entry.script.strip():
        problems += check_script(pack, tpl, entry.script, f"{ep}.script", names, entry.config)
    for j, eff in enumerate(entry.effects):
        problems += _check_effect(pack, tpl, eff, fdefs, derived, f"{ep}.effects[{j}]")
    problems += check_bonus(pack, tpl, entry.bonus, f"{ep}.bonus", list(fdefs), derived, names)
    if entry.config.strip():
        problems += check_config(pack, tpl, g, entry.config, f"{ep}.config", names, entry.script)
    for name in sorted(_dupes(u.name for u in entry.uses)):
        problems.append(Problem(code="sheet.duplicate_use", path=ep, params={"name": name}))
    if entry.uses and not g.uses:
        problems.append(Problem(code="sheet.uses_not_allowed", path=ep))
    for j, u in enumerate(entry.uses):
        problems += _check_use(pack, tpl, g, entry.config, u, f"{ep}.uses[{j}]", names, derived)
    return problems


def check_bonus(
    pack: RulePack,
    tpl: EntityTemplate,
    text: str,
    path: str,
    entry_fields: list[str],
    derived: set[str] | None = None,
    params: Sequence[str] = (),
) -> list[Problem]:
    """常驻加成的代码：语法，每条改的是不是能加成的数值（推导值或数值字段），公式里的名字。问题带 line。
    params：这一条的参数。参数是每次用的时候才定的，常驻加成一直生效、不在哪次使用里，所以不能用。"""
    if not text.strip():
        return []
    try:
        lines = f.parse_bonus(text)
    except f.FormulaError as e:
        return [Problem(code=e.code, path=path, params={"formula": text, **e.params})]
    fdefs = {x: FieldDef(name=x, kind="number") for x in entry_fields}
    names = derived if derived is not None else {d.name for d in tpl.derived}
    problems: list[Problem] = []
    for b in lines:
        if b.target is None:
            continue
        try:
            used = f.names(f.parse(b.formula)) if b.formula else set[str]()
        except f.FormulaError:
            used = set[str]()  # 语法错由下面的公式检查报
        bad = sorted(p for p in params if f"this.{p}" in used and p not in entry_fields)
        if bad:
            problems.append(
                Problem(code="bonus.no_param", path=path, params={"line": b.line, "name": bad[0]})
            )
            continue
        eff = Effect(description=b.description, target=b.target, formula=b.formula)
        found = _check_effect(pack, tpl, eff, fdefs, names, path)
        problems += [p.model_copy(update={"params": {**p.params, "line": b.line}}) for p in found]
    return problems


def _check_effect(
    pack: RulePack,
    tpl: EntityTemplate,
    eff: Effect,
    entry_fields: dict[str, FieldDef] | None,
    derived: set[str],
    path: str,
) -> list[Problem]:
    if eff.target is None and eff.formula is None:
        if not eff.description.strip():
            return [Problem(code="sheet.effect_empty", path=path)]
        return []
    if eff.target is None or eff.formula is None:
        return [Problem(code="sheet.effect_incomplete", path=path)]
    problems: list[Problem] = []
    numeric = {x.name for x in tpl.fields if x.cls == "player" and x.kind in ("number", "boolean")}
    on_entry = entry_fields is None and "." in eff.target  # 状态：<条目名>.<列>
    if eff.target not in derived and eff.target not in numeric and not on_entry:
        problems.append(Problem(code="sheet.effect_target", path=path, params={"name": eff.target}))
    if on_entry:
        return problems  # 限时修正的公式是技能脚本冻结好的
    problems += check_formula(
        pack,
        tpl,
        eff.formula,
        f"{path}.formula",
        entry_fields=list(entry_fields) if entry_fields is not None else None,
    )
    return problems
