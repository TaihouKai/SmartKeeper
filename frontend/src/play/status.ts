import type { Schemas } from "../api/client";

type StatusValue = Schemas["StatusValue"];

/** 状态栏上的数：保留一位小数（魔力每分钟变化，会有零头）。 */
function num(v: number): string {
  return String(Math.round(v * 10) / 10);
}

/** 状态栏上的一项写成一小段：是/否的只写名字；有上限的写“当前 / 上限”。 */
export function statusText(s: StatusValue): string {
  if (typeof s.value === "boolean") return s.label;
  const unit = s.unit ? ` ${s.unit}` : "";
  if (typeof s.value === "string") return `${s.label} ${s.value}`;
  const top = s.max !== null && s.max !== undefined ? ` / ${num(s.max)}` : "";
  return `${s.label} ${num(s.value)}${top}${unit}`;
}

/** 有上限、只剩四分之一或更少：标红提醒。 */
export function statusLow(s: StatusValue): boolean {
  return typeof s.value === "number" && !!s.max && s.max > 0 && s.value <= s.max / 4;
}
