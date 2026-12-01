import { describe, expect, it } from "vitest";
import { buildingUnder, ghostHeight, toMeters, type Footprint } from "./drag";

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
