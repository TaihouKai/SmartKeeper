"""回放出题：从一局的事件日志自动生成事实问答，对检索和声明核对跑召回率。

改 prompt 或换模型后重跑，对比前后数值。

- 正例：故事账本里每件涉及两个以上实体的事，对每个“自己的实体在里面、而且知道这件事”的玩家，
  生成一条“我以前……”的引用，期望核对结果成立；同时检查按实体问账本能想起这件事。
- 反例：从没在同一件事里一起出现过的两个实体，生成一条编造的引用，期望核对结果不成立。
"""

from __future__ import annotations

import itertools
from typing import Literal

from pydantic import BaseModel, JsonValue

from smartkeeper.engine import Engine
from smartkeeper.kp.pipeline import KP

FABRICATED = {
    "zh": "我记得 {a} 和 {b} 之前当众大吵过一架。",
    "en": "I remember {a} and {b} having a loud public fight earlier.",
}


class QuizItem(BaseModel):
    player_id: str
    claim: str
    entities: list[str]
    expected: Literal["holds", "fails"]
    event_id: str | None = None  # 账本里的那件事


class QuizReport(BaseModel):
    items: int
    positives: int
    negatives: int
    retrieval_recall: float | None
    claim_recall: float | None = None
    claim_specificity: float | None = None


def build_quiz(engine: Engine, game_id: str, max_negatives: int = 20) -> list[QuizItem]:
    lang = engine.game(game_id).settings.kp_language
    controls = {p.id: set(engine.controlled(game_id, p.id)) for p in engine.players(game_id)}
    labels = {
        p.id: {x.entity: f"@{x.label}" for x in engine.names(game_id, p.id).of_kind("own", "seen")}
        for p in engine.players(game_id)
    }
    items: list[QuizItem] = []
    together: set[frozenset[str]] = set()
    _, entries = engine.ledger(game_id)
    for ev in entries:
        if ev.get("type") != "event":
            continue
        who = sorted({x for k in ("actors", "affected") for x in _ids(ev.get(k))})
        for a, b in itertools.combinations(who, 2):
            together.add(frozenset((a, b)))
        if len(who) < 2:
            continue
        known = ev.get("knownTo", "public")
        for pid, mine in controls.items():
            if not (mine & set(who)) or (known != "public" and not (mine & set(_ids(known)))):
                continue
            items.append(
                QuizItem(
                    player_id=pid,
                    claim=("我记得：" if lang == "zh" else "I remember: ") + str(ev.get("title")),
                    entities=who,
                    expected="holds",
                    event_id=str(ev.get("id")),
                )
            )
    negatives = 0
    for pid, mine in controls.items():
        known = sorted(set(labels[pid]) - mine)
        for a, b in itertools.combinations(known, 2):
            if negatives >= max_negatives:
                break
            if frozenset((a, b)) in together:
                continue
            claim = FABRICATED.get(lang, FABRICATED["en"]).format(
                a=labels[pid][a], b=labels[pid][b]
            )
            items.append(QuizItem(player_id=pid, claim=claim, entities=[a, b], expected="fails"))
            negatives += 1
    return items


def _ids(v: JsonValue) -> list[str]:
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []


def retrieval_recall(engine: Engine, game_id: str, quiz: list[QuizItem]) -> float | None:
    """正例里，按这几个实体问账本能想起对应那件事的比例。"""
    pos = [q for q in quiz if q.expected == "holds"]
    if not pos:
        return None
    hit = 0
    for q in pos:
        got = engine.ledger_call(game_id, "query.recall", [{"about": list(q.entities)}])
        if any(isinstance(x, dict) and x.get("id") == q.event_id for x in _ids_or(got)):
            hit += 1
    return hit / len(pos)


def _ids_or(v: JsonValue) -> list[JsonValue]:
    return list(v) if isinstance(v, list) else []


def run_quiz(kp: KP, game_id: str, quiz: list[QuizItem], with_claims: bool = True) -> QuizReport:
    pos = [q for q in quiz if q.expected == "holds"]
    neg = [q for q in quiz if q.expected == "fails"]
    report = QuizReport(
        items=len(quiz),
        positives=len(pos),
        negatives=len(neg),
        retrieval_recall=retrieval_recall(kp.engine, game_id, quiz),
    )
    if not with_claims:
        return report

    def verdict(q: QuizItem) -> str:
        return kp.check_claim(game_id, q.player_id, q.claim).verdict

    if pos:
        report.claim_recall = sum(verdict(q) in ("holds", "partial") for q in pos) / len(pos)
    if neg:
        report.claim_specificity = sum(verdict(q) == "fails" for q in neg) / len(neg)
    return report
