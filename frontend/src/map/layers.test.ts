import { applyChanges, heightCode, sphereSlices } from "./layers";
import type { DisplayMap } from "./types";

const square: GeoJSON.Polygon = { type: "Polygon", coordinates: [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]] };
const map: DisplayMap = {
  type: "FeatureCollection",
  id: "m",
  name: "m",
  origin: { lon: 0, lat: 0 },
  bounds_lonlat: [0, 0, 1, 1],
  attribution: "osm",
  features: [
    { type: "Feature", geometry: square, properties: { id: "a", kind: "building", name: "", height: 30, min_height: 0, top: 30 } },
    { type: "Feature", geometry: square, properties: { id: "b", kind: "building", name: "", height: 30, min_height: 5, top: 30 } },
    { type: "Feature", geometry: square, properties: { id: "c", kind: "building", name: "", height: 30, min_height: 0, top: 30 } },
  ],
};

describe("applyChanges", () => {
  it("cuts destroyed buildings", () => {
    const out = applyChanges(map, [
      { feature: "a", status: "destroyed", above_z: 12 },
      { feature: "b", status: "destroyed", above_z: null },
    ]);
    const by = Object.fromEntries(out.features.map((f) => [f.properties.id, f.properties]));
    expect(by.a?.render_height).toBe(12);
    expect(by.a?.destroyed).toBe(true);
    expect(by.b?.render_height).toBe(5);
    expect(by.c?.destroyed).toBe(false);
    expect(by.c?.render_height).toBe(30);
  });
});

describe("heightCode", () => {
  it("describes heights", () => {
    expect(heightCode(30, { height: 30 }).key).toBe("map.height.roof");
    expect(heightCode(7, { height: 30 })).toEqual({ key: "map.height.floor", params: { floor: 3, m: 7 } });
    expect(heightCode(100)).toEqual({ key: "map.height.above", params: { m: 100 } });
    expect(heightCode(0).key).toBe("map.height.ground");
    expect(heightCode(-6)).toEqual({ key: "map.height.below", params: { m: 6 } });
  });
});

describe("sphereSlices", () => {
  it("stacks discs from the ground to the top of the sphere, widest at the centre", () => {
    const s = sphereSlices({ lon: 139.7, lat: 35.66, z: 0, radius: 100, kind: "sight" }, 10);
    expect(s.length).toBe(10);
    // 按角度切：越靠近顶越薄
    expect(s[9]!.properties.top - s[9]!.properties.base).toBeLessThan(s[0]!.properties.top - s[0]!.properties.base);
    expect(s[0]!.properties.base).toBe(0);
    expect(s[s.length - 1]!.properties.top).toBeCloseTo(100);
    const width = (i: number) => Math.abs(s[i]!.geometry.coordinates[0]![0]![0]! - 139.7);
    expect(width(0)).toBeGreaterThan(width(9));
    expect(width(9)).toBeLessThan(width(0) * 0.2); // 最顶上一层很小，不是大圆盘
  });
  it("draws nothing for a closed channel", () => {
    expect(sphereSlices({ lon: 0, lat: 0, z: 0, radius: 0, kind: "presence" })).toEqual([]);
  });
});
