"""技能设置的辅助：范围正中的人要跑多远才出得去。"""


def test_escape_distance_is_the_horizontal_way_out() -> None:
    from smartkeeper.rules.skillconfig import escape_distance

    assert escape_distance("sphere", {"radius": 500}) == 500
    assert escape_distance("cube", {"size": 100}) == 50
    assert escape_distance("capsule", {"length": 600, "width": 300}) == 150
    assert escape_distance("box", {"length": 600, "width": 300, "height": 10}) == 150  # 高不算
    cone = escape_distance("cone", {"length": 100, "angle": 30})
    assert cone is not None and abs(cone - 100 * 0.5 / 1.5) < 1e-9
    assert escape_distance("sphere", {}) is None
