"""World 接口的实现：世界状态的折叠、校验与状态到期。"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import cast

from pydantic import JsonValue
from pydantic import ValidationError as PydanticError

from smartkeeper.contracts import (
    Activity,
    NamedPlace,
    PatchOp,
    Placement,
    Problem,
    RulePack,
    Rules,
    State,
    ValidationFailed,
    Vehicle,
)
from smartkeeper.world.patch import PatchError, apply_patch

TOP_LEVEL = (
    "game_seconds",
    "activities",
    "placements",
    "map",
    "controls",
    "entities",
    "map_changes",
    "clues",
    "flags",
    "kp_notes",
    "clock",  # 游戏开始那一刻是一天里的第几秒（剧本的起始时刻）；公式里的 time / day 由它算
    "places",  # 起了名字的地点：id -> NamedPlace
)
# 后来加的、可以没有的（老的局和存档里没有，缺了按空的算）
OPTIONAL = (
    "vehicles",  # 交通工具：id -> Vehicle
    "rides",  # 谁坐在谁开的交通工具上：乘客实体 id -> 驾驶者实体 id
    "ride_offers",  # 等盟友同意的上车邀请：乘客实体 id -> 驾驶者实体 id
    "falling",  # 正在坠落的：实体 id -> {since, height, response}
)


def _obj(v: JsonValue) -> dict[str, JsonValue] | None:
    return cast(dict[str, JsonValue], v) if isinstance(v, dict) else None


def _num(v: JsonValue) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool)


def _peers(state: State, entity_id: str) -> dict[str, JsonValue | None]:
    """同一个玩家控制的其他实体：模板名 -> 角色卡（同一模板不止一个时为 None）。"""
    ents = _obj(state.get("entities")) or {}
    for ctl in (_obj(state.get("controls")) or {}).values():
        mine = [str(e) for e in ctl] if isinstance(ctl, list) else []
        if entity_id not in mine:
            continue
        out: dict[str, JsonValue | None] = {}
        for other in mine:
            if other != entity_id:
                tpl = str((_obj(ents.get(other)) or {}).get("template", ""))
                out[tpl] = None if tpl in out else (_obj(ents.get(other)) or {}).get("sheet")
        return out
    return {}


class WorldService:
    def __init__(self, rules: Rules) -> None:
        self._rules = rules

    def initial_state(self, map_id: str | None) -> State:
        return {
            "game_seconds": 0,
            "activities": {},
            "placements": {},
            "map": map_id,
            "controls": {},
            "entities": {},
            "map_changes": [],
            "clues": {},
            "flags": {},
            "kp_notes": "",
            "clock": 0,
            "places": {},
            "vehicles": {},
            "rides": {},
            "ride_offers": {},
        }

    @staticmethod
    def _validate_vehicles(state: State, entities: dict[str, JsonValue]) -> list[Problem]:
        problems: list[Problem] = []
        vehicles = _obj(state.get("vehicles", {}))
        if vehicles is None:
            return [Problem(code="state.type", path="/vehicles")]
        for vid, raw in sorted(vehicles.items()):
            try:
                v = Vehicle.model_validate(raw)
            except PydanticError:
                problems.append(Problem(code="state.bad_vehicle", path=f"/vehicles/{vid}"))
                continue
            if v.driver is not None and v.driver not in entities:
                problems.append(
                    Problem(code="state.unknown_entity", path=f"/vehicles/{vid}/driver")
                )
        for key in ("rides", "ride_offers"):
            table = _obj(state.get(key, {}))
            if table is None:
                problems.append(Problem(code="state.type", path=f"/{key}"))
                continue
            for p, d in sorted(table.items()):
                if p not in entities or not isinstance(d, str) or d not in entities or d == p:
                    problems.append(Problem(code="state.bad_ride", path=f"/{key}/{p}"))
        falling = _obj(state.get("falling", {}))
        if falling is None:
            problems.append(Problem(code="state.type", path="/falling"))
        else:
            for eid in sorted(falling):
                if eid not in entities:
                    problems.append(Problem(code="state.unknown_entity", path=f"/falling/{eid}"))
        return problems

    def apply(self, state: State, ops: Sequence[PatchOp]) -> State:
        try:
            out = apply_patch(state, ops)
        except PatchError as e:
            raise ValidationFailed("patch.failed", [Problem(code=e.code, path=e.path)]) from e
        obj = _obj(out)
        if obj is None:
            raise ValidationFailed("patch.failed", [Problem(code="state.not_object")])
        return obj

    def validate(self, state: State, pack: RulePack) -> list[Problem]:
        problems: list[Problem] = []
        for key in state:
            if key not in TOP_LEVEL and key not in OPTIONAL:
                problems.append(Problem(code="state.unknown_key", path=f"/{key}"))
        for key in TOP_LEVEL:
            if key not in state:
                problems.append(Problem(code="state.missing_key", path=f"/{key}"))
        if problems:
            return problems
        if not isinstance(state["game_seconds"], int) or isinstance(state["game_seconds"], bool):
            problems.append(Problem(code="state.type", path="/game_seconds"))
        if not isinstance(state["kp_notes"], str):
            problems.append(Problem(code="state.type", path="/kp_notes"))
        if not isinstance(state["clock"], int) or isinstance(state["clock"], bool):
            problems.append(Problem(code="state.type", path="/clock"))
        for key in ("clues", "flags"):
            if _obj(state[key]) is None:
                problems.append(Problem(code="state.type", path=f"/{key}"))
        if not isinstance(state["map_changes"], list):
            problems.append(Problem(code="state.type", path="/map_changes"))
        entities = _obj(state["entities"])
        if entities is None:
            return [*problems, Problem(code="state.type", path="/entities")]
        for eid, ent in sorted(entities.items()):
            problems += self._validate_entity(eid, ent, pack, _peers(state, eid))
        problems += self._validate_activities(state["activities"], entities)
        named = _obj(state["places"])
        if named is None:
            problems.append(Problem(code="state.type", path="/places"))
        else:
            for pid, raw in sorted(named.items()):
                try:
                    NamedPlace.model_validate(raw)
                except PydanticError:
                    problems.append(Problem(code="state.bad_place", path=f"/places/{pid}"))
        problems += self._validate_vehicles(state, entities)
        places = _obj(state["placements"])
        if places is None:
            problems.append(Problem(code="state.type", path="/placements"))
        else:
            for plid, raw in sorted(places.items()):
                try:
                    Placement.model_validate(raw)
                except PydanticError:
                    problems.append(Problem(code="state.bad_placement", path=f"/placements/{plid}"))
        controls = _obj(state["controls"])
        if controls is None:
            return [*problems, Problem(code="state.type", path="/controls")]
        owner: dict[str, str] = {}
        for pid, ents in sorted(controls.items()):
            if not isinstance(ents, list):
                problems.append(Problem(code="state.type", path=f"/controls/{pid}"))
                continue
            for e in ents:
                if not isinstance(e, str) or e not in entities:
                    problems.append(
                        Problem(
                            code="state.unknown_entity", path=f"/controls/{pid}", params={"id": e}
                        )
                    )
                elif e in owner:
                    problems.append(
                        Problem(
                            code="state.controlled_twice", path=f"/controls/{pid}", params={"id": e}
                        )
                    )
                else:
                    owner[e] = pid
        return problems

    def _validate_entity(
        self, eid: str, raw: JsonValue, pack: RulePack, peers: dict[str, JsonValue | None]
    ) -> list[Problem]:
        base = f"/entities/{eid}"
        ent = _obj(raw)
        if ent is None:
            return [Problem(code="state.type", path=base)]
        problems: list[Problem] = []
        for key in ent:
            if key not in (
                "template",
                "pos",
                "inside",
                "sheet",
                "detected_by",
                "summoned",
                "seen_at",
                "death",
            ):
                problems.append(Problem(code="state.unknown_key", path=f"{base}/{key}"))
        template = ent.get("template")
        if not isinstance(template, str) or pack.template(template) is None:
            return [*problems, Problem(code="state.unknown_template", path=f"{base}/template")]
        pos = ent.get("pos")
        if pos is not None:
            p = _obj(pos)
            if p is None or set(p) != {"x", "y", "z"} or not all(_num(v) for v in p.values()):
                problems.append(Problem(code="state.bad_pos", path=f"{base}/pos"))
        inside = ent.get("inside")
        if inside is not None and not isinstance(inside, str):
            problems.append(Problem(code="state.type", path=f"{base}/inside"))
        seen = ent.get("detected_by")
        if seen is not None and not (
            isinstance(seen, list) and all(isinstance(x, str) for x in seen)
        ):
            # 隐匿的角色：已经发现了它的观察者
            problems.append(Problem(code="state.type", path=f"{base}/detected_by"))
        stamps = ent.get("seen_at")
        if stamps is not None and not (
            isinstance(stamps, dict)
            and all(isinstance(v, int) and not isinstance(v, bool) for v in stamps.values())
        ):
            # 各方最近一次掌握这个实体位置的游戏内秒（见 engine 的 sightings）
            problems.append(Problem(code="state.type", path=f"{base}/seen_at"))
        death = _obj(ent.get("death"))
        known = death.get("known") if death is not None else None
        if ent.get("death") is not None and not (
            death is not None
            and isinstance(death.get("at"), int)
            and isinstance(known, list)
            and all(isinstance(x, str) for x in known)
        ):
            # 死讯：什么时候死的、一定知道的玩家（见 engine 的 sightings）
            problems.append(Problem(code="state.type", path=f"{base}/death"))
        summoned = ent.get("summoned")
        if summoned is not None and not (
            isinstance(summoned, dict)
            and isinstance(summoned.get("by"), str)
            and (summoned.get("until") is None or _num(summoned.get("until")))
        ):
            # 召唤出来的角色：谁召唤的、存在到游戏内第几秒（None 是一直在）
            problems.append(Problem(code="state.type", path=f"{base}/summoned"))
        for p in self._rules.validate_sheet(pack, template, ent.get("sheet"), peers):
            path = "/" + p.path.replace(".", "/") if p.path else ""
            problems.append(p.model_copy(update={"path": f"{base}/sheet{path}"}))
        return problems

    def _validate_activities(self, raw: JsonValue, entities: dict[str, JsonValue]) -> list[Problem]:
        acts = _obj(raw)
        if acts is None:
            return [Problem(code="state.type", path="/activities")]
        problems: list[Problem] = []
        for eid, a in sorted(acts.items()):
            path = f"/activities/{eid}"
            if eid not in entities:
                problems.append(Problem(code="state.unknown_entity", path=path, params={"id": eid}))
            try:
                act = Activity.model_validate(a)
            except PydanticError:
                problems.append(Problem(code="state.bad_activity", path=path))
                continue
            if act.end < act.start:
                problems.append(Problem(code="state.bad_activity", path=path))
        return problems

    def expire(self, state: State, now_second: int) -> list[PatchOp]:
        ops: list[PatchOp] = []
        entities = _obj(state.get("entities")) or {}
        for eid, raw in sorted(entities.items()):
            sheet = _obj((_obj(raw) or {}).get("sheet"))
            statuses = (sheet or {}).get("statuses")
            if not isinstance(statuses, list):
                continue
            # 从后往前删，下标才不会错位
            for i in range(len(statuses) - 1, -1, -1):
                st = _obj(statuses[i]) or {}
                exp = st.get("expires_at")
                if _num(exp) and cast(float, exp) <= now_second:
                    ops.append(PatchOp(op="remove", path=f"/entities/{eid}/sheet/statuses/{i}"))
        return ops

    def canonical(self, state: State) -> str:
        return json.dumps(state, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
