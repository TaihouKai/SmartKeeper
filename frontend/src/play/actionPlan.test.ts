import { describe, expect, it } from "vitest";
import { companionsFor, describePlanned, toCompose, type OwnChar, type Ride } from "./actionPlan";

const ride = (riding: boolean): Ride => ({ vehicle: null, riding: riding ? { ref: "a", label: "A" } : null, offer: null, boardable: [], drivable: [] });

describe("companionsFor", () => {
  it("offers only own characters free to walk along", () => {
    const own: OwnChar[] = [
      { ref: "a", name: "A", ride: ride(false) },
      { ref: "b", name: "B", ride: ride(true) }, // 已经坐在 A 的车上：跟着走，不用勾
      { ref: "c", name: "C", falling: { height: 40, response: "" } },
      { ref: "d", name: "D" },
    ];
    expect(companionsFor("a", own).map((o) => o.ref)).toEqual(["d"]);
  });
});

describe("waiting", () => {
  it("sends the minutes as seconds and reads as a wait", () => {
    const p = { key: "k", actor: "a", companions: [], params: {}, waitSeconds: 2 };
    expect(toCompose(p).wait_seconds).toBe(2);
    const t = (k: string, v?: Record<string, string>) => `${k}:${v?.who ?? ""}:${v?.time ?? v?.s ?? ""}`;
    expect(describePlanned(p, [{ ref: "a", name: "A" }], [], t)).toBe("plan.wait:A:time.s::2");
  });
});
