import { describe, expect, it } from "vitest";
import { whereCode } from "./where";

describe("whereCode", () => {
  it("gives the floor inside a building, the height in the air and nothing on the street", () => {
    expect(whereCode(18, "b1", 60)).toEqual({ key: "map.height.floor", params: { floor: 7, m: 18 } });
    expect(whereCode(0, "b1", 60)).toEqual({ key: "map.height.floor", params: { floor: 1, m: 0 } });
    expect(whereCode(60, "b1", 60)?.key).toBe("map.height.roof");
    expect(whereCode(40, null, null)).toEqual({ key: "map.height.above", params: { m: 40 } });
    expect(whereCode(0, null, null)).toBeNull();
  });
});
