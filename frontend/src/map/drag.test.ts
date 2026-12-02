import { describe, expect, it } from "vitest";
import { buildingUnder, ghostHeight, roofAt, surfaceAt, toMeters, topOf, type Footprint } from "./drag";

describe("toMeters", () => {
  it("matches the server's projection to within a few centimetres near the origin", () => {
    // 服务器（pyproj 等距方位投影）算的：(139.71, 35.665) -> (905.43, 554.81)；(139.69, 35.65) -> (-905.60, -1109.48)
    const o = { lon: 139.7, lat: 35.66 };
    const a = toMeters(o, 139.71, 35.665);
    expect(a.x).toBeCloseTo(905.43, 0);
    expect(a.y).toBeCloseTo(554.81, 0);
    const b = toMeters(o, 139.69, 35.65);
    expect(Math.abs(b.x + 905.6)).toBeLessThan(0.2);
    expect(Math.abs(b.y + 1109.48)).toBeLessThan(0.2);
  });
});

describe("buildingUnder", () => {
  const sq = (x0: number, y0: number, x1: number, y1: number): [number, number][] => [
    [x0, y0],
    [x1, y0],
    [x1, y1],
    [x0, y1],
    [x0, y0],
  ];
  const fps: Footprint[] = [
    { id: "low", name: "Low", height: 10, box: [0, 0, 2, 2], polys: [[sq(0, 0, 2, 2), sq(0.5, 0.5, 1, 1)]] },
    { id: "tall", name: "Tall", height: 30, box: [1.5, 1.5, 3, 3], polys: [[sq(1.5, 1.5, 3, 3)]] },
  ];
  it("finds the tallest building whose footprint covers the point, skipping courtyards", () => {
    expect(buildingUnder(fps, 0.2, 0.2)?.id).toBe("low");
    expect(buildingUnder(fps, 0.7, 0.7)).toBeNull(); // 天井
    expect(buildingUnder(fps, 1.8, 1.8)?.id).toBe("tall");
    expect(buildingUnder(fps, 5, 5)).toBeNull();
  });
});

describe("ghostHeight", () => {
  it("stays between the ground and the ceiling, never inside a building", () => {
    expect(ghostHeight(40, null, 30)).toBe(30);
    expect(ghostHeight(-3, null, 30)).toBe(0);
    expect(ghostHeight(5, 12, 30)).toBe(12); // 正下方有楼：停在楼顶
    expect(ghostHeight(20, 12, 30)).toBe(20); // 在楼顶上空
    expect(ghostHeight(20, null, 0)).toBe(0); // 不会飞：在地面
    expect(ghostHeight(20, 12, 0)).toBe(12); // 不会飞：楼顶
  });
});

describe("surfaceAt", () => {
  const sq = (x0: number, y0: number, x1: number, y1: number): [number, number][] => [
    [x0, y0],
    [x1, y0],
    [x1, y1],
    [x0, y1],
    [x0, y0],
  ];
  const fps: Footprint[] = [
    { id: "low", name: "Low", height: 10, box: [0, 0, 1, 1], polys: [[sq(0, 0, 1, 1)]] },
    { id: "tall", name: "Tall", height: 30, box: [1.5, 1.5, 3, 3], polys: [[sq(1.5, 1.5, 3, 3)]] },
    { id: "bridge", name: "Bridge", height: 40, base: 20, box: [5, 0, 6, 1], polys: [[sq(5, 0, 6, 1)]] },
    { id: "back", name: "Back", height: 60, box: [2, 3.5, 3, 4], polys: [[sq(2, 3.5, 3, 4)]] },
  ];
  // 视线：越高的地方投在越南边（相机在南边往北看）
  const ray = (x: number, y0: number) => (z: number): [number, number] => [x, y0 - 0.02 * z];
  it("pointing at the edge of a roof stays on the roof, though the ground under the cursor is beyond the building", () => {
    const r = surfaceAt(fps, ray(2.5, 3.5), 0); // 30 米处在楼里（2.9），地面上在楼外（3.5）
    expect(r.roof?.id).toBe("tall");
    expect(r.z).toBe(30);
    expect(r.lat).toBeCloseTo(2.9);
  });
  it("pointing at a wall goes to the top of that wall", () => {
    const r = surfaceAt(fps, ray(2.5, 1.8), 0); // 30 米处在楼外（1.2），地面上在楼里（1.8）：碰到南墙
    expect(r.roof?.id).toBe("tall");
    expect(r.z).toBe(30);
    expect(r.lat).toBeGreaterThanOrEqual(1.5);
    expect(r.lat).toBeLessThan(1.51);
  });
  it("misses every building: the ground, or the height a flyer wants", () => {
    expect(surfaceAt(fps, ray(4, 4), 0)).toEqual({ lon: 4, lat: 4, z: 0, roof: null });
    const over = surfaceAt(fps, ray(0.5, 0.5), 20); // 20 米高，低楼只有 10 米
    expect(over.roof).toBeNull();
    expect(over.z).toBe(20);
  });
  it("passes under a raised building and takes the nearer of two", () => {
    expect(surfaceAt(fps, ray(5.5, 0.2), 0)).toMatchObject({ z: 0, roof: null }); // 20 米以上在天桥南边，从桥下穿过去
    const r = surfaceAt(fps, ray(2.5, 3.55), 0); // 先碰到 tall 的楼顶；再往下才会碰到后面 back 的墙
    expect(r.roof?.id).toBe("tall");
  });
});

