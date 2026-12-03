# `mapdata`

真实地图导入（管理台输入地名生成、命令行）、OSM 数据的缓存、高度补全、坐标投影；地图文件的读取与校验。

- 依赖：`contracts`
- 地图文件：GeoJSON 地物集合，坐标已投影成以原点为基准的米（x 向东，y 向北）；格式见 `fileformat.py`。对局运行时只读文件，不联网。
- 输入地名生成地图（`maker.py` 的 `OsmMapMaker`，实现 `contracts.MapMaker`，设计文档 §71）：查地名（`places.py`，Nominatim）→ 几块范围（边界或周围一圈）拼起来 → 按 0.01° 的小块取 OSM 数据（`tiles.py`，有缓存用缓存）→ 转换 → 存进地图目录。后台线程里做，同一时间一个任务。联网的两个服务在 `osmhttp.py`（`HttpOsm`；测试用 `tests/fixtures/osm.py` 的假的）。
- 命令行导入：`uv run python -m smartkeeper.mapdata --bbox 南,西,北,东 --id <id> --name <名字>`，或 `--areas`（按行政区）、`--overpass-file`（用已下载的数据）。数据和服务器一样按小块取、共用缓存（`--cache-dir`，默认 `data/cache`；`--refresh` 重新下载）。`--defaults` 指定建筑默认高度的 JSON。
- 类型：每个地物可以有 `type`（这是什么地方，自由文本）。导入时取自 OSM 标签（例如 `amenity=hospital`、`building=retail`，最多两个）；有名字的医院、诊所、警察局、寺社、学校等设施另外取成地标（不是楼的一片院子也取，放在院子里的一点）。自己画的地图在地物的 properties 里写 `type`（例如“德鲁伊圣所”）。KP 用“看地图”查询挑地方时会看到它。
- 补类型：`uv run python -m smartkeeper.mapdata --enrich maps/<id>.geojson` 给已有的地图补上类型和设施地标，已有地物的形状、高度、id 一概不动（进行中的局还在用它们），写回原处或 `--out`。
- 高度补全（`heights.py`）：有 `height` 用它；否则 `building:levels × 3 米`；都没有按 `building=*` 取默认值。
- 建筑的形状（全世界通用的 OSM 标注）：普通闭合线和多边形关系（multipolygon：带天井、中庭的楼，外圈分成几段的楼）都导入，天井是洞。楼的部件（`building:part`，OSM 的“简单三维建筑”约定）归到和它重叠最多的那栋楼里，成为这栋楼的 `parts`（各自的轮廓、底高、顶高）；部件只写层数时，层高按整栋的高度 ÷ 层数算（没有就 3 米）。有部件的楼按约定实体就是部件，但实际数据常不守约定：轮廓写明的高度比最高的部件矮（裙楼画成轮廓、塔楼画成部件）时轮廓也算一块；部件没把轮廓盖满时，没盖住的地方按轮廓的高度算。不在任何楼里的部件自己算一栋。同时是别的东西的部件（例如楼顶的公园）照样也是那个东西。屋顶形状（`roof:shape`）生成斜屋顶的三角面（`roofs.py`，设计文档 §70）。
- 文件格式版本 2 多了建筑的 `parts`（部件可以带斜屋顶的三角面 `roof`）；版本 1 的文件照样能读。
- 投影（`projection.py`）：等距方位投影，往返误差远小于 1 米。
- 接口：`FileMapStore(dir)` 实现 `contracts.MapStore`；`display_geojson` 把地图转成给前端的经纬度 GeoJSON。
- 单独测试：`uv run pytest tests/mapdata`
