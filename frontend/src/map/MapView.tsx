import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import maplibregl from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import { useI18n } from "../i18n";
import { applyChanges, circle, sphereSlices } from "./layers";
import { nearestRoad, roadSegments } from "./snap";
import { stackLabels } from "./declutter";
import type { DisplayMap, FeatureKind, MapChangeView, MarkerView, Pick, PlaceView, RouteView, SightArea, SphereView } from "./types";
import "./map.css";

export interface MapViewProps {
  map: DisplayMap;
  markers: MarkerView[];
  changes: MapChangeView[];
  onPick?: (pick: Pick) => void;
  selected?: string | null;
  height?: string;
  /** 点选的位置：插一个图钉 */
  pin?: { lon: number; lat: number } | null;
  /** 起了名字的地点：一直显示名字，点了算点选这个地点 */
  places?: PlaceView[];
  /** 把地图移到这里（key 变了才移，同一个地方可以再移一次） */
  focus?: { lon: number; lat: number; key: number } | null;
  /** 路线：正在走的和计划要走的 */
  routes?: RouteView[];
  /** 感知范围：半透明的圆罩（气息，不受墙挡） */
  spheres?: SphereView[];
  /** 视觉看得到的空间（按视线算好的，一层层）：半透明的立体 */
  sightAreas?: SightArea[];
  /** 吸附到路：点在路附近（屏幕上 SNAP_PX 像素以内）就算点在路上离得最近的那一点 */
  snap?: boolean;
  /** 叠在地图上的东西（例如操作面板） */
  children?: ReactNode;
}

const SNAP_PX = 28;

const COLORS = {
  background: "#ebe7df",
  park: "#bcd9a3",
  water: "#9cc3e6",
  road: "#ffffff",
  building: "#c9c2b6",
  buildingDestroyed: "#b3473a",
  landmark: "#7a5c2e",
  sight: "#12a39a",
  presence: "#9b4dca",
  placement: "#d0841b",
};

/** 不加载任何底图瓦片：地图组件只用本局的静态地物，完全离线。 */
const BLANK_STYLE: maplibregl.StyleSpecification = {
  version: 8,
  sources: {},
  layers: [{ id: "bg", type: "background", paint: { "background-color": COLORS.background } }],
};

/** 高处的一点（离地 z 米）在屏幕上相对它地面位置的偏移（像素）：名牌挂到这个高度。 */
function liftOffset(m: maplibregl.Map, lon: number, lat: number, z: number): [number, number] {
  const ground = m.project([lon, lat]);
  const up = m.transform.coordinatePoint(maplibregl.MercatorCoordinate.fromLngLat([lon, lat]), z);
  return [up.x - ground.x, up.y - ground.y];
}

