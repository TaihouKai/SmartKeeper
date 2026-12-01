import type { RenderProps } from "./layers";

/** 拖名牌用的纯计算：经纬度换成地图的米制坐标、某一点下面是哪栋楼、目标名牌停在多高。 */

/** 经纬度 -> 以地图原点为基准的米（x 向东，y 向北）。服务器用 WGS84 椭球上的等距方位投影；
 * 这里用原点处的椭球曲率半径做局部近似，一两公里以内差不到 0.1 米。 */
export function toMeters(origin: { lon: number; lat: number }, lon: number, lat: number): { x: number; y: number } {
  const a = 6378137;
  const f = 1 / 298.257223563;
  const e2 = f * (2 - f);
  const phi = (origin.lat * Math.PI) / 180;
  const s = Math.sin(phi);
  const n = a / Math.sqrt(1 - e2 * s * s);
  const m = (a * (1 - e2)) / Math.pow(1 - e2 * s * s, 1.5);
  return { x: (((lon - origin.lon) * Math.PI) / 180) * n * Math.cos(phi), y: (((lat - origin.lat) * Math.PI) / 180) * m };
}

/** 一栋楼的轮廓（经纬度）和外接框、此刻的高度（被毁的按剩下的）。 */
export type Footprint = { id: string; name: string; height: number; box: [number, number, number, number]; polys: [number, number][][][] };

export function footprints(data: GeoJSON.FeatureCollection<GeoJSON.Geometry, RenderProps>): Footprint[] {
  const out: Footprint[] = [];
  for (const f of data.features) {
    const p = f.properties;
    if (p.kind !== "building" || p.render_height <= p.min_height) continue;
    const g = f.geometry;
    const polys = g.type === "Polygon" ? [g.coordinates] : g.type === "MultiPolygon" ? g.coordinates : [];
    if (!polys.length) continue;
    const rings = polys.map((poly) => poly.map((ring) => ring.map((q) => [q[0] ?? 0, q[1] ?? 0] as [number, number])));
    const pts = rings.flat(2);
    const xs = pts.map((q) => q[0]);
    const ys = pts.map((q) => q[1]);
    out.push({ id: p.id, name: p.name, height: p.render_height, box: [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)], polys: rings });
  }
  return out;
}

function inRing(ring: [number, number][], x: number, y: number): boolean {
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const [xi, yi] = ring[i]!;
    const [xj, yj] = ring[j]!;
    if (yi > y !== yj > y && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

/** (lon, lat) 正下方的楼（几栋叠在一起时取最高的）；没有是 null。 */
export function buildingUnder(fps: Footprint[], lon: number, lat: number): Footprint | null {
  let best: Footprint | null = null;
  for (const f of fps) {
    if (lon < f.box[0] || lon > f.box[2] || lat < f.box[1] || lat > f.box[3]) continue;
    const hit = f.polys.some((rings) => inRing(rings[0] ?? [], lon, lat) && !rings.slice(1).some((h) => inRing(h, lon, lat)));
    if (hit && (!best || f.height > best.height)) best = f;
  }
  return best;
}

/** 目标名牌停在多高：想要的高度夹在 0 到飞行上限之间；正下方有楼时不能低于楼顶（拖不进楼里，停在楼顶上）。
 * 不会飞（上限 0）的只能在地面或楼顶。 */
export function ghostHeight(wanted: number, roof: number | null, ceiling: number): number {
  if (ceiling <= 0) return roof ?? 0;
  const z = Math.max(0, Math.min(Math.round(wanted), Math.floor(ceiling)));
  return roof !== null && z < roof ? roof : z;
}
