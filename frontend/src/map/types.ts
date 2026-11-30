/** 地图组件的输入类型。全部是经纬度：米制坐标到经纬度的换算在后端完成。 */

export type FeatureKind = "building" | "road" | "park" | "water" | "landmark";

export interface MapFeatureProps {
  id: string;
  kind: FeatureKind;
  name: string;
  height: number;
  min_height: number;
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

/** 地图上画的一条路线：正在走的（实线，剩下的路）或者还没提交的计划（虚线）。坐标是 [经度, 纬度]。 */
export interface RouteView {
  coords: [number, number][];
  /** 必经点和终点（最后一个是终点） */
  stops: [number, number][];
  planned: boolean;
}

export type Pick =
  | { kind: "entity"; ref: string; label: string }
  | { kind: "place"; id: string }
  | { kind: "feature"; id: string; name: string; featureKind: FeatureKind; height: number; lon: number; lat: number }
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
