import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";
import type { Schemas } from "../api/client";
import { formatDuration } from "../ui/components";

/** 自己的一个角色：此刻的位置（米）、所在的楼、能飞到离地多高（不能飞是 0）。 */
export type OwnChar = {
  ref: string;
  name: string;
  pos?: { x: number; y: number; z: number } | null;
  inside?: string | null;
  fly?: number;
  /** 交通工具：在开的（坐骑也算）、坐在谁的车上、谁请他上车、身边能带上车的人、身边能开的自己的车 */
  ride?: Ride;
  /** 在空中失去了飞行、正在坠落：从多高、写下的应对 */
  falling?: { height: number; response: string } | null;
};
type Named = { ref: string; label: string };

/** 能勾“和他一起走”的自己的角色：坐在车上的跟着驾驶者走（带上车的人不用勾，勾了也走不了），坠落中的哪也去不了。 */
export function companionsFor(actor: string, own: OwnChar[]): OwnChar[] {
  return own.filter((o) => o.ref !== actor && !o.ride?.riding && !o.falling);
}
export type Ride = {
  vehicle: { id: string | null; label: string; seats: number; passengers: Named[]; pending: Named[] } | null;
  riding: Named | null;
  offer: Named | null;
  boardable: Named[];
  drivable: { id: string; label: string }[];
};

/** 自己角色能用的一个技能或动作（行动栏里的一格）。 */
export type Skill = Schemas["SkillView"] & { owner: string };

/** 地图上的一个地方：发给服务器的写法、给人看的名字、离地多高（米；拖下一段时目标名牌从这个高度起）。 */
export type Spot = { to: Schemas["SpotIn"]; label: string; z: number };

/** 本回合行动列表里的一条：谁去哪（谁和他一起走）、谁用什么技能对谁。
 * 去哪 = 计划里的一个停靠点：从这个角色的上一个停靠点（没有就是现在的位置）走或飞过去；
 * 路径点和终点在规则上一样（到了都可以接着做别的事），只是写法不同。 */
export type Planned = {
  key: string;
  actor: string;
  to?: Spot;
  /** 停靠点是路径点还是终点 */
  stop?: "via" | "end";
  companions: string[];
  entry?: string;
  target?: { ref: string; label: string };
  /** 范围技能瞄准的地方（在地图上瞄的，不选人） */
  aim?: Spot;
  params: Record<string, number>;
  /** 原地待着、什么也不做的秒数 */
  waitSeconds?: number;
};

type Ctx = {
  own: OwnChar[];
  skills: Skill[];
  plan: Planned[];
  actor: string;
  setActor: (ref: string) => void;
  /** 正在设置对象和参数的技能（行动栏或角色卡上点了“使用”） */
  configuring: Skill | null;
  setConfiguring: (s: Skill | null) => void;
  /** 正在地图上瞄的范围技能（参数已经选好） */
  aiming: Aiming | null;
  setAiming: (a: Aiming | null) => void;
  add: (p: Omit<Planned, "key">) => void;
  update: (key: string, p: Partial<Planned>) => void;
  remove: (key: string) => void;
  clear: () => void;
  /** 走路时沿路走（地图左下角的开关；不沿路是绕开楼走最短的）。计划里所有的移动都按它算 */
  roads: boolean;
  setRoads: (on: boolean) => void;
};

const ROADS_KEY = "sk.roads";

function savedRoads(): boolean {
  try {
    return window.localStorage.getItem(ROADS_KEY) !== "0";
  } catch {
    return true;
  }
}

/** 正在地图上瞄的范围技能和选好的参数。 */
export type Aiming = { skill: Skill; params: Record<string, number> };

const PlanContext = createContext<Ctx | null>(null);

