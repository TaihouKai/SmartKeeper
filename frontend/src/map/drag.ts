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

/** 楼的一块的轮廓（经纬度）和外接框、此刻的高度（被毁的按剩下的；斜屋顶的一块是它的最高处）、楼底的高度
 * （架空的楼不是 0）。斜屋顶的一块另有 slope：顶面按经纬度写成 z = c + a·lon + b·lat 的 [c, a, b]。 */
export type Footprint = { id: string; name: string; height: number; base?: number; slope?: [number, number, number]; box: [number, number, number, number]; polys: [number, number][][][] };

/** 米制坐标的平面 [c, gx, gy] 换成经纬度的平面（toMeters 在这么小的范围里是线性的）。 */
function planeLonLat(plane: [number, number, number], origin: { lon: number; lat: number }): [number, number, number] {
  const o = toMeters(origin, origin.lon, origin.lat);
  const ex = toMeters(origin, origin.lon + 1, origin.lat);
  const ey = toMeters(origin, origin.lon, origin.lat + 1);
  const [c, gx, gy] = plane;
  const a = gx * (ex.x - o.x);
  const b = gy * (ey.y - o.y);
  return [c - a * origin.lon - b * origin.lat, a, b];
}

export function footprints(data: GeoJSON.FeatureCollection<GeoJSON.Geometry, RenderProps>, origin?: { lon: number; lat: number }): Footprint[] {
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
    const slope = p.plane && origin ? planeLonLat(p.plane, origin) : undefined;
    out.push({ id: p.id, name: p.name, height: p.render_height, base: p.min_height, slope, box: [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)], polys: rings });
  }
  return out;
}

