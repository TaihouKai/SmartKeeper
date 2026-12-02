import { stackLabels } from "./declutter";

describe("stackLabels", () => {
  it("leaves labels that do not touch where they are", () => {
    expect(stackLabels([{ x: 0, y: 100, w: 40, h: 16 }, { x: 100, y: 100, w: 40, h: 16 }])).toEqual([0, 0]);
  });
  it("lifts an overlapping label right above the one placed first", () => {
    const [a, b] = stackLabels([{ x: 0, y: 100, w: 60, h: 16 }, { x: 10, y: 95, w: 80, h: 18 }]);
    expect(a).toBe(0);
    // 第二个的底边挪到第一个的顶边（84）再往上 2 像素
    expect(95 - b!).toBe(82);
  });
  it("keeps stacking when the spot above is taken too", () => {
    const shifts = stackLabels([
      { x: 0, y: 100, w: 50, h: 16 },
      { x: 0, y: 100, w: 50, h: 16 },
      { x: 0, y: 100, w: 50, h: 16 },
    ]);
    expect(shifts).toEqual([0, 18, 36]);
  });
  it("does not cover the fixed things (the dots) either", () => {
    // 点占 95..105；名牌底边在 104，盖住了点：挪到点的上面（底边 93）
    expect(stackLabels([{ x: 0, y: 104, w: 40, h: 16 }], [{ x: 0, y: 105, w: 10, h: 10 }])).toEqual([11]);
  });
});
