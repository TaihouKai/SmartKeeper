"""管理台的存档接口：存下一局，新建一局把存档加载进去；新座位拿到加入链接，接着玩，私聊也在。"""

from __future__ import annotations

from tests.web.conftest import Site, setup_game
from tests.web.test_api import start


def test_save_then_start_a_new_game_from_it(site: Site) -> None:
    a = site.admin
    game_id, (p1, p2) = setup_game(site)
    start(site, game_id)
    peer = p1.get("/api/chat/peers").json()[0]["player_id"]
    assert (
        p1.post("/api/chat", json={"to": peer, "text": "see you at the bridge"}).status_code == 200
    )
    echo = p1.post("/api/action/parse", json={"text": "我四处看看"}).json()
    assert p1.post("/api/action", json={"parse_id": echo["parse_id"]}).status_code == 200

    save = a.post(f"/api/admin/games/{game_id}/saves", json={"name": "first night"}).json()
    assert save["name"] == "first night" and save["scenario"] == "demo"
    assert save["status"] == "running" and save["current_round"] == 1
    assert [s["id"] for s in a.get("/api/admin/saves").json()] == [save["id"]]

    g = a.get(f"/api/admin/games/{game_id}").json()["game"]
    new = a.post(
        "/api/admin/games",
        json={
            "name": "replay",
            "rulepack_id": g["rulepack_id"],
            "rulepack_version": save["rulepack_version"],
            "map_id": save["map_id"],
            "scenario": "demo",
        },
    ).json()
    assert new["scenario"] == "demo"
    out = a.post(f"/api/admin/games/{new['id']}/load", json={"save_id": save["id"], "seats": {}})
    assert out.status_code == 200, out.text
    body = out.json()
    assert body["game"]["status"] == "running"
    assert sorted(s["display_name"] for s in body["seats"]) == ["P0", "P1"]
    # 新建的空局不用自动存档
    assert len(a.get("/api/admin/saves").json()) == 1

    # 拿新链接进来的 P0：在新的一局里，已经交过这一轮的行动，私聊还在
    seat = next(s for s in body["seats"] if s["display_name"] == "P0")
    c = site.client()
    r = c.get(seat["url"].replace("http://testserver", ""), follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/g/{new['id']}"
    assert c.get("/api/status").json()["me"] == "submitted"
    assert "see you at the bridge" in c.get("/api/chat").text
    # 原来的玩家在原来的局里照常
    assert p2.get("/api/status").json()["me"] == "act"

    # 再存一次、加载回原来那一局：原来那一局先自动存了一份，再被覆盖
    again = a.post(f"/api/admin/games/{new['id']}/saves", json={"name": "replay save"}).json()
    players = {
        p["display_name"]: p["id"] for p in a.get(f"/api/admin/games/{game_id}").json()["players"]
    }
    seats = {p["id"]: players[p["display_name"]] for p in again["players"]}
    assert (
        a.post(
            f"/api/admin/games/{game_id}/load", json={"save_id": again["id"], "seats": seats}
        ).status_code
        == 200
    )
    autos = [s for s in a.get("/api/admin/saves").json() if s["before_load"] == "replay save"]
    assert len(autos) == 1 and autos[0]["source_game_id"] == game_id
    # 原来的链接还能用（同一个座位接手）
    assert p1.get("/api/status").json()["me"] == "submitted"
    assert a.delete(f"/api/admin/saves/{autos[0]['id']}").status_code == 200
