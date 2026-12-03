import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import maplibregl from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import { useI18n } from "../i18n";
import { applyChanges, circle, heightCode, sphereSlices } from "./layers";
import { buildingUnder, footprints, ghostHeight, surfaceAt, topOf } from "./drag";
import { convexHull } from "./hull";
import { DOT, LABEL_DX, LABEL_DY, entityTag } from "./tag";
import { nearestRoad, roadSegments } from "./snap";
import { stackLabels } from "./declutter";
import type { AimPoint, AreaView, DisplayMap, FeatureKind, GhostView, MapChangeView, MarkerView, Pick, PlaceView, RouteView, SightArea, SphereView } from "./types";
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
  /** 拖名牌：拖动中（done=false，隔一小段时间报一次）、松手（done=true）、取消（null）时告诉外面 */
  onGhost?: (g: GhostView | null, done: boolean) => void;
  /** 松手以后的目标名牌（外面确认的），名牌下面放 ghostMenu（例如“路径点 / 终点”按钮） */
  ghost?: GhostView | null;
  ghostMenu?: ReactNode;
  /** 瞄范围技能：开着时鼠标在地图上移动，瞄准点跟着走（离地 z0 米起），R / F 抬高、放低（每次 1 米，按住连续）；
   * 点一下地图确定（done=true），Esc 取消（null）。瞄准点变了隔一小段时间告诉外面一次（外面问服务器范围和谁在里面） */
  aim?: { z0: number } | null;
  onAim?: (p: AimPoint | null, done: boolean) => void;
  /** 范围技能的范围：正在瞄的和计划里的 */
  areas?: AreaView[];
  /** 正在瞄的范围会影响到的人（标记的 ref）：名牌标红。只改名牌的样式，不重建名牌 */
  hits?: string[];
  /** 瞄着能毁楼的范围技能时会毁掉的楼（地物 id），标红 */
  doomed?: string[];
  /** 叠在地图上的东西（例如操作面板） */
  children?: ReactNode;
}

/** 拖动中多久告诉外面一次（毫秒）：外面要问服务器路线 */
const GHOST_EVERY = 120;
/** 按下名牌后移动超过这么多像素才算拖（否则是点） */
const DRAG_PX = 5;

const SNAP_PX = 28;

