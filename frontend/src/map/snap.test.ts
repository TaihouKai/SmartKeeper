import { clipSegment, nearestRoad, roadSegments } from "./snap";
import type { DisplayMap } from "./types";

const map: DisplayMap = {
  type: "FeatureCollection",
  id: "m",
  name: "m",
  origin: { lon: 0, lat: 0 },
  bounds_lonlat: [0, 0, 100, 100],
  attribution: "osm",
  features: [
    { type: "Feature", geometry: { type: "LineString", coordinates: [[0, 0], [100, 0]] }, properties: { id: "r1", kind: "road", name: "Long Road", height: 0, min_height: 0, top: 0 } },
    { type: "Feature", geometry: { type: "LineString", coordinates: [[50, 10], [50, 100]] }, properties: { id: "r2", kind: "road", name: "", height: 0, min_height: 0, top: 0 } },
    { type: "Feature", geometry: { type: "Polygon", coordinates: [[[0, 0], [1, 0], [1, 1], [0, 0]]] }, properties: { id: "b", kind: "building", name: "", height: 9, min_height: 0, top: 9 } },
  ],
};
const flat = ([x, y]: [number, number]) => ({ x, y });

describe("road snapping", () => {
  const segs = roadSegments(map);
  it("splits only roads into segments", () => {
    expect(segs.map((s) => s.id)).toEqual(["r1", "r2"]);
  });
  it("lands on the foot of the perpendicular, not on a vertex", () => {
    const hit = nearestRoad(segs, flat, { x: 70, y: 4 }, 20);
    expect(hit?.seg.id).toBe("r1");
    expect(hit?.x).toBeCloseTo(70);
    expect(hit?.y).toBeCloseTo(0);
  });
  it("picks the nearer road", () => {
    expect(nearestRoad(segs, flat, { x: 47, y: 30 }, 20)?.seg.id).toBe("r2");
  });
  it("gives nothing when no road is close enough", () => {
    expect(nearestRoad(segs, flat, { x: 20, y: 50 }, 20)).toBeNull();
  });
  it("only looks at the part of a road inside the box", () => {
    expect(clipSegment([0, 0], [100, 0], [40, -5, 60, 5])).toEqual([
      [40, 0],
      [60, 0],
    ]);
    expect(clipSegment([0, 10], [100, 10], [40, -5, 60, 5])).toBeNull();
    expect(nearestRoad(segs, flat, { x: 20, y: 2 }, 30, [40, -5, 60, 5])?.x).toBeCloseTo(40);
  });
});