/** 这一块在 (lon, lat) 处的顶高：平顶是 height，斜屋顶按顶面算（被毁截掉的不超过 height）。 */
export function topOf(f: Footprint, lon: number, lat: number): number {
  if (!f.slope) return f.height;
  const [c, a, b] = f.slope;
  return Math.min(f.height, c + a * lon + b * lat);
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

/** 楼 id 在 (lon, lat) 处的楼顶高度：这一点上这栋楼最高的那一块的顶（楼由几个部件组成时各块高度不同）；
 * 这一点不在这栋楼的哪一块上时是整栋最高的顶。不是楼是 null。 */
export function roofAt(
  features: GeoJSON.Feature<GeoJSON.Geometry, { id: string; kind: string; height: number; top: number; plane?: [number, number, number] }>[],
  id: string,
  lon: number,
  lat: number,
  origin?: { lon: number; lat: number },
): number | null {
  let top: number | null = null;
  let here: number | null = null;
  for (const f of features) {
    const p = f.properties;
    if (p.id !== id || p.kind !== "building") continue;
    top = Math.max(top ?? 0, p.top ?? p.height);
    const g = f.geometry;
    const polys = g.type === "Polygon" ? [g.coordinates] : g.type === "MultiPolygon" ? g.coordinates : [];
    const hit = polys.some((poly) => inRing(poly[0]?.map((q) => [q[0] ?? 0, q[1] ?? 0] as [number, number]) ?? [], lon, lat) && !poly.slice(1).some((h) => inRing(h.map((q) => [q[0] ?? 0, q[1] ?? 0] as [number, number]), lon, lat)));
    if (!hit) continue;
    let z = p.height;
    if (p.plane && origin) {
      const [c, a, b] = planeLonLat(p.plane, origin);
      z = Math.min(p.height, c + a * lon + b * lat);
    }
    here = Math.max(here ?? 0, z);
  }
  return here ?? top;
}

/** (lon, lat) 正下方的楼（几栋叠在一起时取最高的）；没有是 null。 */
export function buildingUnder(fps: Footprint[], lon: number, lat: number): Footprint | null {
  let best: Footprint | null = null;
  for (const f of fps) {
    if (lon < f.box[0] || lon > f.box[2] || lat < f.box[1] || lat > f.box[3]) continue;
    const hit = f.polys.some((rings) => inRing(rings[0] ?? [], lon, lat) && !rings.slice(1).some((h) => inRing(h, lon, lat)));
    if (hit && (!best || topOf(f, lon, lat) > topOf(best, lon, lat))) best = f;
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

/** 两条线段 p0-p1、q0-q1 相交时在 p0-p1 上的位置（0..1）；不相交是 null。 */
function crossAt(p0: [number, number], p1: [number, number], q0: [number, number], q1: [number, number]): number | null {
  const rx = p1[0] - p0[0];
  const ry = p1[1] - p0[1];
  const sx = q1[0] - q0[0];
  const sy = q1[1] - q0[1];
  const den = rx * sy - ry * sx;
  if (Math.abs(den) < 1e-18) return null;
  const qx = q0[0] - p0[0];
  const qy = q0[1] - p0[1];
  const t = (qx * sy - qy * sx) / den;
  const u = (qx * ry - qy * rx) / den;
  return t >= 0 && t <= 1 && u >= 0 && u <= 1 ? t : null;
}

function covers(f: Footprint, lon: number, lat: number): boolean {
  return f.polys.some((rings) => inRing(rings[0] ?? [], lon, lat) && !rings.slice(1).some((h) => inRing(h, lon, lat)));
}

/** 鼠标指着的地方：从眼睛（相机）穿过鼠标的那条视线最先碰到什么，名牌就停在那里——看到的是楼顶就是楼顶，
 * 看到的是地面就是地面，不会因为斜着看把楼顶边上的点算到楼外的地面上。
 * track(z) 是视线在离地 z 米处正下方的地面位置（经纬度，随 z 线性变化）；floor 是视线最低到哪
 * （不会飞的是地面 0；会飞的是想停的高度，视线到了这个高度就停在空中）。
 * 先碰到楼：停在这栋楼的楼顶上（碰到楼顶是那一点；碰到墙是墙顶上那一处，往楼里挪一点点）；
 * 都没碰到：视线在 floor 高度的那一点。几栋楼都碰到时取视线最先碰到的（碰到的地方最高的）。 */
export function surfaceAt(fps: Footprint[], track: (z: number) => [number, number], floor: number): { lon: number; lat: number; z: number; roof: Footprint | null } {
  const low = track(floor);
  let best: { lon: number; lat: number; z: number; roof: Footprint } | null = null;
  for (const f of fps) {
    const bottom = Math.max(f.base ?? 0, floor);
    if (f.height <= bottom || (best && f.height <= best.z)) continue;
    const top = track(f.height);
    const foot = track(bottom);
    // 视线在这栋楼高度范围里的那一段（地面上的投影）和楼的外接框不挨着：碰不到
    if (Math.max(top[0], foot[0]) < f.box[0] || Math.min(top[0], foot[0]) > f.box[2] || Math.max(top[1], foot[1]) < f.box[1] || Math.min(top[1], foot[1]) > f.box[3]) continue;
    if (f.slope) {
      // 斜屋顶的一块：视线高度 z 和它正下方的顶面高度都随 z 线性变化，两者相等处是碰到顶面的地方
      const g = (z: number) => {
        const q = track(z);
        return topOf(f, q[0], q[1]) - z;
      };
      const gh = g(f.height);
      const gb = g(bottom);
      if (gb > 0 && gh <= 0) {
        const z = f.height - (gh * (f.height - bottom)) / (gh - gb);
        const q = track(z);
        if (covers(f, q[0], q[1])) {
          if (!best || z > best.z) best = { lon: q[0], lat: q[1], z, roof: f };
          continue;
        }
      }
    } else if (covers(f, top[0], top[1])) {
      best = { lon: top[0], lat: top[1], z: f.height, roof: f };
      continue;
    }
    // 从上往下第一次穿过轮廓的地方是墙
    let s: number | null = null;
    for (const rings of f.polys)
      for (const ring of rings)
        for (let i = 0; i + 1 < ring.length; i++) {
          const c = crossAt(top, foot, ring[i]!, ring[i + 1]!);
          if (c !== null && (s === null || c < s)) s = c;
        }
    if (s === null) continue;
    const z = f.height - s * (f.height - bottom);
    if (best && z <= best.z) continue;
    const at = (k: number): [number, number] => [top[0] + (foot[0] - top[0]) * k, top[1] + (foot[1] - top[1]) * k];
    // 斜屋顶：穿墙的地方高过那里的屋檐就不是碰到墙（从屋顶上方掠过了）
    const w = at(s);
    if (f.slope && z >= topOf(f, w[0], w[1])) continue;
    const len = Math.hypot(foot[0] - top[0], foot[1] - top[1]);
    const inward = at(Math.min(1, s + (len > 0 ? 3e-6 / len : 0))); // 约 0.3 米
    const [lon, lat] = covers(f, inward[0], inward[1]) ? inward : w;
    best = { lon, lat, z, roof: f };
  }
  if (best) return { lon: best.lon, lat: best.lat, z: topOf(best.roof, best.lon, best.lat), roof: best.roof };
  return { lon: low[0], lat: low[1], z: floor, roof: null };
}
