"""一个玩家眼里的人（NameBook）：此刻只感到气息的用匿名编号，哪怕以前看见过；“他是谁”的场合用代号；
认不出的引用一律 NotFound。"""

from __future__ import annotations

import pytest

from smartkeeper.contracts import NameBook, NotFound, Persona

BOOK = NameBook(
    personas=(
        Persona(ref="r_me", entity="e_me", label="汐", kind="own"),
        Persona(ref="r_x", entity="e_x", label="红衣男", kind="seen", note="危险"),
        Persona(ref="~ab", entity="e_x", label="气息DV", kind="sensed"),
        Persona(ref="~cd", entity="e_y", label="气息KQ", kind="sensed"),
    )
)


def test_someone_you_only_sense_now_is_called_by_presence_even_with_a_nickname() -> None:
    now = BOOK.now("e_x")
    assert now is not None and now.label == "气息DV" and now.ref == "~ab"
    assert BOOK.label("e_x") == "气息DV" and BOOK.ref("e_x") == "~ab"
    who = BOOK.known_as("e_x")
    assert who is not None and who.ref == "r_x" and who.mention == "@红衣男"


def test_both_refs_lead_to_the_same_entity_and_unknown_refs_are_rejected() -> None:
    assert BOOK.entity("r_x") == BOOK.entity("~ab") == "e_x"
    with pytest.raises(NotFound):
        BOOK.entity("e_x")  # 实体编号不是引用
    with pytest.raises(NotFound):
        BOOK.entity("~zz")


def test_names_and_mentions() -> None:
    assert BOOK.label("e_me") == "汐" and BOOK.now("e_me") is not None
    assert BOOK.known_as("e_y") is None and BOOK.label("e_y") == "气息KQ"
    assert BOOK.label("e_nobody") == "?" and BOOK.ref("e_nobody", unknown="") == ""
    assert BOOK.entities() == {"e_me", "e_x", "e_y"}
    assert [p.mention for p in BOOK.personas] == ["汐", "@红衣男", "气息DV", "气息KQ"]
