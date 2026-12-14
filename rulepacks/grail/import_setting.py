"""从 CanonEngine 的 FGO 资料包导入整张设定图谱，写成 setting.json（圣杯规则包的设定图谱就是它，不另外维护）。

uv run python rulepacks/grail/import_setting.py [资料包路径]

默认读同级目录 SillyTavern-CanonEngine/examples/fgo-chronicle.canon.json。

- 概念、规律、能力和它们之间的连线原样收下（来源编号不收：规则包里没有资料包的来源表）。
- 先例在资料包里靠参与者（who，资料包里的人物）带进对抗；规则包没有那些人物，所以改成“是哪类交手”的连线：
  先例连到它是其一例的节点（和内核的算法一样：先例自己连着的，加上参与者本人和他们自己的能力连着的公共节点），
  不写参与者和事件编号。内核按这些连线给对抗找“别人的同类交手”。哪类也算不出来的先例带不进任何对抗，不收。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
DEFAULT = HERE.parents[2] / "SillyTavern-CanonEngine" / "examples" / "fgo-chronicle.canon.json"
OUT = HERE / "setting.json"
CASE_LABEL = "涉及"
SHARED = ("concept", "rule", "ability")


def convert(pack: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """资料包 → 规则包的设定图谱（nodes、links，另记来源版本）；返回图谱和丢掉的先例数。"""
    s = pack["setting"]
    nodes: dict[str, dict[str, Any]] = {n["id"]: n for n in s["nodes"]}
    shared = {i for i, n in nodes.items() if n["kind"] in SHARED and not n.get("owner")}
    # 人在设定里是什么：自己连着的公共节点，和自己的能力连着的
    are: dict[str, set[str]] = {}
    for e in pack["entities"]:
        a = e.get("aspects") or {}
        got = {x["node"] for x in a.get("setting", []) if x["node"] in shared}
        got |= {
            link["to"]
            for ab in a.get("abilities", [])
            for link in ab.get("links", [])
            if link["to"] in shared
        }
        if got:
            are[e["id"]] = got
    out_nodes: list[dict[str, Any]] = []
    case_links: list[dict[str, str]] = []
    dropped = 0
    for n in s["nodes"]:
        n = {k: v for k, v in n.items() if k != "source_refs"}
        if n["kind"] != "precedent":
            out_nodes.append(n)
            continue
        of = [link["to"] for link in s["links"] if link["from"] == n["id"] and link["to"] in shared]
        for w in n.get("who", []):
            of += sorted(are.get(w, set()))
        of = list(dict.fromkeys(of))
        if not of:
            dropped += 1
            continue
        out_nodes.append({k: v for k, v in n.items() if k not in ("who", "event_id")})
        case_links += [{"from": n["id"], "to": k, "label": CASE_LABEL} for k in of]
    kept = {n["id"] for n in out_nodes}
    links = [
        {"from": x["from"], "to": x["to"], "label": x["label"]}
        for x in s["links"]
        if x["from"] in kept and x["to"] in kept and nodes[x["from"]]["kind"] != "precedent"
    ]
    return {
        "from": {"pack": pack["pack_id"], "version": pack["pack_version"]},
        "nodes": out_nodes,
        "links": links + case_links,
    }, dropped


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
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT
    pack = json.loads(src.read_text(encoding="utf-8"))
    graph, dropped = convert(pack)
    OUT.write_text(dump(graph), encoding="utf-8", newline="\n")
    kinds: dict[str, int] = {}
    for n in graph["nodes"]:
        kinds[n["kind"]] = kinds.get(n["kind"], 0) + 1
    print(
        f"{pack['pack_id']} {pack['pack_version']}: {len(graph['nodes'])} nodes {kinds}, "
        f"{len(graph['links'])} links; {dropped} precedent(s) of no kind left out"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
