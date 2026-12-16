"""从 CanonEngine 的型月设定包导入整张设定图谱，写成 setting.json（圣杯规则包的设定图谱就是它，不另外维护）。

uv run python rulepacks/grail/import_setting.py [设定包路径]

默认读同级目录 SillyTavern-CanonEngine 里最新发布版（最高的 v* 标签）的 examples/settings/typemoon.canon.json，
不读它正在改的工作目录。build.py 每次构建前也会这样刷新一次（refresh），所以 CanonEngine 发布新版后，
跑一次检查（scripts/check.py 会构建示例规则包）就跟上了；没有那个仓库时沿用现有的 setting.json。

- 概念、规律、能力、先例（设定里的裁定：这类东西碰到一起时发生过什么）和它们之间的连线原样收下；先例连到它是
  其一例的节点，内核按这些连线把先例带给是那一类、连着那条规律、有那项能力的人。
- 来源编号不收：规则包里没有设定包的来源表。总说明（basis）不收：规则包有自己的（build.py 的 SETTING_BASIS）。
- 设定包没有交手记录（原作人物打过的某一场属于故事，规则包里没有那些人物）；万一有，也不收。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
OUT = HERE / "setting.json"
CANON = HERE.parents[2] / "SillyTavern-CanonEngine"
SOURCE = "examples/settings/typemoon.canon.json"


def released_source() -> str | None:
    """CanonEngine 最新发布版里的设定包原文；没有那个仓库或读不到时 None。"""
    if not (CANON / ".git").exists():
        return None

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(CANON), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        ).stdout

    try:
        tags = git("tag", "--list", "v*", "--sort=-v:refname").split()
        return git("show", f"{tags[0]}:{SOURCE}") if tags else None
    except (OSError, subprocess.CalledProcessError):
        return None


def refresh() -> bool:
    """按 CanonEngine 最新发布版重写 setting.json；返回内容变了没有。"""
    text = released_source()
    if text is None:
        return False
    new = dump(convert(json.loads(text)))
    if OUT.exists() and OUT.read_text(encoding="utf-8") == new:
        return False
    OUT.write_text(new, encoding="utf-8", newline="\n")
    return True


def convert(pack: dict[str, Any]) -> dict[str, Any]:
    """设定包 → 规则包的设定图谱（nodes、links，另记来源版本）。"""
    s = pack["setting"]
    nodes = [
        {k: v for k, v in n.items() if k != "source_refs"}
        for n in s["nodes"]
        if n["kind"] != "fight"
    ]
    kept = {n["id"] for n in nodes}
    links = [
        {"from": x["from"], "to": x["to"], "label": x["label"]}
        for x in s["links"]
        if x["from"] in kept and x["to"] in kept
    ]
    return {
        "from": {"pack": pack["pack_id"], "version": pack["pack_version"]},
        "nodes": nodes,
        "links": links,
    }


def dump(graph: dict[str, Any]) -> str:
    """一个节点、一条连线一行，方便看 diff。"""
    lines = ["{", f'  "from": {json.dumps(graph["from"], ensure_ascii=False)},', '  "nodes": [']
    lines += [
        "    " + json.dumps(n, ensure_ascii=False) + ("," if i < len(graph["nodes"]) - 1 else "")
        for i, n in enumerate(graph["nodes"])
    ]
    lines += ["  ],", '  "links": [']
    lines += [
        "    " + json.dumps(x, ensure_ascii=False) + ("," if i < len(graph["links"]) - 1 else "")
        for i, x in enumerate(graph["links"])
    ]
    lines += ["  ]", "}"]
    return "\n".join(lines) + "\n"


def main() -> int:
    if len(sys.argv) > 1:
        pack = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    else:
        text = released_source()
        if text is None:
            print(f"no released setting pack under {CANON}")
            return 1
        pack = json.loads(text)
    graph = convert(pack)
    OUT.write_text(dump(graph), encoding="utf-8", newline="\n")
    kinds: dict[str, int] = {}
    for n in graph["nodes"]:
        kinds[n["kind"]] = kinds.get(n["kind"], 0) + 1
    print(
        f"{pack['pack_id']} {pack['pack_version']}: {len(graph['nodes'])} nodes {kinds}, "
        f"{len(graph['links'])} links"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
