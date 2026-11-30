import { describe, expect, it } from "vitest";
import { statusLow, statusText } from "./status";

describe("statusText", () => {
  it("writes resources as current / max and flags only their name", () => {
    expect(statusText({ name: "mp", label: "MP", value: 119.06, max: 120 })).toBe("MP 119.1 / 120");
    expect(statusText({ name: "riding", label: "Riding", value: true })).toBe("Riding");
    expect(statusText({ name: "spd", label: "Speed", value: 70, unit: "m/min" })).toBe("Speed 70 m/min");
    expect(statusLow({ name: "hp", label: "HP", value: 5, max: 22 })).toBe(true);
    expect(statusLow({ name: "hp", label: "HP", value: 22, max: 22 })).toBe(false);
  });
});
