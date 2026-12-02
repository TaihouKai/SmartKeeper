"""一个玩家眼里这一局的人：他能用的每个引用对应哪个实体、怎么称呼。

发给玩家的东西里提到实体，只经过这张表（实体编号不出服务器，它可能就是真名）；
玩家发来的引用，也只经过这张表翻译回实体。
"""

from __future__ import annotations

from typing import Literal

from smartkeeper.contracts.base import Frozen
from smartkeeper.contracts.errors import NotFound

# own：自己的角色（名字）；seen：看见过的人（代号，固定，玩家能改名、写备注）；
# sensed：此刻只感到气息、没看见的人（匿名编号，每轮换一套，不给外貌和备注）
PersonaKind = Literal["own", "seen", "sensed"]


class Persona(Frozen):
    """玩家用来指代一个实体的一个身份。同一个实体可以同时有代号和匿名编号（以前看见过、此刻只感到气息），
    两者在玩家那边不挂钩：不能借代号认出气息是谁。"""

    ref: str
    entity: str
    label: str
    kind: PersonaKind
    note: str = ""

    @property
    def mention(self) -> str:
        """写进文字里的叫法：代号前面加 @（可以点），自己的角色写名字，气息写“气息XX”。"""
        return f"@{self.label}" if self.kind == "seen" else self.label


class NameBook(Frozen):
    """这一局的每个实体在某个玩家眼里是谁（见模块说明）。"""

    personas: tuple[Persona, ...] = ()

    def persona(self, ref: str) -> Persona | None:
        return next((p for p in self.personas if p.ref == ref), None)

    def entity(self, ref: str) -> str:
        """玩家发来的引用是哪个实体。不是他的引用（猜的、别人的、过期的匿名编号）抛 NotFound。"""
        p = self.persona(ref)
        if p is None:
            raise NotFound("handle.not_found")
        return p.entity

    def now(self, entity_id: str) -> Persona | None:
        """此刻怎么称呼他：只感到气息的用匿名编号（哪怕以前看见过、有代号），其余是名字或代号。不认识是 None。"""
        mine = [p for p in self.personas if p.entity == entity_id]
        return next((p for p in mine if p.kind == "sensed"), None) or next(iter(mine), None)

    def known_as(self, entity_id: str) -> Persona | None:
        """他是谁（不涉及此刻感知的场合：情报、结盟、对话）：自己的角色或代号。没见过是 None。"""
        return next(
            (p for p in self.personas if p.entity == entity_id and p.kind != "sensed"), None
        )

    def ref(self, entity_id: str, unknown: str = "?") -> str:
        p = self.now(entity_id)
        return p.ref if p is not None else unknown

    def label(self, entity_id: str, unknown: str = "?") -> str:
        p = self.now(entity_id)
        return p.label if p is not None else unknown

    def entities(self) -> frozenset[str]:
        """他能指代的实体：自己的、看见过的、此刻只感到气息的。"""
        return frozenset(p.entity for p in self.personas)

    def of_kind(self, *kinds: PersonaKind) -> tuple[Persona, ...]:
        return tuple(p for p in self.personas if p.kind in kinds)