/** 本回合行动列表的状态（放在游戏页上：地图上设目的地、角色卡上点“使用”也往里加）。 */
export function usePlanState(own: OwnChar[], skills: Skill[]): Ctx {
  const [plan, setPlan] = useState<Planned[]>([]);
  const [chosen, setActor] = useState("");
  const [configuring, setConfiguring] = useState<Skill | null>(null);
  const [aiming, setAiming] = useState<Aiming | null>(null);
  const [roads, setRoadsState] = useState(savedRoads);
  const setRoads = useCallback((on: boolean) => {
    setRoadsState(on);
    try {
      window.localStorage.setItem(ROADS_KEY, on ? "1" : "0");
    } catch {
      // 存不了（隐私模式）就只在这一页里记着
    }
  }, []);
  const actor = own.some((o) => o.ref === chosen) ? chosen : (own[0]?.ref ?? "");
  const add = useCallback((p: Omit<Planned, "key">) => setPlan((xs) => [...xs, { ...p, key: `${Date.now()}-${Math.random()}` }]), []);
  const update = useCallback((key: string, p: Partial<Planned>) => setPlan((xs) => xs.map((x) => (x.key === key ? { ...x, ...p } : x))), []);
  const remove = useCallback((key: string) => setPlan((xs) => xs.filter((x) => x.key !== key)), []);
  const clear = useCallback(() => setPlan([]), []);
  // 勾了“一起走”之后又上了车（或开始坠落）的人不再算同伴：跟着驾驶者走，勾选框也不再显示
  const live = useMemo(
    () =>
      plan.map((p) => {
        const ok = new Set(companionsFor(p.actor, own).map((o) => o.ref));
        return p.companions.every((c) => ok.has(c)) ? p : { ...p, companions: p.companions.filter((c) => ok.has(c)) };
      }),
    [plan, own],
  );
  return useMemo(
    () => ({ own, skills, plan: live, actor, setActor, configuring, setConfiguring, aiming, setAiming, add, update, remove, clear, roads, setRoads }),
    [own, skills, live, actor, configuring, aiming, add, update, remove, clear, roads, setRoads],
  );
}

export function ActionPlanProvider({ value, children }: { value: Ctx; children: ReactNode }) {
  return <PlanContext.Provider value={value}>{children}</PlanContext.Provider>;
}

export function useActionPlan(): Ctx {
  const c = useContext(PlanContext);
  if (!c) throw new Error("useActionPlan outside ActionPlanProvider");
  return c;
}

/** “名字=值”的可选值：显示的名字和数值。 */
export function choiceParts(choice: string): { label: string; value: number } {
  const i = choice.lastIndexOf("=");
  if (i < 0) return { label: choice, value: Number(choice) || 0 };
  return { label: choice.slice(0, i), value: Number(choice.slice(i + 1)) || 0 };
}

/** 这个角色计划里在 key 这一条之前的最后一个停靠点（下一段从这里出发）；没有是 null（从现在的位置出发）。
 * key 不给是整个计划的最后一个。 */
export function lastStop(plan: Planned[], actor: string, key?: string): Spot | null {
  let out: Spot | null = null;
  for (const p of plan) {
    if (key !== undefined && p.key === key) break;
    if (p.actor === actor && p.to) out = p.to;
  }
  return out;
}

/** 发给服务器的写法。 */
export function toCompose(p: Planned, roads: boolean): Schemas["ComposeItemIn"] {
  return {
    actor: p.actor,
    to: p.to?.to ?? null,
    roads,
    companions: p.companions,
    entry: p.entry ?? null,
    target: p.target ? { ref: p.target.ref } : p.aim?.to.point ? { point: p.aim.to.point } : null,
    params: p.params,
    wait_seconds: Math.round(p.waitSeconds ?? 0),
  };
}

/** 一条行动写成一句话（给玩家看，也记进“我的行动”）。 */
export function describePlanned(p: Planned, own: OwnChar[], skills: Skill[], t: (k: string, v?: Record<string, string>) => string): string {
  const name = (ref: string) => own.find((o) => o.ref === ref)?.name ?? "?";
  const who = p.companions.length ? t("plan.together", { who: name(p.actor), with: p.companions.map(name).join(t("intel.list_sep")) }) : name(p.actor);
  const parts: string[] = [];
  if (p.to) parts.push(t(p.stop === "via" ? "plan.move_via" : "plan.move", { who, where: p.to.label }));
  if (p.entry) {
    const sk = skills.find((s) => s.entity_id === p.actor && s.name === p.entry);
    const chosen = Object.entries(p.params)
      .map(([k, v]) => {
        const def = sk?.params.find((x) => x.name === k);
        const named = def?.choices.map(choiceParts).find((c) => c.value === v);
        return `${def?.label || k} ${named ? named.label : String(v)}`;
      })
      .join(t("intel.list_sep"));
    const on = p.target?.label ?? p.aim?.label;
    const base = on ? t("plan.use_on", { who: name(p.actor), skill: p.entry, target: on }) : t("plan.use", { who: name(p.actor), skill: p.entry });
    parts.push(chosen ? t("plan.with_params", { action: base, params: chosen }) : base);
  }
  if (p.waitSeconds) parts.push(t("plan.wait", { who: name(p.actor), time: formatDuration(t, p.waitSeconds) }));
  return parts.join(t("intel.list_sep"));
}
