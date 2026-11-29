import type { DisplayMap } from "./types";

/** 一段路：两端 [经度, 纬度]，属于哪条路。 */
export type RoadSegment = { a: [number, number]; b: [number, number]; id: string; name: string };

/** 地图上所有路拆成一段段（吸附用）。 */
export function roadSegments(map: DisplayMap): RoadSegment[] {
  const out: RoadSegment[] = [];
  for (const f of map.features) {
    if (f.properties.kind !== "road") continue;
    const g = f.geometry;
    const lines = g.type === "LineString" ? [g.coordinates] : g.type === "MultiLineString" ? g.coordinates : [];
    for (const line of lines) {
      for (let i = 1; i < line.length; i++) {
        out.push({ a: line[i - 1] as [number, number], b: line[i] as [number, number], id: String(f.properties.id), name: f.properties.name ?? "" });
      }
    }
  }
  return out;
}

type Box = [number, number, number, number]; // 西、南、东、北

/** 线段在框里的那一截（Liang–Barsky），完全在框外是 null。 */
export function clipSegment(a: [number, number], b: [number, number], box: Box): [[number, number], [number, number]] | null {
  let t0 = 0;
  let t1 = 1;
  const dx = b[0] - a[0];
  const dy = b[1] - a[1];
  const sides: [number, number][] = [
    [-dx, a[0] - box[0]],
    [dx, box[2] - a[0]],
    [-dy, a[1] - box[1]],
    [dy, box[3] - a[1]],
  ];
  for (const [p, q] of sides) {
    if (p === 0) {
      if (q < 0) return null;
      continue;
    }
    const r = q / p;
    if (p < 0) t0 = Math.max(t0, r);
    else t1 = Math.min(t1, r);
    if (t0 > t1) return null;
  }
  return [
    [a[0] + t0 * dx, a[1] + t0 * dy],
    [a[0] + t1 * dx, a[1] + t1 * dy],
  ];
}

/** 屏幕上离 p 最近的一段路上的点（像素坐标），超过 maxPx 像素没有路就是 null。
 * project 把经纬度换成屏幕坐标；路都在地面上，拿到的屏幕点再换回地面就是路上的点。
 * box（经纬度）：只看框里的那一截路。斜着看地图时，伸到相机背后的路换成屏幕坐标是乱的，先裁掉。 */
export function nearestRoad(
  segments: RoadSegment[],
  project: (lonlat: [number, number]) => { x: number; y: number },
  p: { x: number; y: number },
  maxPx: number,
  box?: Box,
): { x: number; y: number; seg: RoadSegment } | null {
  let best: { x: number; y: number; seg: RoadSegment } | null = null;
  let bestD = maxPx * maxPx;
  for (const seg of segments) {
    const part: [[number, number], [number, number]] | null = box ? clipSegment(seg.a, seg.b, box) : [seg.a, seg.b];
    if (!part) continue;
    const a = project(part[0]);
    const b = project(part[1]);
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    const len = dx * dx + dy * dy;
    const t = len > 0 ? Math.max(0, Math.min(1, ((p.x - a.x) * dx + (p.y - a.y) * dy) / len)) : 0;
    const x = a.x + t * dx;
    const y = a.y + t * dy;
    const d = (x - p.x) ** 2 + (y - p.y) ** 2;
    if (d <= bestD) {
      bestD = d;
      best = { x, y, seg };
    }
  }
  return best;
}
