"""存档加载到另一局时，把存档里的玩家 id 换成目标局的。"""

from __future__ import annotations

import re

# 玩家 id 是 "p" 加 8 位十六进制（见 Engine.add_player）；前后不能紧挨着字母数字，
# 这样嵌在行动编号里的（act_2_p2f65eb46_1）也换得到，别的长串里碰巧出现的不会被误换
_PLAYER_ID = re.compile(r"(?<![0-9A-Za-z])p[0-9a-f]{8}(?![0-9A-Za-z])")


def remap_players(text: str, mapping: dict[str, str]) -> str:
    """把一段（JSON）文本里出现的旧玩家 id 一次换成新的；不在 mapping 里的原样不动。"""
    return _PLAYER_ID.sub(lambda m: mapping.get(m.group(0), m.group(0)), text)