export function MapView({ map, markers, changes, onPick, selected, height = "60vh", pin = null, places = [], focus = null, routes = [], spheres = [], sightAreas = [], snap = false, children }: MapViewProps) {
  const { t } = useI18n();
  const container = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<maplibregl.Map | null>(null);
  // 地图初始化完（图层都加好了）没有。没完时要做的更新先排队，完成时一起做。
  // 不能用“样式加载完了没有”判断：任何数据源还在后台处理时它都说没完（例如刚换了视野立体的数据），
  // 这时登记的“等 load 再做”永远等不到（load 只在打开地图时触发一次），更新就丢了
  const readyRef = useRef(false);
  const pendingRef = useRef<(() => void)[]>([]);
  const whenReady = (fn: () => void) => {
    if (readyRef.current) fn();
    else pendingRef.current.push(fn);
  };
  const markerRefs = useRef<maplibregl.Marker[]>([]);
  const pickRef = useRef(onPick);
  pickRef.current = onPick;
  const snapRef = useRef(snap);
  snapRef.current = snap;
  const roads = useMemo(() => roadSegments(map), [map]);
  const roadsRef = useRef(roads);
  roadsRef.current = roads;
  // 地物 id -> 起了名字的地点的名字（鼠标提示用；地图只建一次，所以经 ref 读最新的）
  const placeNames = useRef(new Map<string, string>());
  placeNames.current = new Map(places.filter((p) => p.feature).map((p) => [p.feature!, p.name]));

  const data = useMemo(() => applyChanges(map, changes), [map, changes]);

  // 浏览器开不了 WebGL（显卡驱动、远程桌面、一些手机浏览器）：地图的位置显示一句提示，页面其余部分照常能用
  const [failed, setFailed] = useState(false);

  // 创建地图（只在地图本身变化时重建）
  useEffect(() => {
    if (!container.current) return;
    const [w, s, e, n] = map.bounds_lonlat;
    let m: maplibregl.Map;
    try {
      m = new maplibregl.Map({
        container: container.current,
        style: BLANK_STYLE,
        bounds: [
          [w, s],
          [e, n],
        ],
        pitch: 50,
        bearing: -15,
        attributionControl: false,
        maxPitch: 75,
      });
    } catch {
      setFailed(true);
      return;
    }
    m.addControl(new maplibregl.NavigationControl({ visualizePitch: true }), "top-right");
    readyRef.current = false;
    pendingRef.current = [];
    m.on("load", () => {
      m.addSource("features", { type: "geojson", data, promoteId: "id" });
      m.addLayer({
        id: "park",
        type: "fill",
        source: "features",
        filter: ["==", ["get", "kind"], "park"],
        paint: { "fill-color": COLORS.park },
      });
      m.addLayer({
        id: "water",
        type: "fill",
        source: "features",
        filter: ["==", ["get", "kind"], "water"],
        paint: { "fill-color": COLORS.water },
      });
      m.addLayer({
        id: "road",
        type: "line",
        source: "features",
        filter: ["==", ["get", "kind"], "road"],
        paint: { "line-color": COLORS.road, "line-width": 4 },
      });
      // 起了名字的一片范围（例如中立区）：半透明的圈
      m.addSource("areas", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
      m.addLayer({ id: "area-fill", type: "fill", source: "areas", paint: { "fill-color": "#7a5c2e", "fill-opacity": 0.12 } });
      m.addLayer({ id: "area-line", type: "line", source: "areas", paint: { "line-color": "#7a5c2e", "line-width": 2, "line-dasharray": [2, 2] } });
      // 视觉看得到的地面：最底下一层的边，描在地上
      m.addSource("sight-area", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
      m.addLayer({ id: "sight-line", type: "line", source: "sight-area", filter: ["==", ["get", "base"], ["get", "lowest"]], paint: { "line-color": COLORS.sight, "line-width": 1.5, "line-opacity": 0.9 } });
      m.addLayer({
        id: "landmark",
        type: "circle",
        source: "features",
        filter: ["==", ["get", "kind"], "landmark"],
        paint: { "circle-radius": 5, "circle-color": COLORS.landmark, "circle-stroke-color": "#fff", "circle-stroke-width": 1 },
      });
      m.addLayer({
        id: "building",
        type: "fill-extrusion",
        source: "features",
        filter: ["==", ["get", "kind"], "building"],
        paint: {
          "fill-extrusion-color": [
            "case",
            ["boolean", ["feature-state", "selected"], false],
            "#e0a800",
            ["boolean", ["feature-state", "hover"], false],
            "#e3d3a6",
            ["get", "destroyed"],
            COLORS.buildingDestroyed,
            COLORS.building,
          ],
          "fill-extrusion-height": ["get", "render_height"],
          "fill-extrusion-base": ["get", "min_height"],
          "fill-extrusion-opacity": 0.92,
        },
      });
      // 视觉看得到的空间：一层层半透明的立体（楼挡住的地方是空的）
      m.addLayer({
        id: "sight-volume",
        type: "fill-extrusion",
        source: "sight-area",
        paint: { "fill-extrusion-color": COLORS.sight, "fill-extrusion-base": ["get", "base"], "fill-extrusion-height": ["get", "top"], "fill-extrusion-opacity": 0.22 },
      });
      // 在高处的人：从地面到他的一根细竖线（名牌挂在他所在的高度）
      m.addSource("poles", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
      m.addLayer({
        id: "marker-pole",
        type: "fill-extrusion",
        source: "poles",
        paint: { "fill-extrusion-color": "#1f5fbf", "fill-extrusion-base": 0, "fill-extrusion-height": ["get", "top"], "fill-extrusion-opacity": 0.85 },
      });
      // 感知范围：一叠半透明的圆盘拼成的圆罩，地面上再描一圈边
      m.addSource("spheres", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
      m.addSource("sphere-rims", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
      const tint: maplibregl.ExpressionSpecification = ["match", ["get", "kind"], "presence", COLORS.presence, "placement", COLORS.placement, COLORS.sight];
      m.addLayer({
        id: "sphere",
        type: "fill-extrusion",
        source: "spheres",
        paint: { "fill-extrusion-color": tint, "fill-extrusion-base": ["get", "base"], "fill-extrusion-height": ["get", "top"], "fill-extrusion-opacity": 0.16 },
      });
      m.addLayer({
        id: "sphere-rim",
        type: "line",
        source: "sphere-rims",
        paint: { "line-color": tint, "line-width": 2, "line-opacity": 0.85 },
      });
      // 路线：正在走的实线，计划的虚线；画在楼的上面（不被楼挡住），必经点和终点另有小标记
      m.addSource("routes", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
      m.addLayer({
        id: "route-active",
        type: "line",
        source: "routes",
        filter: ["!", ["get", "planned"]],
        layout: { "line-cap": "round", "line-join": "round" },
        paint: { "line-color": "#2f6fd6", "line-width": 5, "line-opacity": 0.9 },
      });
      m.addLayer({
        id: "route-planned",
        type: "line",
        source: "routes",
        filter: ["get", "planned"],
        layout: { "line-cap": "round", "line-join": "round" },
        paint: { "line-color": "#2f6fd6", "line-width": 4, "line-opacity": 0.9, "line-dasharray": [1.5, 1.5] },
      });
      readyRef.current = true;
      const queued = pendingRef.current;
      pendingRef.current = [];
      queued.forEach((fn) => fn());
    });
    // 点这里会选中什么：吸附开着且附近有路时是路上最近的一点，否则是点到的地物或空地。
    // 点之前鼠标停在哪里就预先显示同一个结果（虚化的图钉；点到建筑时建筑高亮），点下去和看到的一样
    const resolve = (pt: maplibregl.Point, at: maplibregl.LngLat): Extract<Pick, { kind: "feature" | "point" }> => {
      if (snapRef.current) {
        const d = SNAP_PX * 2;
        const corners = ([
          [-d, -d],
          [d, -d],
          [-d, d],
          [d, d],
        ] as const).map(([dx, dy]) => m.unproject([pt.x + dx, pt.y + dy]));
        const box: [number, number, number, number] = [Math.min(...corners.map((c) => c.lng)), Math.min(...corners.map((c) => c.lat)), Math.max(...corners.map((c) => c.lng)), Math.max(...corners.map((c) => c.lat))];
        const hit = nearestRoad(roadsRef.current, (ll) => m.project(ll), pt, SNAP_PX, box);
        if (hit) {
          const ll = m.unproject([hit.x, hit.y]);
          return { kind: "feature", id: hit.seg.id, name: hit.seg.name, featureKind: "road", height: 0, lon: ll.lng, lat: ll.lat };
        }
      }
      const p = m.queryRenderedFeatures(pt, { layers: ["landmark", "building", "park", "water", "road"] })[0]?.properties as Record<string, unknown> | undefined;
      if (p) return { kind: "feature", id: String(p.id), name: typeof p.name === "string" ? p.name : "", featureKind: String(p.kind) as FeatureKind, height: Number(p.height), lon: at.lng, lat: at.lat };
      return { kind: "point", lon: at.lng, lat: at.lat };
    };
    m.on("click", (ev) => {
      pickRef.current?.(resolve(ev.point, ev.lngLat));
    });
    // 鼠标停着的时候：点下去会落在哪里（虚化的图钉；会选中建筑时是建筑高亮），选中的东西有名字就在旁边写出来
    const ghostEl = document.createElement("div");
    ghostEl.className = "sk-pin sk-pin-ghost";
    const ghost = new maplibregl.Marker({ element: ghostEl, anchor: "bottom" }).setLngLat([0, 0]);
    // 名字写在鼠标的右上方，不挡住虚化的图钉（图钉在鼠标处或下方不远的路上）
    const tip = new maplibregl.Popup({ closeButton: false, closeOnClick: false, anchor: "bottom-left", offset: [14, -14], className: "sk-map-tip" });
    let hovered: string | null = null;
    const hover = (id: string | null) => {
      if (id === hovered) return;
      if (hovered !== null && m.getSource("features")) m.setFeatureState({ source: "features", id: hovered }, { hover: false });
      hovered = id;
      if (id !== null && m.getSource("features")) m.setFeatureState({ source: "features", id }, { hover: true });
    };
    const hideGhost = () => {
      ghost.remove();
      tip.remove();
      hover(null);
      m.getCanvas().style.cursor = "";
    };
    let frame = 0;
    m.on("mousemove", (ev) => {
      cancelAnimationFrame(frame);
      // 鼠标在人物名牌、地点名字上（点了是选那个人、那个地点）或者正在拖动地图：不显示
      if (ev.originalEvent.target !== m.getCanvas() || m.isMoving() || !readyRef.current) return hideGhost();
      const { point, lngLat } = ev;
      frame = requestAnimationFrame(() => {
        const r = resolve(point, lngLat);
        const building = r.kind === "feature" && r.featureKind === "building";
        if (building) ghost.remove();
        else ghost.setLngLat([r.lon, r.lat]).addTo(m);
        hover(building ? r.id : null);
        const name = r.kind === "feature" ? (placeNames.current.get(r.id) ?? r.name) : "";
        if (name) tip.setLngLat(lngLat).setText(name).addTo(m);
        else tip.remove();
        m.getCanvas().style.cursor = r.kind === "feature" ? "pointer" : "";
      });
    });
    m.getCanvas().addEventListener("mouseleave", () => {
      cancelAnimationFrame(frame);
      hideGhost();
    });
    m.on("movestart", hideGhost);
    mapRef.current = m;
    // 端到端测试、调试时从画布元素上拿到地图（例如把相机对准某处截图）
    (container.current as HTMLDivElement & { skMap?: maplibregl.Map }).skMap = m;
    return () => {
      markerRefs.current.forEach((mk) => mk.remove());
      markerRefs.current = [];
      m.remove();
      mapRef.current = null;
      readyRef.current = false;
      pendingRef.current = [];
    };
    // data 在下一个 effect 里更新，这里故意只依赖地图本身
  }, [map]);

  // 地图变化更新
  useEffect(() => {
    const m = mapRef.current;
    if (!m) return;
    const apply = () => {
      const src = m.getSource("features") as maplibregl.GeoJSONSource | undefined;
      src?.setData(data);
    };
    whenReady(apply);
  }, [data]);

  // 选中的地物高亮
  useEffect(() => {
    const m = mapRef.current;
    if (!m || !selected) return;
    const set = (v: boolean) => {
      if (m.getSource("features")) m.setFeatureState({ source: "features", id: selected }, { selected: v });
    };
    whenReady(() => set(true));
    return () => {
      if (m.getSource("features")) set(false);
    };
  }, [selected]);

  // 实体标记：HTML 标记，不需要字体文件
  useEffect(() => {
    const m = mapRef.current;
    if (!m) return;
    markerRefs.current.forEach((mk) => mk.remove());
    markerRefs.current = markers.map((mv) => {
      const el = document.createElement("button");
      el.type = "button";
      el.className = mv.vehicle ? "sk-marker sk-marker-vehicle" : mv.own ? "sk-marker sk-marker-own" : mv.sensed ? "sk-marker sk-marker-sensed" : mv.dead ? "sk-marker sk-marker-dead" : "sk-marker";
      el.textContent = mv.label;
      el.title = mv.label;
      el.addEventListener("click", (e) => {
        e.stopPropagation();
        if (!mv.vehicle) pickRef.current?.({ kind: "entity", ref: mv.ref, label: mv.label });
      });
      return new maplibregl.Marker({ element: el, anchor: "bottom" }).setLngLat([mv.lon, mv.lat]).addTo(m);
    });
    // 在高处的人（楼顶、空中）：名牌挂在他所在的高度，地面到他画一根细竖线。
    // 名牌互相盖住时往上错开（自己的角色先放、不挪），名字一个字都不被别的名牌挡住
    const all = markers.map((mv, i) => ({ mk: markerRefs.current[i]!, mv }));
    const lifted = all.filter((x) => x.mv.z > 0.5);
    const order = [...all.filter((x) => x.mv.own), ...all.filter((x) => !x.mv.own)];
    const lift = () => {
      const base = order.map(({ mv }) => (mv.z > 0.5 ? liftOffset(m, mv.lon, mv.lat, mv.z) : ([0, 0] as [number, number])));
      const shifts = stackLabels(
        order.map(({ mk, mv }, i) => {
          const p = m.project([mv.lon, mv.lat]);
          const el = mk.getElement();
          return { x: p.x + base[i]![0], y: p.y + base[i]![1], w: el.offsetWidth, h: el.offsetHeight };
        }),
      );
      order.forEach(({ mk }, i) => mk.setOffset([base[i]![0], base[i]![1] - shifts[i]!]));
    };
    lift();
    m.on("move", lift);
    m.on("resize", lift);
    const poles: GeoJSON.FeatureCollection = {
      type: "FeatureCollection",
      features: lifted.map(({ mv }) => ({ type: "Feature", properties: { top: mv.z }, geometry: { type: "Polygon", coordinates: [circle(mv.lon, mv.lat, 0.6, 8)] } })),
    };
    const setPoles = () => (m.getSource("poles") as maplibregl.GeoJSONSource | undefined)?.setData(poles);
    whenReady(setPoles);
    return () => {
      m.off("move", lift);
      m.off("resize", lift);
    };
  }, [markers, map]);

  // 起了名字的地点：小旗子加名字
  const placeRefs = useRef<maplibregl.Marker[]>([]);
  useEffect(() => {
    const m = mapRef.current;
    placeRefs.current.forEach((mk) => mk.remove());
    placeRefs.current = [];
    if (!m) return;
    placeRefs.current = places.map((p) => {
      const el = document.createElement("button");
      el.type = "button";
      el.className = "sk-place";
      el.textContent = p.name;
      el.title = p.name;
      el.addEventListener("click", (e) => {
        e.stopPropagation();
        pickRef.current?.({ kind: "place", id: p.id });
      });
      // 名字挂在位置的下方：点它时插的图钉在上方，不会挡住名字
      return new maplibregl.Marker({ element: el, anchor: "top", offset: [0, 4] }).setLngLat([p.lon, p.lat]).addTo(m);
    });
  }, [places, map]);

  // 路线
  useEffect(() => {
    const m = mapRef.current;
    if (!m) return;
    const data: GeoJSON.FeatureCollection = {
      type: "FeatureCollection",
      features: routes
        .filter((r) => r.coords.length >= 2)
        .map((r) => ({ type: "Feature", properties: { planned: r.planned }, geometry: { type: "LineString", coordinates: r.coords } })),
    };
    const apply = () => (m.getSource("routes") as maplibregl.GeoJSONSource | undefined)?.setData(data);
    whenReady(apply);
  }, [routes, map]);

  // 感知范围
  useEffect(() => {
    const m = mapRef.current;
    if (!m) return;
    const domes: GeoJSON.FeatureCollection = { type: "FeatureCollection", features: spheres.flatMap((s) => sphereSlices(s)) };
    const rims: GeoJSON.FeatureCollection = {
      type: "FeatureCollection",
      features: spheres
        .filter((s) => s.radius > Math.abs(s.z))
        .map((s) => ({ type: "Feature", properties: { kind: s.kind }, geometry: { type: "LineString", coordinates: circle(s.lon, s.lat, Math.sqrt(s.radius * s.radius - s.z * s.z)) } })),
    };
    const apply = () => {
      (m.getSource("spheres") as maplibregl.GeoJSONSource | undefined)?.setData(domes);
      (m.getSource("sphere-rims") as maplibregl.GeoJSONSource | undefined)?.setData(rims);
    };
    whenReady(apply);
  }, [spheres, map]);

  // 视觉看得到的地面
  useEffect(() => {
    const m = mapRef.current;
    if (!m) return;
    const data: GeoJSON.FeatureCollection = {
      type: "FeatureCollection",
      features: sightAreas.flatMap((a) => {
        const lowest = Math.min(...a.slabs.map((s) => s.base));
        return a.slabs.flatMap((s) => s.polygons.map((rings) => ({ type: "Feature" as const, properties: { base: s.base, top: s.top, lowest }, geometry: { type: "Polygon" as const, coordinates: rings } })));
      }),
    };
    const apply = () => (m.getSource("sight-area") as maplibregl.GeoJSONSource | undefined)?.setData(data);
    whenReady(apply);
  }, [sightAreas, map]);

  // 路线的必经点和终点：HTML 小标记（不会被楼挡住）
  const stopRefs = useRef<maplibregl.Marker[]>([]);
  useEffect(() => {
    const m = mapRef.current;
    stopRefs.current.forEach((mk) => mk.remove());
    stopRefs.current = [];
    if (!m) return;
    stopRefs.current = routes.flatMap((r) =>
      r.stops.map((s, i) => {
        const el = document.createElement("span");
        const last = i === r.stops.length - 1;
        el.className = r.planned ? "sk-route-stop sk-route-planned" : "sk-route-stop";
        el.textContent = last ? "⚑" : String(i + 1);
        el.title = last ? t("map.route_end") : t("map.route_via", { n: String(i + 1) });
        return new maplibregl.Marker({ element: el, anchor: "center" }).setLngLat(s).addTo(m);
      }),
    );
  }, [routes, map, t]);

  // 起了名字的一片范围：画圈
  useEffect(() => {
    const m = mapRef.current;
    if (!m) return;
    const data: GeoJSON.FeatureCollection = {
      type: "FeatureCollection",
      features: places
        .filter((p) => p.radius)
        .map((p) => ({ type: "Feature", properties: { name: p.name }, geometry: { type: "Polygon", coordinates: [circle(p.lon, p.lat, p.radius ?? 0)] } })),
    };
    const apply = () => (m.getSource("areas") as maplibregl.GeoJSONSource | undefined)?.setData(data);
    whenReady(apply);
  }, [places, map]);

  // 移到指定的地方（例如点了消息里的地名）
  useEffect(() => {
    const m = mapRef.current;
    if (!m || !focus) return;
    m.flyTo({ center: [focus.lon, focus.lat], zoom: Math.max(m.getZoom(), 17), essential: true });
    // 只在 key 变了的时候移
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focus?.key]);

  // 点选位置的图钉
  const pinRef = useRef<maplibregl.Marker | null>(null);
  useEffect(() => {
    const m = mapRef.current;
    pinRef.current?.remove();
    pinRef.current = null;
    if (!m || !pin) return;
    const el = document.createElement("div");
    el.className = "sk-pin";
    pinRef.current = new maplibregl.Marker({ element: el, anchor: "bottom" }).setLngLat([pin.lon, pin.lat]).addTo(m);
  }, [pin, map]);

  return (
    <div className="sk-map" style={{ height }}>
      {failed && <p className="sk-map-failed">{t("map.no_webgl")}</p>}
      <div ref={container} className="sk-map-canvas" aria-label={t("map.aria")} />
      <div className="sk-map-attribution">{map.attribution}</div>
      {children}
    </div>
  );
}
