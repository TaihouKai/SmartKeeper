/** 地图组件的输入类型。全部是经纬度：米制坐标到经纬度的换算在后端完成。 */

export type FeatureKind = "building" | "road" | "park" | "water" | "landmark";

export interface MapFeatureProps {
  id: string;
  kind: FeatureKind;
  name: string;
  // 楼由几个部件组成时一个部件画一块（id 都是这栋楼的）：height、min_height 是这一块的，top 是整栋最高的顶
  height: number;
  min_height: number;
  top: number;
  // 斜屋顶的一块（三角面）：顶面 z = c + gx·x + gy·y 的 [c, gx, gy]（x、y 是以地图原点为准的米）；平顶没有
  plane?: [number, number, number];
}

export interface DisplayMap {
  type: "FeatureCollection";
  id: string;
  name: string;
  origin: { lon: number; lat: number };
  bounds_lonlat: [number, number, number, number];
  attribution: string;
  features: GeoJSON.Feature<GeoJSON.Geometry, MapFeatureProps>[];
}

export interface MapChangeView {
  feature: string;
  status: "destroyed";
  above_z: number | null;
}

/** 地图上的一个实体标记。own=true 是自己控制的实体（显示角色名），否则显示代号。 */
export interface MarkerView {
  ref: string;
  label: string;
  lon: number;
  lat: number;
  z: number;
  own: boolean;
  /** 只感到气息、没看见：画成模糊的标记 */
  sensed?: boolean;
  /** 尸体：灰色、名字划掉 */
  dead?: boolean;
  /** 自己停着的车：另一种样式，点了不算 @ 谁 */
  vehicle?: boolean;
  /** 能拖（自己的角色）：飞行高度上限（米，0 是不会飞，只能在地面或楼顶）、目标名牌起始的高度（计划里上一个停靠点的） */
  drag?: { ceiling: number; z0: number };
}

/** 瞄范围技能时瞄准的那一点：经纬度、离地米数。 */
export interface AimPoint {
  lon: number;
  lat: number;
  z: number;
}

/** 范围技能的范围：几圈三维的线，点是 [经度, 纬度, 离地米数]（例如长条是两头的圆）。按高度投到屏幕上，
 * 所有点的凸包当作立体的外形，再描出每一圈；在空中的另画地面上的影子。ghost 是正在瞄的（实线），否则是计划里的（虚线）。 */
export interface AreaView {
  rings: [number, number, number][][];
  ghost?: boolean;
}

/** 拖名牌放下的目标：在哪（经纬度、离地米数）、站在哪栋楼的楼顶上（不是是 null）、
 * 附近的地名（楼顶的楼名、吸附到的路名，没有是空的）、名牌上写的字。 */
export interface GhostView {
  ref: string;
  lon: number;
  lat: number;
  z: number;
  roof: string | null;
  place: string;
  label: string;
}

/** 起了名字的地点：地图上一直显示名字。 */
export interface PlaceView {
  id: string;
  name: string;
  lon: number;
  lat: number;
  feature?: string | null; // 所在的地物（例如这栋楼）：鼠标移到这栋楼上显示这个名字
  radius?: number | null; // 一片范围（米）：地图上画一个圈
}

/** 地图上画的一条路线：正在走的（实线，剩下的路）、还没提交的计划（虚线）、正在拖的这一段（ghost）。
 * 坐标是 [经度, 纬度, 离地米数]，按高度画（在空中的部分地面上另有影子）。 */
export interface RouteView {
  coords: [number, number, number][];
  /** 停靠点（最后一个是终点），每个点上的小标记写 labels 里对应的字（不给是编号，最后一个是 ⚑） */
  stops: [number, number, number][];
  labels?: string[];
  planned: boolean;
  ghost?: boolean;
  /** 计划里的停靠点能拖（挪到别处，路线跟着重算）：拖动时目标名牌的 ref、名牌上的名字、飞行高度上限 */
  drag?: { ref: string; label: string; ceiling: number };
}

export type Pick =
  | { kind: "entity"; ref: string; label: string }
  | { kind: "place"; id: string }
  // height：点到的那一块楼顶的高度；top：整栋最高的顶
  | { kind: "feature"; id: string; name: string; featureKind: FeatureKind; height: number; top: number; lon: number; lat: number }
  | { kind: "point"; lon: number; lat: number };

/** 视觉看得到的空间（按视线和楼层算好的），按高度切成一层层：离地 base 到 top 米之间看得到这几块多边形
 * （每块是外圈和洞，点是 [经度, 纬度]）。 */
export interface SightArea {
  slabs: { base: number; top: number; polygons: [number, number][][][] }[];
}

/** 一个球形的范围：角色的气息感知（以他为球心），或自己放的设置物（结界、陷阱）的范围。半径 radius 米，地图上画成半透明的圆罩。 */
export interface SphereView {
  lon: number;
  lat: number;
  /** 球心离地面的高度（米） */
  z: number;
  radius: number;
  kind: "sight" | "presence" | "placement";
}
