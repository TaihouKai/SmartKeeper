"""常驻加成：代码（GroupEntry.bonus / EntryUse.bonus）编译成一串修正。旧格式的 effects 列表接在后面。"""

from __future__ import annotations

import functools

from smartkeeper import lang as f
from smartkeeper.contracts import Effect
from smartkeeper.rules.skillconfig import read_config


@functools.lru_cache(maxsize=2048)
def compile_bonus(text: str) -> tuple[Effect, ...]:
    """写错的代码编译成空（校验会报）。"""
    if not text.strip():
        return ()
    try:
        lines = f.parse_bonus(text)
    except f.FormulaError:
        return ()
    return tuple(
        Effect(description=b.description, target=b.target, formula=b.formula) for b in lines
    )


FLY_TARGET = "fly_altitude"


@functools.lru_cache(maxsize=2048)
def fly_effects(config: str, script: str, default: str) -> tuple[Effect, ...]:
    """设置里写了 enable_fly = True 的条目：生效时飞行高度上限至少是 fly_altitude（没写就是规则包的默认公式）。
    写成一条常驻加成；设置里有 toggle（开关）的只在开着时算。几个来源各取 max，所以取最高、不叠加。"""
    try:
        cfg = read_config(config, script)
    except f.FormulaError:
        return ()
    if not cfg.enable_fly:
        return ()
    alt = cfg.fly_altitude.strip() or default.strip() or "0"
    line = f"self.{FLY_TARGET} = max(self.{FLY_TARGET}, ({alt}))"
    code = f"if {cfg.toggle}:\n    {line}\n" if cfg.toggle.strip() else line + "\n"
    return compile_bonus(code)


def effects_of(bonus: str, legacy: tuple[Effect, ...] = ()) -> tuple[Effect, ...]:
    """一个条目（或开关用途）的全部常驻加成：代码里的，加上旧格式列表里的。"""
    return (*compile_bonus(bonus), *legacy)
