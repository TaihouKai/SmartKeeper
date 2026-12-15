from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field


@dataclass(frozen=True)
class KPConfig:
    """KP 管线的配置。用哪套模型按局选，不在这里（见 KP 的 models）。"""

    writer_concurrency: int = 4  # 反馈撰写的最大并行数
    max_retries: int = 2  # JSON 解析或校验失败后的重试次数
    recent_rounds: int = 3  # 裁定上下文里放原文的最近轮数
    history_events: int = 300  # 玩家视图最多放多少条事件
    recall_limit: int = 40  # 裁定上下文里从故事账本回想的旧事最多几件
    claim_chunk_events: int = 400  # 声明核对时玩家视图每段的事件数
    leak_check: bool = True  # 每份反馈过模型泄密检查（确定性的检查总是做）
    rolling_summary: bool = True  # 每轮发布后更新滚动摘要
    ledger: bool = True  # 每轮发布后由记账员把这一回合记进故事账本
    foresee: bool = True  # 记账之后由后果推演从新记下的事推出后果
    deliberate: bool = True  # 裁定前替这回合要紧的 NPC 先想好盘算（和规划检定同时跑）
    # 设定图谱：给裁定的设定最多多少字（内核按这个裁，放不下的不给）；按文字认出几个节点就停（None 是不限）；
    # 提到过的节点不再提起时还算数几回合
    setting_chars: int = 4000
    setting_most: int | None = None
    setting_turns: int = 3
    # 别的调用按文字取的设定：按剧本和角色卡取的一层整局不变，放在上下文的固定部分；按这次的文字取的一层另算
    setting_game_chars: int = 6000
    setting_said_chars: int = 3000
    # 按意思读设定（叙事内核 touch）：每段文字（玩家写的、裁定、剧本、角色卡）另发一次请求，说出它没写名字却
    # 牵涉到的设定、名字出现了却是别的意思的；同一段文字只读一次。关掉就只按名字认。玩家写的文字最多把故事里
    # 几场交手（先例）列为候选（先例只经这条路进来）
    setting_touch: bool = True
    setting_touch_fights: int = 8
    # 裁定交上来以后，审查拿它对照这段时间里该发生的后果，该演没演的提醒裁定改，最多几次（之后照收）
    review_rounds: int = 2
    # 界面翻译表（语言 -> 键 -> 文字）：审核角色卡时把技能代码写成句子用其中的 ex.*；空的话不给效果说明
    messages: Mapping[str, Mapping[str, str]] = field(default_factory=dict[str, Mapping[str, str]])
