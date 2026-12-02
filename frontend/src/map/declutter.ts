/** 一个名牌：底边中点在屏幕上的位置（像素），宽高。 */
export type Label = { x: number; y: number; w: number; h: number };

const GAP = 2;

/** 名牌互相盖住时往上错开：按给的顺序一个个放，碰到已经放好的就挪到它上面，直到不和任何一个重叠。
 * 返回每个名牌往上挪的像素（0 是不用挪）。名牌的横向位置不变，挪上去的还在本人的正上方。 */
export function stackLabels(labels: Label[], fixed: Label[] = []): number[] {
  // fixed：不挪、名牌也不能盖住的东西（例如每个人位置上的点）
  const placed: { l: number; r: number; t: number; b: number }[] = fixed.map(({ x, y, w, h }) => ({ l: x - w / 2, r: x + w / 2, t: y - h, b: y }));
  return labels.map(({ x, y, w, h }) => {
    const l = x - w / 2;
    const r = x + w / 2;
    let b = y;
    for (;;) {
      const hit = placed.find((p) => l < p.r + GAP && r > p.l - GAP && b - h < p.b + GAP && b > p.t - GAP);
      if (!hit) break;
      b = hit.t - GAP;
    }
    placed.push({ l, r, t: b - h, b });
    return y - b;
  });
}
