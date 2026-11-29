"""一局、玩家、回合的数据类型。"""

from __future__ import annotations

from typing import Literal, cast

from pydantic import Field, JsonValue, model_validator

from smartkeeper.contracts.base import Frozen
from smartkeeper.contracts.chat import ChatMessage

GameStatus = Literal["setup", "characters", "running", "ended"]
RoundStatus = Literal["collecting", "adjudicating", "review", "published"]


class LibraryCharacter(Frozen):
    """角色库里的一个角色（一整套卡，例如一个玩家要建的几张卡），属于一套规则书，和局分开存。
    设了密码的（locked），查看和使用都要密码。拿进一局时复制一份，局里的变化不写回角色库。"""

    id: str
    rulepack_id: str
    name: str
    summary: str = ""
    templates: tuple[str, ...] = ()  # 有哪些卡（模板名）
    locked: bool = False
    created_by: str = ""  # 创建者的昵称
    updated_at: str = ""


class LibraryCharacterFull(LibraryCharacter):
    sheets: JsonValue = None  # 和提交角色卡一样的格式：[{template, sheet}, ...]


class GameSettings(Frozen):
    web_search: bool = True
    kp_language: str = "zh"
    player_webhook: str | None = None
    admin_webhook: str | None = None
    # 最短回合（秒）：回合结束时刻至少是开始时刻加这么多。功能已做好，默认 0 即不生效。
    min_round_seconds: int = Field(default=0, ge=0)
    # 在首页的房间列表里列出；建角阶段任何人填个名字就能直接加入（不用邀请链接）
    lobby: bool = True
    # 反馈里氛围描写（景物、声响、空气这类不产生游戏事实的修饰）最多大约多少字；0 是不写
    narration_chars: int = Field(default=100, ge=0)
    # 这局 KP 用哪套模型（管理员建的 LLMProfile 的 id）；空的是服务器配置的默认那套
    llm_profile: str = ""

    @model_validator(mode="before")
    @classmethod
    def _drop_removed(cls, v: object) -> object:
        """已经删掉的设置（以前的“审核模式”）：旧的局里存着，读的时候丢掉。"""
        if not isinstance(v, dict):
            return v
        d = cast(dict[str, object], v)
        return {k: x for k, x in d.items() if k != "review_mode"}


class GameConfig(Frozen):
    name: str
    rulepack_id: str
    rulepack_version: int
    map_id: str | None = None
    scenario_public: str = ""
    scenario_kp: str = ""
    scenario: str | None = None  # 剧本的名字（资料里的目录名），存档按它认“同一个剧本”
    settings: GameSettings = GameSettings()


class Game(Frozen):
    id: str
    name: str
    status: GameStatus
    rulepack_id: str
    rulepack_version: int
    map_id: str | None
    scenario_public: str
    scenario_kp: str
    settings: GameSettings
    current_round: int  # 0 表示尚未开场
    scenario: str | None = None  # 剧本的名字；很早建的局没记，是 None


class Player(Frozen):
    id: str
    game_id: str
    display_name: str
    ui_language: str = "zh"
    active: bool = True  # 邀请作废后为 False


class Round(Frozen):
    game_id: str
    no: int
    status: RoundStatus
    started_second: int  # 游戏内时刻（秒）
    ended_second: int | None = None  # 结算开始时由引擎定下的结束时刻
    forced: bool = False
    submitted: tuple[str, ...] = ()  # 结算时已提交行动的玩家
    draft: dict[str, JsonValue] | None = None  # 待审核的裁定与反馈草稿
    snapshot: dict[str, JsonValue] | None = None  # 发布后的世界状态快照


class Identity(Frozen):
    id: str
    name: str
    description: str = ""


class IdentityRules(Frozen):
    mode: Literal["draw", "choose"] = "draw"
    options: tuple[Identity, ...] = ()


class SavePlayer(Frozen):
    """存档里的一个玩家（座位）。"""

    id: str
    display_name: str
    active: bool = True


class SaveInfo(Frozen):
    """一个存档（像虚拟机的快照）：一局在某一刻的全部内容。可以加载到同规则、同剧本的任何一局。

    before_load 不是 None 的是自动存档：加载名叫 before_load 的存档之前，把被覆盖的那一局先存一份。"""

    id: str
    name: str
    created_at: str
    before_load: str | None = None
    source_game_id: str
    source_game_name: str
    rulepack_id: str
    rulepack_version: int
    map_id: str | None
    scenario: str | None
    status: GameStatus
    current_round: int
    game_seconds: int
    players: tuple[SavePlayer, ...] = ()


class NewSeat(Frozen):
    """加载存档时新建的座位：明文 token 只在这时给一次。"""

    player_id: str
    display_name: str
    token: str


class LoadResult(Frozen):
    game: Game
    seats: tuple[NewSeat, ...] = ()
    # 存档里的闲聊，已经换成目标局的玩家（由 web 写回闲聊模块）
    chat: tuple[ChatMessage, ...] = ()
