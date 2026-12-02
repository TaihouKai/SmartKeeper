import { describe, expect, it } from "vitest";
import { convexHull } from "./hull";

describe("convexHull", () => {
  it("keeps only the outer points", () => {
    const pts = [
      { x: 0, y: 0 },
      { x: 2, y: 0 },
      { x: 1, y: 1 },
      { x: 2, y: 2 },
      { x: 0, y: 2 },
      { x: 1, y: 0 },
    ];
    const h = convexHull(pts);
    expect(h).toHaveLength(4);
    expect(h).not.toContainEqual({ x: 1, y: 1 });
    expect(h).not.toContainEqual({ x: 1, y: 0 });
  });
  it("leaves fewer than three points alone", () => {
    expect(convexHull([{ x: 1, y: 1 }])).toEqual([{ x: 1, y: 1 }]);
  });
});
