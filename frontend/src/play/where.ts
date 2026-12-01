import { heightCode } from "../map/layers";

/** 别人在哪个高度，给玩家找过去用：在楼里是第几层（或楼顶），在楼外离地的是离地多少米，站在楼外地面上的不写（返回 null）。
 *  buildingHeight 是他所在那栋楼的高度（不在楼里或不知道时是 null）。 */
export function whereCode(z: number, inside: string | null | undefined, buildingHeight: number | null): { key: string; params: Record<string, number> } | null {
  if (inside && buildingHeight !== null) return heightCode(z, { height: buildingHeight });
  if (Math.abs(z) < 0.5) return null;
  return heightCode(z);
}
