import { describe, expect, it } from "vitest";
import { companionsFor, describePlanned, lastStop, toCompose, type OwnChar, type Ride } from "./actionPlan";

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
    expect(toCompose(p, true).wait_seconds).toBe(2);
    const t = (k: string, v?: Record<string, string>) => `${k}:${v?.who ?? ""}:${v?.time ?? v?.s ?? ""}`;
    expect(describePlanned(p, [{ ref: "a", name: "A" }], [], t)).toBe("plan.wait:A:time.s::2");
  });
});

describe("lastStop", () => {
  it("chains each character's legs: the next one starts at that character's previous stop", () => {
    const spot = (n: number) => ({ to: { point: { x: n, y: 0, z: 0 } }, label: `S${n}`, z: n });
    const plan = [
      { key: "1", actor: "a", to: spot(1), stop: "via" as const, companions: [], params: {} },
      { key: "2", actor: "b", to: spot(2), companions: [], params: {} },
      { key: "3", actor: "a", companions: [], params: {}, waitSeconds: 5 }, // 到了路径点等一会
      { key: "4", actor: "a", to: spot(4), stop: "end" as const, companions: [], params: {} },
    ];
    expect(lastStop(plan, "a", "1")).toBeNull(); // 第一段从现在的位置出发
    expect(lastStop(plan, "a", "4")?.label).toBe("S1");
    expect(lastStop(plan, "a")?.label).toBe("S4");
    expect(lastStop(plan, "b")?.label).toBe("S2");
    expect(toCompose(plan[0]!, true).to).toEqual({ point: { x: 1, y: 0, z: 0 } });
    expect(toCompose(plan[0]!, false).roads).toBe(false); // 地图上的“沿路走”开关
  });
});

describe("area skills", () => {
  it("send the aimed spot as a point target and read as used at that spot", () => {
    const aim = { to: { point: { x: 10, y: 20, z: 30 } }, label: "P", z: 30 };
    const p = { key: "k", actor: "a", entry: "beam", aim, companions: [], params: {} };
    expect(toCompose(p, true).target).toEqual({ point: { x: 10, y: 20, z: 30 } });
    const t = (k: string, v?: Record<string, string>) => `${k}:${v?.target ?? ""}`;
    expect(describePlanned(p, [{ ref: "a", name: "A" }], [], t)).toBe("plan.use_on:P");
  });
});
