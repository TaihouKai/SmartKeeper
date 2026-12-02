/** 地图上的人：一个圆点正好在他的位置，名牌在点的右边（名牌左上角离点 LABEL_DX、LABEL_DY 像素）。
 * 名牌互相盖住时只把名牌往上挪（setShift），点不动，点到名牌连一根细线。 */

/** 点的直径（像素） */
export const DOT = 10;
export const LABEL_DX = 9;
export const LABEL_DY = -11;

export interface EntityTag {
  /** 交给地图标记的元素：大小为 0，正好在位置上（anchor center） */
  root: HTMLDivElement;
  /** 名牌旁边一栏（名牌、下面可以再放按钮） */
  side: HTMLDivElement;
  /** 名牌往上挪多少像素（0 是不挪） */
  setShift: (px: number) => void;
}

/** kind：名牌的样式（sk-marker-own 之类，空的是别人），外层换成 sk-ent-own 之类。 */
export function entityTag(label: HTMLElement, kind: string): EntityTag {
  const root = document.createElement("div");
  // 外层用自己的样式名（sk-ent-own 之类），名牌上的 sk-marker-* 只有名牌有：按样式数人的时候不会数两遍
  root.className = ["sk-ent", ...kind.split(/\s+/).filter(Boolean).map((c) => c.replace(/^sk-marker-/, "sk-ent-"))].join(" ");
  const dot = document.createElement("div");
  dot.className = "sk-ent-dot";
  const leader = document.createElement("div");
  leader.className = "sk-ent-leader";
  const side = document.createElement("div");
  side.className = "sk-ent-side";
  side.append(label);
  root.append(leader, dot, side);
  const setShift = (px: number) => {
    side.style.transform = px > 0.5 ? `translateY(${-px}px)` : "";
    if (px > 0.5) {
      // 细线从点连到名牌左边的中间
      const dy = LABEL_DY + label.offsetHeight / 2 - px;
      leader.style.width = `${Math.hypot(LABEL_DX, dy)}px`;
      leader.style.transform = `rotate(${Math.atan2(dy, LABEL_DX)}rad)`;
      leader.style.display = "block";
    } else leader.style.display = "none";
  };
  setShift(0);
  return { root, side, setShift };
}
