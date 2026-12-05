import type { Schemas } from "../api/client";
import { useI18n } from "../i18n";
import { Markdown } from "../ui/markdown";
import { factText } from "./intel";

export type Ev = Schemas["EventOut"];

const MENTION = /@\[([^\]\n]{1,80})\]\(([A-Za-z0-9_:.,-]{1,80})\)/g;

/** 显示时把 `@[文字](ref)` 换成 `@文字`。 */
export function prettyMentions(text: string): string {
  return text.replace(MENTION, (_m, label: string) => `@${label}`);
}

/** 事件的原文（@ 提到的人和地方保留链接写法，显示时再决定怎么画）。 */
export function eventText(e: Ev): string {
  const text = e.payload.text;
  return typeof text === "string" ? text : "";
}

/** 玩家自己的角色掷的一次骰（rolls_shown 事件里的一行，引擎给的）。 */
type DiceRow = {
  who?: string;
  what?: string;
  kind?: "check" | "defense" | "save" | "effect";
  op?: string;
  rolls?: number[];
  total?: number;
  result?: string;
  success?: boolean | null;
  hit?: boolean | null;
  against?: string; // 对方应对的结果等级
};

function num(x: number | undefined): string {
  return x === undefined ? "?" : String(Math.round(x * 100) / 100);
}

/** 一次掷骰写成一行：谁、什么检定、骰子点数、总数、结果等级、命中没有。 */
export function diceLine(r: DiceRow, t: (k: string, p?: Record<string, string>) => string): string {
  const p = {
    who: r.who ?? "",
    what: r.what || t("dice.unnamed"),
    dice: (r.rolls ?? []).map(String).join(t("dice.sep")),
    total: num(r.total),
  };
  if (r.kind === "effect") return t(r.op === "damage" ? "dice.damage" : "dice.effect", p);
  let tail = r.result ? t("dice.result", { result: r.result }) : r.success === true ? t("dice.success") : r.success === false ? t("dice.failure") : "";
  if (r.hit === true) tail += t("dice.hit");
  else if (r.hit === false) tail += t("dice.miss");
  if (r.against) tail += t("dice.against", { result: r.against });
  const key = r.kind === "defense" ? "dice.defense" : r.kind === "save" ? "dice.save" : "dice.check";
  return t(key, { ...p, tail });
}

/** 一条事件写成什么：谁说的、内容、内容是不是 Markdown、样式（反馈、行动、系统消息……）。 */
export type Described = { who: string; body: string; md: boolean; cls: string };

export function describeEvent(e: Ev, t: (k: string, p?: Record<string, string>) => string): Described {
  let who = "";
  if (e.actor === "kp") who = t("event.kp");
  else if (e.actor === "me") who = t("event.me");
  else if (e.actor === "anonymous") who = t("event.anonymous");
  else if (e.actor === "player") who = e.actor_name ?? "?";
  let body: string;
  let md = false; // 审核意见是 Markdown
  let cls = "sk-event";
  switch (e.type) {
    case "round_opened":
      body = t("event.round_opened", { round: String(e.payload.round ?? "") });
      cls += " sys";
      break;
    case "round_closed":
      body = t("event.round_closed", { round: String(e.payload.round ?? "") });
      cls += " sys";
      break;
    case "feedback":
      body = eventText(e);
      cls += " feedback";
      who = t("event.feedback");
      break;
    case "action_declared":
      body = eventText(e);
      cls += " action";
      who = t("event.my_action");
      break;
    case "identity_assigned":
      body = `${String(e.payload.name ?? "")} — ${String(e.payload.description ?? "")}`;
      who = t("event.identity");
      break;
    case "character_approved":
    case "character_rejected":
      body = String(e.payload.comments ?? "");
      md = true;
      who = t(e.type === "character_approved" ? "event.approved" : "event.rejected");
      break;
    case "character_submitted":
      body = t("event.submitted");
      cls += " sys";
      break;
    case "reaction_requested": {
      const entry = String(e.payload.entry ?? "");
      const by = e.payload.who;
      // 不暴露名字的攻击：只知道挨了一下
      const key = entry ? "react.by" : "react.by_hidden";
      body = typeof by === "string" && by ? t(key, { who: by, entry, defender: "" }) : t(`${key === "react.by" ? "react.by_unknown" : "react.by_unknown_hidden"}`, { entry, defender: "" });
      who = t("event.react");
      cls += " feedback";
      break;
    }
    case "instant_result":
      body = eventText(e);
      cls += " feedback";
      who = t("event.feedback");
      break;
    case "instant_used": {
      const on = e.payload.on;
      const key = on === true ? "event.instant_on" : on === false ? "event.instant_off" : "event.instant";
      body = t(key, { who: String(e.payload.name ?? ""), entry: String(e.payload.entry ?? "") });
      cls += " sys";
      break;
    }
    case "entry_noticed": {
      const entry = typeof e.payload.entry === "string" ? e.payload.entry : "";
      const by = e.payload.who;
      // 不暴露名字的技能（例如平时挥剑）：只知道有人用了点什么
      const key = entry ? "event.noticed" : "event.noticed_unknown";
      body = typeof by === "string" && by ? t(`${key}_who`, { who: by, entry }) : t(key, { entry });
      who = t("event.sense");
      break;
    }
    case "charge_noticed": {
      // 只知道有人在蓄力：看得见的知道是谁（外貌），只感到气息的不知道；不知道朝哪里、对谁
      const by = e.payload.who;
      body = typeof by === "string" && by ? t("event.charge_who", { who: by }) : t("event.charge");
      who = t("event.sense");
      cls += " feedback";
      break;
    }
    case "alliance_notice": {
      const kind = String(e.payload.kind ?? "");
      body = t(`alliance.n.${kind}${e.payload.mine ? "_mine" : ""}`, { who: String(e.payload.label ?? "") });
      who = t("event.alliance");
      break;
    }
    case "rolls_shown": {
      const rows = (Array.isArray(e.payload.rolls) ? e.payload.rolls : []) as DiceRow[];
      body = rows.map((r) => diceLine(r, t)).join("\n");
      who = t("event.dice");
      break;
    }
    case "intel_gained": {
      const facts = (Array.isArray(e.payload.facts) ? e.payload.facts : []) as Schemas["IntelFact"][];
      body = t("intel.gained", { who: String(e.payload.label ?? ""), facts: facts.map((f) => factText(f, t)).join(t("intel.list_sep")) });
      who = t("event.intel");
      break;
    }
    default:
      body = eventText(e);
  }
  if (e.type === "pm_kp" && e.payload.kind === "opening") who = t("event.opening");
  return { who, body, md, cls };
}

/** 一条事件的显示：系统事件用消息代码渲染，其余显示原文。可选“引用”按钮。 */
export function EventRow({ e, onQuote }: { e: Ev; onQuote?: (seq: number) => void }) {
  const { t } = useI18n();
  const d = describeEvent(e, t);
  const { who, md, cls } = d;
  const body = prettyMentions(d.body);
  return (
    <div className={cls}>
      {who && <span className="who">{who}</span>}
      {md ? (
        <div className="text md">
          <Markdown text={body} />
        </div>
      ) : (
        <span className="text">{body}</span>
      )}
      {onQuote && (
        <button className="sk-link quote" onClick={() => onQuote(e.seq)} title={t("event.quote")}>
          {t("event.quote")}
        </button>
      )}
    </div>
  );
}
