"""构建随项目发的示例规则包：跑每个 rulepacks/<名字>/build.py（它们自己会先刷新上游来源，比如 CanonEngine 的设定包）。

scripts/check.py 每次都跑这一步，所以仓库里的 pack.json 总是按最新来源生成的；生成的文件有变化时列出来，跟着这次改动一起提交。
服务器启动时再把 pack.json 同步成数据库里的示例规则包（smartkeeper.rules.sync_examples）。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    failed: list[str] = []
    for build in sorted((ROOT / "rulepacks").glob("*/build.py")):
        name = build.parent.name
        if subprocess.run([sys.executable, str(build)], cwd=ROOT).returncode != 0:
            failed.append(name)
    changed = subprocess.run(
        ["git", "status", "--porcelain", "--", "rulepacks"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout.strip()
    if changed:
        print("示例规则包的文件有变化（跟着这次改动一起提交）：\n" + changed)
    if failed:
        print("构建失败：" + "、".join(failed))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
