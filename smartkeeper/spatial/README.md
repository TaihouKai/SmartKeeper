# `spatial`

空间查询，纯函数：输入地图、地图变化和实体位置，输出命中清单。LLM 不做空间推理。

- 依赖：`contracts`（几何计算用 Shapely）
- 接口：`ShapelySpatial` 实现 `contracts.Spatial`：`within`、`sweep`（胶囊、长方体、球、锥）、`line_of_sight`、`perceivable`、`distance`、`locate`、`in_bounds`、`inside_feature`、`feature_within`；`route`（地面路线，`route.py`：沿路走是道路网上的 A*；不沿路走、或者沿路走不通时绕开楼走最短的，`walk.py`：格子上的 Dijkstra 再拉直，穿过楼的路算通道）；`seen_spans`、`enters`、`along`（连续时间的判断，`kinetic.py`：两条分段匀速直线的轨迹什么时候看得到对方、沿轨迹什么时候进入范围、沿途经过什么，按方程的根精确求解，不取样）
- 建筑由一个或几个部件组成（`MapFeature.solids()`：有 `parts` 就是它们，没有是整栋一个），每个部件是一个柱体：先在平面上求交，再比较那一段的高度与部件的底高、顶高。挡视线、被命中、撞飞行、站在楼顶上（`roof_under`）、在楼里（`building_at`）、落脚（`surface_below`）、楼里的代表点（`building_spot`）都按部件算：裙楼顶上是楼顶，压着塔楼的那一块是塔楼里面；命中结果每栋楼一条。名字、在不在楼的轮廓里、地图上列出来按整栋。斜屋顶的每个三角面是一块顶为斜平面的实体（`Solid.plane`），视线、视野、连续时间的看见、站立都按斜面精确算；在楼顶上走见 `roofwalk.py`（不走比 `walk_slope` 陡的面、不迈高过 `step_height` 的坎）。被毁的建筑（`map_changes`）不再遮挡视线、不再被命中；`above_z` 表示只毁掉该高度以上。
- 视线：楼底闭、楼顶开——地面上的视线会被楼挡住，正好贴着楼顶的视线不算被挡。
- 感知：距离 ≤ 观察者感知半径 × 对方匿踪系数，并且有视线或在同一栋建筑内。可以是单向的。
- 简化：锥形命中建筑时用整个锥体的高度范围与建筑求交。
- 单独测试：`uv run pytest tests/spatial`（手写小地图，不导入 eventlog、world、kp、web）
