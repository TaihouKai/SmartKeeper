"""角色卡的辅助操作。"""

from __future__ import annotations

import copy
from typing import cast

from pydantic import JsonValue
from pydantic import ValidationError as PydanticError

from smartkeeper.contracts import EntityTemplate, Peers, RulePack, Sheet
from smartkeeper.rules.evaluator import EntityContext


def known_fields_only(tpl: EntityTemplate, raw: JsonValue) -> JsonValue:
    """去掉模板里已经没有的字段（规则书改版删掉的）。卡是旧版规则书下建的、存的也照样能用。"""
    if not isinstance(raw, dict) or not isinstance(raw.get("fields"), dict):
        return raw
    known = {x.name for x in tpl.fields}
    fields = cast(dict[str, JsonValue], raw["fields"])
    return {**raw, "fields": {k: v for k, v in fields.items() if k in known}}


def init_sheet(
    pack: RulePack, tpl: EntityTemplate, raw: JsonValue, peers: Peers | None = None
) -> JsonValue:
    """补上运行值的初值，没填的“是/否”字段补成否。初值公式可以引用推导值和玩家填写的字段。

    卡的结构不合法时原样返回，由 validate_sheet 报告问题。
    """
    if not isinstance(raw, dict):
        return raw
    out = copy.deepcopy(raw)
    fields = out.setdefault("fields", {})
    if not isinstance(fields, dict):
        return out
    try:
        sheet = Sheet.model_validate(out)
    except PydanticError:
        return out
    for fd in tpl.fields:
        if fd.kind == "boolean" and fd.name not in fields and fd.initial is None:
            fields[fd.name] = False
    sheet = Sheet.model_validate(out)
    ctx = EntityContext(pack, tpl, sheet, peers=peers or {})
    for fd in tpl.fields:
        if fd.cls != "runtime" or fd.name in fields:
            continue
        if fd.initial is None:
            fields[fd.name] = ""
        else:
            v = ctx.eval(fd.initial)
            fields[fd.name] = (v != 0 and v != "") if fd.kind == "boolean" else v
    return out
