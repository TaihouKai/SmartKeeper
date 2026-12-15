"""事件日志的数据类型。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import JsonValue, model_validator

from smartkeeper.contracts.base import Frozen

EventType = Literal[
    "broadcast",
    "pm_kp",
    "action_declared",
    "claim_check",
    "dice_roll",
    "spatial_query",
    "adjudication",
    "state_patch",
    "feedback",
    "round_opened",
    "round_closed",
    "character_submitted",
    "character_approved",
    "character_rejected",
    "identity_assigned",
    "admin_override",
    "summary",
    "talk_invited",
    "talk_accepted",
    "talk_declined",
    "talk_message",
    "talk_ended",
    "plan_started",
    "entry_used",
    "entry_noticed",
    "instant_used",  # 当场生效的技能（例如开关灵体化）：只告诉用的玩家
    "use_refused",
    "instant_result",  # 只写了文字的小事当场出的结果（KP 写的）：只告诉这个玩家  # 行动里用的技能引擎没用成（冷却、条件、射程……）：给 KP 看原因
    "plan_done",
    "reaction_requested",
    "reaction_resolved",
    "intel_gained",
    "rolls_shown",  # 发布时告诉玩家他的角色本轮掷的骰（暗骰不算）：只给这个玩家看
    "alliance_change",
    "alliance_notice",
    # 察觉到有人在蓄力（施放时间大于 0、用在别人身上或范围的技能）：只告诉察觉到的那个玩家，不说方向和对象
    "charge_noticed",
    # 本轮察觉到蓄力的全部记录（观察者、蓄力的人、那一步）：给 KP 看，也用来不重复通知
    "charges_seen",
    # 记账员读完一回合的裁定后记进故事账本的条目（kp_only；账本只从这些事件推出来）
    "ledger_recorded",
    # NPC 在裁定前先想好的盘算（叙事内核的 deliberate；kp_only，记在这一次规划里）
    "npc_minds",
    # 审卡通过时由 KP 补上的角色卡标注（由 KP 裁定的部分、别名、设定归属）：整套卡，给作者看
    "character_annotated",
    # 一回合给裁定的设定（叙事内核 inPlay 取到的节点）和下一回合还算数的节点（inPlayAfter）；kp_only
    "setting_read",
    # 一段文字牵涉到、却没写名字的设定节点，和名字出现在文字里却是别的意思的节点（叙事内核 touch 读的）；kp_only。
    # 按文字记一次，以后读到同一段文字就用它
    "setting_touched",
]

KP = "kp"
ENGINE = "engine"
ADMIN = "admin"
PUBLIC = "public"

# 受众：玩家 id、"kp" 或 "public"。
type Audience = str


class Visibility(Frozen):
    kind: Literal["public", "players", "kp_only"]
    players: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _check(self) -> Visibility:
        if self.kind == "players" and not self.players:
            raise ValueError("players visibility needs at least one player")
        if self.kind != "players" and self.players:
            raise ValueError("only players visibility lists players")
        return self

    @staticmethod
    def public() -> Visibility:
        return Visibility(kind="public")

    @staticmethod
    def kp_only() -> Visibility:
        return Visibility(kind="kp_only")

    @staticmethod
    def to(*players: str) -> Visibility:
        return Visibility(kind="players", players=tuple(sorted(set(players))))

    def visible_to(self, audience: Audience) -> bool:
        if audience == KP:
            return True
        if self.kind == "public":
            return True
        if audience == PUBLIC:
            return False
        return self.kind == "players" and audience in self.players


class NewEvent(Frozen):
    """待追加的事件；seq、id、时间由 eventlog 分配。"""

    type: EventType
    actor: str | None
    visibility: Visibility
    payload: dict[str, JsonValue] = {}


class Event(Frozen):
    id: int
    game_id: str
    round_no: int
    seq: int
    type: EventType
    actor: str | None
    visibility: Visibility
    payload: dict[str, JsonValue]
    created_at: datetime