describe("roofAt", () => {
  const sq = (x0: number, y0: number, x1: number, y1: number): GeoJSON.Polygon => ({ type: "Polygon", coordinates: [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]] });
  // 一栋楼两块：裙楼 30 米（整个底座），塔楼 180 米（只占东半边）
  const features = [
    { type: "Feature" as const, geometry: sq(0, 0, 2, 1), properties: { id: "b", kind: "building", height: 30, top: 180 } },
    { type: "Feature" as const, geometry: sq(1, 0, 2, 1), properties: { id: "b", kind: "building", height: 180, top: 180 } },
    { type: "Feature" as const, geometry: sq(5, 5, 6, 6), properties: { id: "c", kind: "building", height: 9, top: 9 } },
  ];
  it("is the top of the highest piece of that building over the point", () => {
    expect(roofAt(features, "b", 0.5, 0.5)).toBe(30);
    expect(roofAt(features, "b", 1.5, 0.5)).toBe(180);
  });
  it("falls back to the whole building's top off its pieces, and is null for an unknown id", () => {
    expect(roofAt(features, "b", 3, 3)).toBe(180);
    expect(roofAt(features, "c", 5.5, 5.5)).toBe(9);
    expect(roofAt(features, "zz", 0.5, 0.5)).toBeNull();
  });
});

describe("sloped roofs", () => {
  // 一个三角面：(0,0) 高 10、(2,0) 高 10、(0,2) 高 30 —— 顶面 z = 10 + 10·lat（经纬度当平面坐标）
  const tri: Footprint = { id: "g", name: "Gable", height: 30, slope: [10, 0, 10], box: [0, 0, 2, 2], polys: [[[[0, 0], [2, 0], [0, 2], [0, 0]]]] };
  it("the roof height under a point follows the slope", () => {
    expect(topOf(tri, 0.5, 0.5)).toBeCloseTo(15);
    expect(buildingUnder([tri], 0.5, 1)?.id).toBe("g");
  });
  it("dragging onto a sloped roof stops where the line of sight meets the slope", () => {
    // 视线：越高投得越南（lat 越小）
    const ray = (x: number, y0: number) => (z: number): [number, number] => [x, y0 - 0.02 * z];
    const r = surfaceAt([tri], ray(0.3, 1.2), 0);
    expect(r.roof?.id).toBe("g");
    // 碰到的地方满足 z = 10 + 10·lat、lat = 1.2 - 0.02·z
    expect(r.z).toBeCloseTo(10 + 10 * r.lat, 6);
    expect(r.lat).toBeCloseTo(1.2 - 0.02 * r.z, 6);
  });
  it("roofAt reads the plane from the map data", () => {
    const origin = { lon: 0, lat: 0 };
    const k = toMeters(origin, 0, 1).y; // 1 度纬度是多少米
    const features = [
      { type: "Feature" as const, geometry: { type: "Polygon" as const, coordinates: [[[0, 0], [2, 0], [0, 2], [0, 0]]] }, properties: { id: "g", kind: "building", height: 30, top: 30, plane: [10, 0, 10 / k] as [number, number, number] } },
    ];
    expect(roofAt(features, "g", 0.5, 0.5, origin)).toBeCloseTo(15, 3);
  });
});
