"""随项目发的示例规则包：`rulepacks/<名字>/pack.json`（导入格式），服务器启动时同步进数据库。"""

from __future__ import annotations

import logging
from pathlib import Path

from smartkeeper.contracts import ValidationFailed
from smartkeeper.rules.store import SqlRulePackStore, parse_import

log = logging.getLogger("smartkeeper.rules")


def sync_examples(store: SqlRulePackStore, root: Path) -> dict[str, int]:
    """把 root 下每个 `<名字>/pack.json` 同步成一个示例规则包，返回这次新存了版本的 {名字: 版本号}。

    文件读不了或校验不过的跳过并记日志，不挡服务器启动。
    """
    saved: dict[str, int] = {}
    for path in sorted(root.glob("*/pack.json")) if root.is_dir() else []:
        name = path.parent.name
        try:
            version = store.sync_example(name, parse_import(path.read_text(encoding="utf-8")))
        except (OSError, ValidationFailed) as err:
            log.warning("example rulepack %s not synced: %s", name, err)
            continue
        if version is not None:
            saved[name] = version
            log.info("example rulepack %s saved as version %d", name, version)
    return saved
