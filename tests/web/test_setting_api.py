"""规则书页面上的设定图谱：规则书总览、自己所在的局、房间列表三个入口都能翻；没有设定图谱的节点数是 0。"""

from __future__ import annotations

import json
from pathlib import Path

from tests.web.conftest import ROOT, Site, setup_game

SETTING = {
    "basis": "这个世界有魔术。",
    "nodes": [
        {
            "id": "magic",
            "kind": "concept",
            "name": "魔术",
            "aliases": ["法力回路"],
            "gist": "以魔力改变世界的技术。",
            "text": "以魔力改变世界的技术。",
            "source_refs": [],
        },
        {
            "id": "trace",
            "kind": "rule",
            "name": "魔术会留下痕迹",
            "gist": "懂行的人看得出来。",
            "text": "用过魔术的地方会残留魔力。",
            "premise": "那片土地有灵脉。",
            "source_refs": [],
        },
    ],
    "links": [{"from": "magic", "to": "trace", "label": "受制于"}],
}


def test_the_setting_graph_is_browsable_from_every_rulebook_page(site: Site) -> None:
    a = site.admin
    raw = json.loads((ROOT / "tests/fixtures/rulepack_single.json").read_text(encoding="utf-8"))
    raw["pack"]["setting"] = SETTING
    book = a.post("/api/admin/rulepacks/import", json={"text": json.dumps(raw)}).json()["pack_id"]
    visitor = site.client()
    assert visitor.get(f"/api/books/{book}").json()["setting_count"] == 2
    got = visitor.get(f"/api/books/{book}/setting").json()
    assert got["basis"] == "这个世界有魔术。"
    assert [n["name"] for n in got["nodes"]] == ["魔术", "魔术会留下痕迹"]
    assert got["nodes"][0]["aliases"] == ["法力回路"] and got["nodes"][0]["premise"] == ""
    assert got["nodes"][1]["premise"] == "那片土地有灵脉。"
    assert got["links"] == [{"source": "magic", "target": "trace", "label": "受制于"}]
    # 没有设定图谱的规则书：节点数 0，页面上不出按钮
    plain = a.post(
        "/api/admin/rulepacks/import",
        json={
            "text": Path(ROOT / "tests/fixtures/rulepack_single.json").read_text(encoding="utf-8")
        },
    ).json()["pack_id"]
    assert visitor.get(f"/api/books/{plain}").json()["setting_count"] == 0
    assert visitor.get(f"/api/books/{plain}/setting").json() == {
        "basis": "",
        "nodes": [],
        "links": [],
    }
    # 局里：玩家按座位翻；没加入的从房间列表翻
    gid, (p0, *_rest) = setup_game(site, 1)
    assert p0.get("/api/rules").json()["setting_count"] == 0
    assert p0.get("/api/rules/setting").json()["nodes"] == []
    assert visitor.get(f"/api/lobby/{gid}/rulebook").json()["setting_count"] == 0
    assert visitor.get(f"/api/lobby/{gid}/setting").json()["nodes"] == []