const COLORS = {
  background: "#ebe7df",
  park: "#bcd9a3",
  water: "#9cc3e6",
  road: "#ffffff",
  building: "#c9c2b6",
  buildingDestroyed: "#b3473a",
  buildingDoomed: "#ff4d3d",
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

/** 吸附：屏幕上 pt 附近（SNAP_PX 像素以内）的路上最近的一点（屏幕坐标）和路；没有是 null。 */
function roadNear(m: maplibregl.Map, roads: ReturnType<typeof roadSegments>, pt: { x: number; y: number }) {
  const d = SNAP_PX * 2;
  const corners = ([
    [-d, -d],
    [d, -d],
    [-d, d],
    [d, d],
  ] as const).map(([dx, dy]) => m.unproject([pt.x + dx, pt.y + dy]));
  const box: [number, number, number, number] = [Math.min(...corners.map((c) => c.lng)), Math.min(...corners.map((c) => c.lat)), Math.max(...corners.map((c) => c.lng)), Math.max(...corners.map((c) => c.lat))];
  return nearestRoad(roads, (ll) => m.project(ll), pt, SNAP_PX, box);
}

/** 屏幕上 cursor 这一点下面、离地 z 米的那一点的地面位置：先当它在地面上，再按抬高的偏移反推几次。 */
function underCursor(m: maplibregl.Map, cursor: { x: number; y: number }, z: number): maplibregl.LngLat {
  let ll = m.unproject([cursor.x, cursor.y]);
  if (z > 0.5) {
    for (let k = 0; k < 4; k++) {
      const [dx, dy] = liftOffset(m, ll.lng, ll.lat, z);
      ll = m.unproject([cursor.x - dx, cursor.y - dy]);
    }
  }
  return ll;
}

/** 屏幕上的一点：地面上 (lon, lat) 往上 z 米。 */
function screenAt(m: maplibregl.Map, lon: number, lat: number, z: number): { x: number; y: number } {
  const p = m.project([lon, lat]);
  if (z <= 0.5) return { x: p.x, y: p.y };
  const [dx, dy] = liftOffset(m, lon, lat, z);
  return { x: p.x + dx, y: p.y + dy };
}

export function MapView({ map, markers, changes, onPick, selected, height = "60vh", pin = null, places = [], focus = null, routes = [], spheres = [], sightAreas = [], snap = false, onGhost, ghost = null, ghostMenu, aim = null, onAim, areas = [], hits = [], doomed = [], children }: MapViewProps) {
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
  // 和 markerRefs 一一对应：名牌、把名牌往上挪
  const tagRefs = useRef<{ label: HTMLElement; setShift: (px: number) => void }[]>([]);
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
  const fps = useMemo(() => footprints(data, map.origin), [data, map.origin]);
  const fpsRef = useRef(fps);
  fpsRef.current = fps;
  const onGhostRef = useRef(onGhost);
  onGhostRef.current = onGhost;
  const tRef = useRef(t);
  tRef.current = t;
  // 路线、目标名牌的竖线画在一层 SVG 上（三维的点按高度换到屏幕上），地图一动就重画
  const overlayRef = useRef<SVGSVGElement | null>(null);
  const routesRef = useRef(routes);
  routesRef.current = routes;
  // 停靠点的标记只在停靠点本身变了时重建：拖动中路线一直在换（预览），标记不跟着闪
  const stopsKey = JSON.stringify(routes.map((r) => [r.stops, r.labels ?? null, r.planned ?? false, r.drag ?? null]));
  const dragGhostRef = useRef<GhostView | null>(null);
  const ghostRef = useRef(ghost);
  ghostRef.current = ghost;
  const drawRef = useRef<() => void>(() => undefined);
  // 瞄范围技能：开着没有、此刻瞄准的那一点、范围
  const aimOnRef = useRef(false);
  const aimAtRef = useRef<AimPoint | null>(null);
  const onAimRef = useRef(onAim);
  onAimRef.current = onAim;
  const areasRef = useRef(areas);
  areasRef.current = areas;
  const hitsRef = useRef(hits);
  hitsRef.current = hits;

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
    // 路线的 SVG 层：紧贴在画布上面、名牌下面
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("class", "sk-map-overlay");
    svg.setAttribute("aria-hidden", "true");
    m.getCanvasContainer().insertBefore(svg, m.getCanvas().nextSibling);
    overlayRef.current = svg;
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
            ["boolean", ["feature-state", "doomed"], false],
            COLORS.buildingDoomed,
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
      readyRef.current = true;
      const queued = pendingRef.current;
      pendingRef.current = [];
      queued.forEach((fn) => fn());
    });
    // 点这里会选中什么：吸附开着且附近有路时是路上最近的一点，否则是点到的地物或空地。
    // 点之前鼠标停在哪里就预先显示同一个结果（虚化的图钉；点到建筑时建筑高亮），点下去和看到的一样
    const resolve = (pt: maplibregl.Point, at: maplibregl.LngLat): Extract<Pick, { kind: "feature" | "point" }> => {
      if (snapRef.current) {
        const hit = roadNear(m, roadsRef.current, pt);
        if (hit) {
          const ll = m.unproject([hit.x, hit.y]);
          return { kind: "feature", id: hit.seg.id, name: hit.seg.name, featureKind: "road", height: 0, top: 0, lon: ll.lng, lat: ll.lat };
        }
      }
      const p = m.queryRenderedFeatures(pt, { layers: ["landmark", "building", "park", "water", "road"] })[0]?.properties as Record<string, unknown> | undefined;
      if (p) return { kind: "feature", id: String(p.id), name: typeof p.name === "string" ? p.name : "", featureKind: String(p.kind) as FeatureKind, height: Number(p.height), top: Number(p.top ?? p.height), lon: at.lng, lat: at.lat };
      return { kind: "point", lon: at.lng, lat: at.lat };
    };
    m.on("click", (ev) => {
      // 只认点在地图画布上的：点名牌、目标名牌下面的按钮，或者按在名牌上拖到地图上松开（浏览器在两者的共同上层补一个 click），都不算点地图
      if (ev.originalEvent.target !== m.getCanvas()) return;
      if (aimOnRef.current) {
        // 瞄范围技能时点地图是确定瞄准的地方
        const g = aimAtRef.current;
        if (g) onAimRef.current?.(g, true);
        return;
      }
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
      m.getCanvas().style.cursor = aimOnRef.current ? "crosshair" : "";
    };
    let frame = 0;
    m.on("mousemove", (ev) => {
      cancelAnimationFrame(frame);
      // 鼠标在人物名牌、地点名字上（点了是选那个人、那个地点）或者正在拖动地图：不显示
      if (ev.originalEvent.target !== m.getCanvas() || m.isMoving() || !readyRef.current || dragGhostRef.current || aimOnRef.current) return hideGhost();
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

  // 瞄着能毁楼的范围技能：会毁掉的楼标红（只改样式，不重建图层）
  useEffect(() => {
    const m = mapRef.current;
    if (!m || !doomed.length) return;
    const set = (v: boolean) => {
      if (!m.getSource("features")) return;
      for (const id of doomed) m.setFeatureState({ source: "features", id }, { doomed: v });
    };
    whenReady(() => set(true));
    return () => set(false);
  }, [doomed]); // eslint-disable-line react-hooks/exhaustive-deps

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

  // 拖自己角色的名牌：目标名牌跟着鼠标走（在它的高度上），按住鼠标时 R 升高、F 降低（每次 1 米，按住连续）；
  // 吸附到路照样生效；正下方有楼时停在楼顶上（拖不进楼里）。松手时告诉外面，外面显示“路径点 / 终点”按钮；Esc 取消
  const startDrag = (m: maplibregl.Map, mv: MarkerView, ev: PointerEvent, onDragged: () => void) => {
    const drag = mv.drag;
    if (!drag) return;
    const rect = m.getCanvas().getBoundingClientRect();
    const x0 = ev.clientX;
    const y0 = ev.clientY;
    let cursor = { x: x0 - rect.left, y: y0 - rect.top };
    let wanted = drag.z0;
    let moved = false;
    let last = 0;
    let timer = 0;
    const tag = document.createElement("div");
    tag.className = "sk-marker sk-marker-own sk-marker-ghost";
    const mk = new maplibregl.Marker({ element: entityTag(tag, "sk-marker-own sk-ent-ghost").root, anchor: "center" }).setLngLat([mv.lon, mv.lat]);
    const at = (z: number) => underCursor(m, cursor, z);
    const place = (): GhostView => {
      // 视线最低到哪：不会飞的是地面，会飞的是想停的高度；名牌停在视线最先碰到的地方（楼顶、墙顶或这个高度）
      const floor = ghostHeight(wanted, null, drag.ceiling);
      const fps = fpsRef.current;
      const high = Math.max(floor + 1, ...fps.map((f) => f.height));
      const a = at(floor);
      const b = at(high);
      const track = (z: number): [number, number] => {
        const k = (z - floor) / (high - floor);
        return [a.lng + (b.lng - a.lng) * k, a.lat + (b.lat - a.lat) * k];
      };
      const hit = surfaceAt(fps, track, floor);
      let ll = new maplibregl.LngLat(hit.lon, hit.lat);
      let road = "";
      if (snapRef.current && !hit.roof) {
        // 吸附到路：只在没碰到楼的时候；吸过去的地方在楼里（楼比这个高度高）就不吸
        const near = roadNear(m, roadsRef.current, m.project(ll));
        if (near) {
          const to = m.unproject([near.x, near.y]);
          const under = buildingUnder(fps, to.lng, to.lat);
          if (!under || topOf(under, to.lng, to.lat) <= floor) {
            ll = to;
            road = near.seg.name;
          }
        }
      }
      const roof = hit.roof;
      const z = hit.z;
      const h = heightCode(z, roof ? { height: z } : null);
      return { ref: mv.ref, lon: ll.lng, lat: ll.lat, z, roof: roof?.id ?? null, place: roof?.name || road, label: `${mv.label} · ${tRef.current(h.key, h.params)}` };
    };
    const show = () => {
      const g = dragGhostRef.current;
      if (!g) return;
      mk.setLngLat([g.lon, g.lat]).setOffset(g.z > 0.5 ? liftOffset(m, g.lon, g.lat, g.z) : [0, 0]);
    };
    const update = () => {
      const g = place();
      dragGhostRef.current = g;
      tag.textContent = g.label;
      show();
      drawRef.current();
      window.clearTimeout(timer);
      const now = Date.now();
      if (now - last >= GHOST_EVERY) {
        last = now;
        onGhostRef.current?.(g, false);
      } else {
        timer = window.setTimeout(() => {
          last = Date.now();
          if (dragGhostRef.current) onGhostRef.current?.(dragGhostRef.current, false);
        }, GHOST_EVERY - (now - last));
      }
    };
    const cleanup = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("keydown", onKey);
      window.clearTimeout(timer);
      m.off("move", show);
      mk.remove();
      m.dragPan.enable();
      m.getCanvas().style.cursor = "";
      dragGhostRef.current = null;
      drawRef.current();
    };
    const onMove = (e: PointerEvent) => {
      if (!moved && Math.hypot(e.clientX - x0, e.clientY - y0) < DRAG_PX) return;
      if (!moved) {
        moved = true;
        onDragged();
        m.dragPan.disable();
        m.getCanvas().style.cursor = "grabbing";
        mk.addTo(m);
        m.on("move", show);
      }
      cursor = { x: e.clientX - rect.left, y: e.clientY - rect.top };
      update();
    };
    const onKey = (e: KeyboardEvent) => {
      if (!moved) return;
      const k = e.key.toLowerCase();
      if (k === "r" || k === "f") {
        e.preventDefault();
        wanted = (dragGhostRef.current?.z ?? wanted) + (k === "r" ? 1 : -1);
        update();
      } else if (k === "escape") {
        e.preventDefault();
        cleanup();
        onGhostRef.current?.(null, true);
      }
    };
    const onUp = () => {
      const g = dragGhostRef.current;
      cleanup();
      if (moved && g) onGhostRef.current?.(g, true);
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("keydown", onKey);
  };

  // 实体标记：HTML 标记，不需要字体文件
  useEffect(() => {
    const m = mapRef.current;
    if (!m) return;
    markerRefs.current.forEach((mk) => mk.remove());
    tagRefs.current = [];
    markerRefs.current = markers.map((mv) => {
      const el = document.createElement("button");
      el.type = "button";
      const kind = mv.vehicle ? "sk-marker-vehicle" : mv.own ? "sk-marker-own" : mv.sensed ? "sk-marker-sensed" : mv.dead ? "sk-marker-dead" : "";
      el.className = `sk-marker ${kind}`.trim();
      if (hitsRef.current.includes(mv.ref)) el.classList.add("sk-marker-hit");
      // 点正好在他的位置，名牌在点的右边；点、名牌都能点、能拖
      const tag = entityTag(el, kind);
      const root = tag.root;
      el.textContent = mv.label;
      el.title = mv.label;
      let dragged = false;
      root.addEventListener("click", (e) => {
        e.stopPropagation();
        if (dragged) {
          dragged = false; // 刚拖完：不算点
          return;
        }
        if (!mv.vehicle) pickRef.current?.({ kind: "entity", ref: mv.ref, label: mv.label });
      });
      if (mv.drag) {
        el.classList.add("sk-marker-drag");
        root.classList.add("sk-ent-drag"); // 和别人的点叠在一起时（例如设在脚下的结界），自己能拖的在最上面
        el.title = `${mv.label}\n${tRef.current("map.drag_hint")}`;
        // 按在自己的名牌上：不让地图跟着拖（地图听的是 mousedown）
        root.addEventListener("mousedown", (ev) => ev.stopPropagation());
        root.addEventListener("pointerdown", (ev) => {
          if (ev.button !== 0 || !mv.drag) return;
          ev.stopPropagation();
          startDrag(m, mv, ev, () => (dragged = true));
        });
      }
      tagRefs.current.push({ label: el, setShift: tag.setShift });
      return new maplibregl.Marker({ element: root, anchor: "center" }).setLngLat([mv.lon, mv.lat]).addTo(m);
    });
    // 在高处的人（楼顶、空中）：点和名牌挂在他所在的高度，地面到他画一根细竖线。
    // 名牌互相盖住、或盖住别人的点时往上错开（自己的角色先放），点不动；名字一个字都不被挡住
    const all = markers.map((mv, i) => ({ mk: markerRefs.current[i]!, tag: tagRefs.current[i]!, mv }));
    const lifted = all.filter((x) => x.mv.z > 0.5);
    const order = [...all.filter((x) => x.mv.own), ...all.filter((x) => !x.mv.own)];
    const lift = () => {
      const at = order.map(({ mv }) => {
        const p = m.project([mv.lon, mv.lat]);
        const [dx, dy] = mv.z > 0.5 ? liftOffset(m, mv.lon, mv.lat, mv.z) : [0, 0];
        return { x: p.x + dx, y: p.y + dy, dx, dy };
      });
      const shifts = stackLabels(
        order.map(({ tag }, i) => {
          const w = tag.label.offsetWidth;
          const h = tag.label.offsetHeight;
          return { x: at[i]!.x + LABEL_DX + w / 2, y: at[i]!.y + LABEL_DY + h, w, h };
        }),
        at.map((p) => ({ x: p.x, y: p.y + DOT / 2, w: DOT, h: DOT })),
      );
      order.forEach(({ mk, tag }, i) => {
        mk.setOffset([at[i]!.dx, at[i]!.dy]);
        tag.setShift(shifts[i]!);
      });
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

  // 路线和目标名牌的竖线：画在 SVG 层上。点按高度换到屏幕上（和名牌挂的高度一样），计划的虚线、正在走的实线；
  // 在空中的那几段在地面上另画一条淡淡的影子，看得出在哪条路、哪栋楼的上空
  useEffect(() => {
    const m = mapRef.current;
    if (!m) return;
    const draw = () => {
      const svg = overlayRef.current;
      if (!svg) return;
      svg.setAttribute("width", String(m.getCanvas().clientWidth));
      svg.setAttribute("height", String(m.getCanvas().clientHeight));
      const parts: string[] = [];
      const line = (pts: { x: number; y: number }[], cls: string) => {
        if (pts.length >= 2) parts.push(`<polyline class="${cls}" points="${pts.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ")}"/>`);
      };
      const shape = (pts: { x: number; y: number }[], cls: string) => {
        if (pts.length >= 3) parts.push(`<polygon class="${cls}" points="${pts.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ")}"/>`);
      };
      // 范围技能的范围（立体）：在空中的先在地面上画影子；所有点投到屏幕上的凸包是外形，再描出每一圈（例如长条两头的圆）。
      // 地面以下的部分不存在，贴着地面画
      for (const a of areasRef.current) {
        const all = a.rings.flat();
        if (all.some((c) => c[2] > 0.5)) shape(convexHull(all.map(([lon, lat]) => screenAt(m, lon, lat, 0))), "sk-aim-shadow");
        const at = (ring: [number, number, number][]) => ring.map(([lon, lat, z]) => screenAt(m, lon, lat, Math.max(0, z)));
        shape(convexHull(at(all)), a.ghost ? "sk-aim-area" : "sk-aim-area sk-aim-planned");
        for (const ring of a.rings) shape(at(ring), a.ghost ? "sk-aim-ring" : "sk-aim-ring sk-aim-planned");
      }
      const aimAt = aimAtRef.current;
      if (aimAt) {
        if (aimAt.z > 0.5) line([screenAt(m, aimAt.lon, aimAt.lat, 0), screenAt(m, aimAt.lon, aimAt.lat, aimAt.z)], "sk-aim-pole");
        const p = screenAt(m, aimAt.lon, aimAt.lat, aimAt.z);
        parts.push(`<circle class="sk-aim-point" cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="6"/>`);
      }
      for (const r of routesRef.current) {
        if (r.coords.length < 2) continue;
        if (r.coords.some((c) => c[2] > 0.5)) line(r.coords.map(([lon, lat]) => screenAt(m, lon, lat, 0)), "sk-route-shadow");
        line(r.coords.map(([lon, lat, z]) => screenAt(m, lon, lat, z)), r.ghost ? "sk-route-line sk-route-ghost" : r.planned ? "sk-route-line sk-route-plan" : "sk-route-line");
        for (const [lon, lat, z] of r.stops) if (z > 0.5) line([screenAt(m, lon, lat, 0), screenAt(m, lon, lat, z)], "sk-route-pole");
      }
      const g = dragGhostRef.current ?? ghostRef.current;
      if (g) {
        if (g.z > 0.5) line([screenAt(m, g.lon, g.lat, 0), screenAt(m, g.lon, g.lat, g.z)], "sk-ghost-pole");
        const p = screenAt(m, g.lon, g.lat, 0);
        parts.push(`<circle class="sk-ghost-foot" cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="4"/>`);
      }
      svg.innerHTML = parts.join("");
    };
    drawRef.current = draw;
    draw();
    m.on("move", draw);
    m.on("resize", draw);
    return () => {
      m.off("move", draw);
      m.off("resize", draw);
    };
  }, [map]);
  useEffect(() => {
    drawRef.current();
  }, [routes, ghost, areas]);

  // 范围会影响到的人：只换名牌的样式（名牌不重建，不闪）
  useEffect(() => {
    const on = new Set(hits);
    markers.forEach((mv, i) => tagRefs.current[i]?.label.classList.toggle("sk-marker-hit", on.has(mv.ref)));
  }, [hits, markers]);

  // 瞄范围技能：鼠标在地图上移动，瞄准点跟着走（在它的高度上）；R / F 抬高、放低；点地图确定（见上面的 click）、Esc 取消
  useEffect(() => {
    const m = mapRef.current;
    if (!m || !aim) return;
    const canvas = m.getCanvas();
    let wanted = aim.z0;
    let cursor: { x: number; y: number } | null = null;
    let last = 0;
    let timer = 0;
    aimOnRef.current = true;
    canvas.style.cursor = "crosshair";
    const tell = () => {
      window.clearTimeout(timer);
      const now = Date.now();
      if (now - last >= GHOST_EVERY) {
        last = now;
        if (aimAtRef.current) onAimRef.current?.(aimAtRef.current, false);
      } else {
        timer = window.setTimeout(() => {
          last = Date.now();
          if (aimAtRef.current) onAimRef.current?.(aimAtRef.current, false);
        }, GHOST_EVERY - (now - last));
      }
    };
    const update = () => {
      if (!cursor) return;
      const z = Math.max(0, wanted);
      const ll = underCursor(m, cursor, z);
      aimAtRef.current = { lon: ll.lng, lat: ll.lat, z };
      drawRef.current();
      tell();
    };
    const onMove = (e: PointerEvent) => {
      const r = canvas.getBoundingClientRect();
      cursor = { x: e.clientX - r.left, y: e.clientY - r.top };
      update();
    };
    const onKey = (e: KeyboardEvent) => {
      const k = e.key.toLowerCase();
      if (k === "r" || k === "f") {
        e.preventDefault();
        wanted = Math.max(0, (aimAtRef.current?.z ?? wanted) + (k === "r" ? 1 : -1));
        update();
      } else if (k === "escape") {
        e.preventDefault();
        onAimRef.current?.(null, true);
      }
    };
    canvas.addEventListener("pointermove", onMove);
    window.addEventListener("keydown", onKey);
    return () => {
      canvas.removeEventListener("pointermove", onMove);
      window.removeEventListener("keydown", onKey);
      window.clearTimeout(timer);
      canvas.style.cursor = "";
      aimOnRef.current = false;
      aimAtRef.current = null;
      drawRef.current();
    };
  }, [aim, map]);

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
    const lifted: { mk: maplibregl.Marker; at: [number, number, number] }[] = [];
    stopRefs.current = routes.flatMap((r) =>
      r.stops.map((s, i) => {
        const el = document.createElement("span");
        const label = r.labels?.[i] ?? (i === r.stops.length - 1 ? "⚑" : String(i + 1));
        el.className = r.planned ? "sk-route-stop sk-route-planned" : "sk-route-stop";
        el.textContent = label;
        el.title = label === "⚑" ? t("map.route_end") : t("map.route_via", { n: label });
        const drag = r.drag;
        if (drag && i === r.stops.length - 1) {
          // 计划里的停靠点：按住拖到别处（和拖名牌一样：R / F 升降、拖不进楼里），松手后这一站换到那里
          el.classList.add("sk-route-stop-drag");
          el.title = `${el.title}\n${tRef.current("map.drag_stop_hint")}`;
          el.addEventListener("mousedown", (ev) => ev.stopPropagation());
          el.addEventListener("click", (ev) => ev.stopPropagation());
          el.addEventListener("pointerdown", (ev) => {
            if (ev.button !== 0) return;
            ev.stopPropagation();
            startDrag(m, { ref: drag.ref, label: drag.label, lon: s[0], lat: s[1], z: s[2], own: true, drag: { ceiling: drag.ceiling, z0: s[2] } }, ev, () => undefined);
          });
        }
        const mk = new maplibregl.Marker({ element: el, anchor: "center" }).setLngLat([s[0], s[1]]).addTo(m);
        lifted.push({ mk, at: s });
        return mk;
      }),
    );
    // 在高处的停靠点：挂在它的高度
    const lift = () => lifted.forEach(({ mk, at }) => mk.setOffset(at[2] > 0.5 ? liftOffset(m, at[0], at[1], at[2]) : [0, 0]));
    lift();
    m.on("move", lift);
    return () => {
      m.off("move", lift);
    };
  }, [stopsKey, map, t]); // eslint-disable-line react-hooks/exhaustive-deps

  // 松手以后的目标名牌（外面确认的）：名牌挂在它的高度，下面是外面给的按钮
  const ghostMenuEl = useMemo(() => document.createElement("div"), []);
  useEffect(() => {
    const m = mapRef.current;
    if (!m || !ghost) return;
    const tag = document.createElement("div");
    tag.className = "sk-marker sk-marker-own sk-marker-ghost";
    tag.textContent = ghost.label;
    ghostMenuEl.className = "sk-ghost-menu";
    // 点在目标位置，名牌在点的右边，按钮在名牌下面
    const { root, side } = entityTag(tag, "sk-marker-own sk-ent-ghost");
    side.classList.add("sk-ghost-wrap");
    side.append(ghostMenuEl);
    const mk = new maplibregl.Marker({ element: root, anchor: "center" }).setLngLat([ghost.lon, ghost.lat]).addTo(m);
    const lift = () => mk.setOffset(ghost.z > 0.5 ? liftOffset(m, ghost.lon, ghost.lat, ghost.z) : [0, 0]);
    lift();
    m.on("move", lift);
    return () => {
      m.off("move", lift);
      mk.remove();
    };
  }, [ghost, map, ghostMenuEl]);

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
      {ghost && ghostMenu ? createPortal(ghostMenu, ghostMenuEl) : null}
      <div className="sk-map-attribution">{map.attribution}</div>
      {children}
    </div>
  );
}
