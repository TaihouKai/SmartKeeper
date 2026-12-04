import { describe, expect, it } from "vitest";
import { OneAtATime } from "./oneAtATime";

function later() {
  const asked: { n: number; answer: () => void }[] = [];
  const run = (n: number) => () =>
    new Promise<number>((resolve) => {
      asked.push({ n, answer: () => resolve(n) });
    });
  return { asked, run };
}

const flush = () => new Promise((r) => setTimeout(r, 0));

describe("OneAtATime", () => {
  it("asks one at a time and skips to the newest question", async () => {
    const got: number[] = [];
    const q = new OneAtATime<number>((v) => got.push(v));
    const { asked, run } = later();
    q.ask(run(1));
    q.ask(run(2));
    q.ask(run(3));
    expect(asked.map((a) => a.n)).toEqual([1]);
    asked[0]!.answer();
    await flush();
    // 2 被 3 顶掉了，只问 3
    expect(asked.map((a) => a.n)).toEqual([1, 3]);
    asked[1]!.answer();
    await flush();
    expect(got).toEqual([1, 3]);
  });

  it("drops what is on the way after drop()", async () => {
    const got: number[] = [];
    const q = new OneAtATime<number>((v) => got.push(v));
    const { asked, run } = later();
    q.ask(run(1));
    q.ask(run(2));
    q.drop();
    asked[0]!.answer();
    await flush();
    expect(got).toEqual([]);
    expect(asked.map((a) => a.n)).toEqual([1]);
    q.ask(run(4));
    await flush();
    asked[1]!.answer();
    await flush();
    expect(got).toEqual([4]);
  });
});
