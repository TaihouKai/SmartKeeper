import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, call, withGame, type Schemas } from "../api/client";
import { useI18n } from "../i18n";
import { IntelFacts } from "./intel";
import { statusLow, statusText } from "./status";
import { whereCode } from "./where";
import { MapView, featureCenter, heightCode, roofAt, toMeters, type AimPoint, type AreaView, type DisplayMap, type GhostView, type MarkerView, type Pick, type PlaceView, type RouteView, type SightArea, type SphereView } from "../map";
import { MapPanel, isShown, type Channel, type Shown } from "./MapPanel";
import type { PlaceTarget } from "./PlaceText";
import { ErrorBox, LangSwitch, formatDuration, formatGameTime } from "../ui/components";
import { useAction, usePoll } from "../ui/hooks";
import { ReactionPanel } from "./ReactionPanel";
import { showNumber, withUnit } from "../ui/choices";
import { ChatPanel, type ChannelKey, type Mentionable } from "./ChatPanel";
import { ActionPlanProvider, lastStop, usePlanState, useActionPlan, type Planned, type Skill, type Spot } from "./actionPlan";
import { describeError } from "../ui/errors";

/** 地图上点选的地方：位置（经纬度和米制坐标）、点到的地物（没有是空地）、我的角色走过去要多久。 */
type Picked = {
  lon: number;
  lat: number;
  x: number;
  y: number;
  // height：楼顶的高度（点到的那一块；楼由几个部件组成时各块不同）；top：整栋最高的顶（层数按它算）
  feature: { id: string; name: string; kind: string; height: number; top: number } | null;
  list: Schemas["TravelOut"][];
  title?: string; // 起了名字的地点：卡片上写这个名字
  z?: number; // 这个地点的高度（例如楼里的某一层）
};

const FLOOR_M = 3; // 一层按 3 米算（和地图的高度说明一致）

/** 点选卡片：这是哪里、走过去要多久；可以设成计划里的停靠点（路径点或终点；建筑可以选地面、楼顶或第几层），
 * 有名字的可以在行动里提到它。停在空中的点在地图上拖名牌放。 */
function PickCard({ picked, onStop, onMention, onClose }: { picked: Picked; onStop: (label: string, z: number, kind: "via" | "end") => void; onMention: () => void; onClose: () => void }) {
  const { t } = useI18n();
  const f = picked.feature;
  const height = f && f.kind === "building" ? Math.max(0, f.height) : 0;
  const top = f && f.kind === "building" ? Math.max(height, f.top) : 0;
  const floors = Math.max(1, Math.floor(top / FLOOR_M));
  const z0 = picked.z ?? 0;
  const [where, setWhere] = useState<"ground" | "floor" | "roof">(height > 0 && z0 > 0 ? (Math.abs(z0 - height) < 0.5 ? "roof" : "floor") : "ground");
  const [floor, setFloor] = useState(Math.floor(z0 / FLOOR_M) + 1);
  const z = where === "roof" ? height : where === "floor" ? Math.min(top, (Math.min(Math.max(floor, 1), floors) - 1) * FLOOR_M) : 0;
  const place = picked.title || f?.name || (f ? t(`map.kind.${f.kind}`) : t("kp.a_point"));
  const h = heightCode(z, height ? { height } : null);
  const heightText = t(h.key, Object.fromEntries(Object.entries(h.params).map(([k, v]) => [k, String(v)])));
  const label = where === "ground" ? place : `${place} · ${heightText}`;
  return (
    <div className="pl-travel sk-card">
      <div className="pl-pick-head">
        <strong>{place}</strong>
        {f && place !== t(`map.kind.${f.kind}`) && <span className="sk-hint">{picked.title && f.name && f.name !== picked.title ? `${f.name} · ` : ""}{t(`map.kind.${f.kind}`)}</span>}
        {height > 0 && <span className="sk-hint">{t("map.building_size", { m: String(Math.round(top)), n: String(floors) })}</span>}
      </div>
      {height > 0 && (
        <div className="pl-pick-height">
          <label className="sk-inline">
            <input type="radio" checked={where === "ground"} onChange={() => setWhere("ground")} /> {t("map.height.ground")}
          </label>
          <label className="sk-inline">
            <input type="radio" checked={where === "floor"} onChange={() => setWhere("floor")} />{" "}
            <input type="number" min={1} max={floors} value={floor} onFocus={() => setWhere("floor")} onChange={(e) => setFloor(Number(e.target.value) || 1)} /> {t("map.floor_unit")}
          </label>
          <label className="sk-inline">
            <input type="radio" checked={where === "roof"} onChange={() => setWhere("roof")} /> {t("map.height.roof")}
          </label>
        </div>
      )}
      <ul>
        {picked.list.map((x) => (
          <li key={x.ref}>
            {x.name}: {x.seconds === null || x.seconds === undefined ? t("play.travel_none") : t(x.fly ? "play.travel_fly" : "play.travel_walk", { time: formatDuration(t, x.seconds) })}
          </li>
        ))}
      </ul>
      <div className="sk-row">
        <button className="sk-primary" title={t("plan.stop_via_hint")} onClick={() => onStop(label, z, "via")}>
          {t("plan.stop_via")}
        </button>
        <button title={t("plan.stop_end_hint")} onClick={() => onStop(label, z, "end")}>
          {t("plan.stop_end")}
        </button>
        {(picked.title || f?.name) && <button onClick={onMention}>{t("map.mention_it")}</button>}
        <button className="sk-link" onClick={onClose}>
          {t("play.close")}
        </button>
      </div>
    </div>
  );
}

/** 顶栏：游戏内时间、轮到谁、角色卡、规则书、剧本、语言。只显示自己的时间和状态，没有回合数和全局进度。 */
function TopBar({ status, onSheet }: { status: Schemas["StatusOut"] | null; onSheet: () => void }) {
  const { t, lang } = useI18n();
  const phase = !status ? "" : status.game_status === "ended" ? t("status.ended") : status.game_status === "running" ? t(`status.me.${status.me}`) : t("status.not_started");
  return (
    <header className="pl-top sk-statusbar">
      {status && <span className="pl-time">{formatGameTime(status.start_time, status.game_seconds, lang)}</span>}
      <span className={`pl-phase ${status?.me === "act" ? "go" : ""}`}>{phase}</span>
      <span className="pl-spacer" />
      <button type="button" className="sk-link" onClick={onSheet}>
        {t("play.tab.sheet")}
      </button>
      <a href={withGame("/rulebook")} target="_blank" rel="noreferrer">
        {t("handbook.title")}
      </a>
      <a href={withGame("/scenario")} target="_blank" rel="noreferrer">
        {t("handbook.scenario")}
      </a>
      <a href="/">{t("join.to_lobby")}</a>
      <LangSwitch onChange={(l) => void api.POST("/api/lang", { body: { lang: l } })} />
    </header>
  );
}

/** 地图下面的“身边”：我每个角色此刻感知到的人、见过的人、结盟。点名字就是在行动里 @ 他。 */
function ScenePanel({
  scene,
  onPick,
  onRename,
  canTalk,
  onTalk,
  whereOf,
}: {
  scene: Schemas["SceneOut"];
  whereOf: (p: Schemas["PresenceOut"]) => string | null;
  onPick: (p: Pick) => void;
  onRename: (ref: string, label: string, note: string) => Promise<void>;
  canTalk: boolean;
  onTalk: (from: string, to: string) => void;
}) {
  const { t } = useI18n();
  const allies = usePoll(() => call(api.GET("/api/alliances")), 10_000);
  const ally = useAction();
  const allyDo = (fn: () => Promise<unknown>) =>
    void ally.run(async () => {
      await fn();
      void allies.refresh();
    });
  const propose = (ref: string) => allyDo(() => call(api.POST("/api/alliances", { body: { ref } })));
  const [editing, setEditing] = useState<string | null>(null);
  const [label, setLabel] = useState("");
  const [note, setNote] = useState("");
  const rename = (ref: string, l: string, n: string) => {
    setEditing(ref);
    setLabel(l);
    setNote(n);
  };
  const pending = (allies.data?.incoming.length ?? 0) > 0;
  // 有提议或盟友时展开（有人等我回应时更要看见）
  const anyAlliance = pending || (allies.data?.outgoing.length ?? 0) + (allies.data?.allies.length ?? 0) > 0;
  // 知道已经死了的人不列在“见过的人”里（数据里还在：能 @，旧消息里的名字照样认得）
  const seenAlive = scene.seen.filter((s) => !s.dead);
  return (
    <div className="pl-scene">
      {scene.entities.map((e) => (
        <section key={e.ref} className="pl-scene-block">
          <h4>
            {e.name} <span className="sk-hint">{t("play.presence")}</span>
          </h4>
          {(e.status ?? []).length > 0 && (
            <p className="pl-status">
              {(e.status ?? []).map((x) => (
                <span key={x.name} className={statusLow(x) ? "pl-status-item pl-status-low" : "pl-status-item"}>
                  {statusText(x)}
                </span>
              ))}
            </p>
          )}
          {e.presence.length === 0 && <p className="sk-hint">{t("play.nobody")}</p>}
          {(e.placements ?? []).length > 0 && (
            <p className="sk-hint">
              {t("play.placements")} {(e.placements ?? []).map((x) => (x.mine ? x.label : t("play.placement_unknown"))).join("、")}
            </p>
          )}
          <ul className="pl-people">
            {e.presence.map((p) => (
              <li key={p.ref}>
                <button type="button" className={p.sensed ? "pl-person pl-person-sensed" : "pl-person"} onClick={() => onPick({ kind: "entity", ref: p.ref, label: p.label })} title={t(p.sensed ? "play.sensed_hint" : "play.mention_hint")}>
                  @{p.label}
                </button>
                {whereOf(p) && <span className="sk-hint"> {whereOf(p)}</span>}
                {p.sensed && <span className="sk-hint"> {t("play.sensed")}</span>}
                {p.dead && <span className="sk-hint"> {t("play.dead")}</span>}
                {p.note && <span className="sk-hint"> {p.note}</span>}
                {!p.sensed && <span className="pl-person-actions">
                  {canTalk && !p.dead && (
                    <button type="button" className="sk-link" onClick={() => onTalk(e.ref, p.ref)}>
                      {t("play.talk")}
                    </button>
                  )}
                  {!p.dead && (
                    <button type="button" className="sk-link" onClick={() => propose(p.ref)}>
                      {t("alliance.propose")}
                    </button>
                  )}
                  <button type="button" className="sk-link" onClick={() => rename(p.ref, p.label, p.note)}>
                    {t("play.rename")}
                  </button>
                </span>}
              </li>
            ))}
          </ul>
        </section>
      ))}
      {seenAlive.length > 0 && (
        <section className="pl-scene-block">
          <h4>{t("play.seen")}</h4>
          <ul className="pl-people">
            {seenAlive.map((s) => (
              <li key={s.ref}>
                <button type="button" className="pl-person" onClick={() => onPick({ kind: "entity", ref: s.ref, label: s.label })} title={t("play.mention_hint")}>
                  @{s.label}
                </button>
                {s.note && <span className="sk-hint"> {s.note}</span>}
                <span className="pl-person-actions">
                  <button type="button" className="sk-link" onClick={() => rename(s.ref, s.label, s.note)}>
                    {t("play.rename")}
                  </button>
                  <button type="button" className="sk-link" onClick={() => propose(s.ref)}>
                    {t("alliance.propose")}
                  </button>
                </span>
                {(s.intel ?? []).length > 0 && (
                  <details className="sk-intel-box">
                    <summary>{t("play.intel", { n: String((s.intel ?? []).length) })}</summary>
                    <IntelFacts facts={s.intel ?? []} />
                  </details>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}
      {editing && (
        <section className="pl-scene-block pl-rename">
          <label>
            {t("play.handle_label")}
            <input value={label} onChange={(e) => setLabel(e.target.value)} />
          </label>
          <label>
            {t("play.handle_note")}
            <input value={note} onChange={(e) => setNote(e.target.value)} />
          </label>
          <div className="sk-row">
            <button className="sk-primary" onClick={() => void onRename(editing, label, note).then(() => setEditing(null))}>
              {t("common.save")}
            </button>
            <button className="sk-link" onClick={() => setEditing(null)}>
              {t("common.cancel")}
            </button>
          </div>
        </section>
      )}
      <details className="pl-scene-block pl-alliance" open={anyAlliance}>
        <summary>
          <strong>{t("alliance.title")}</strong>
          {pending && <span className="pl-badge">{allies.data?.incoming.length}</span>}
        </summary>
        <p className="sk-hint">{t("alliance.hint")}</p>
        <ErrorBox error={ally.error} />
        {allies.data && allies.data.incoming.length + allies.data.outgoing.length + allies.data.allies.length === 0 && <p className="sk-hint">{t("alliance.none")}</p>}
        <ul>
          {(allies.data?.incoming ?? []).map((x) => (
            <li key={x.id}>
              {t("alliance.incoming", { who: x.who })}{" "}
              <button className="sk-link" onClick={() => allyDo(() => call(api.POST("/api/alliances/{item}/answer", { params: { path: { item: x.id } }, body: { accept: true } })))}>
                {t("alliance.accept")}
              </button>
              <button className="sk-link" onClick={() => allyDo(() => call(api.POST("/api/alliances/{item}/answer", { params: { path: { item: x.id } }, body: { accept: false } })))}>
                {t("alliance.decline")}
              </button>
            </li>
          ))}
          {(allies.data?.outgoing ?? []).map((x) => (
            <li key={x.id}>
              {t("alliance.outgoing", { who: x.who })}{" "}
              <button className="sk-link" onClick={() => allyDo(() => call(api.DELETE("/api/alliances/{item}", { params: { path: { item: x.id } } })))}>
                {t("alliance.cancel")}
              </button>
            </li>
          ))}
          {(allies.data?.allies ?? []).map((x) => (
            <li key={x.id}>
              {t("alliance.ally", { who: x.who })}{" "}
              <button className="sk-link" onClick={() => allyDo(() => call(api.DELETE("/api/alliances/{item}", { params: { path: { item: x.id } } })))}>
                {t("alliance.break")}
              </button>
            </li>
          ))}
        </ul>
      </details>
    </div>
  );
}

/** 自己放的、范围是球的设置物（整栋楼的不算）：球心和半径。 */
function ownSpheres(placements: Schemas["PlacementOut"][]): { lon: number; lat: number; z: number; radius: number }[] {
  return placements.filter((x) => x.mine && !x.building && x.radius > 0).map((x) => ({ lon: x.pos.lon, lat: x.pos.lat, z: x.pos.z, radius: x.radius }));
}

/** 角色卡：从顶栏打开的侧栏。数值、条目、状态、改动记录。 */
function SheetDrawer({ onClose, onUse }: { onClose: () => void; onUse: (s: Skill) => void }) {
  const { t } = useI18n();
  const { skills } = useActionPlan();
  const sheets = usePoll(() => call(api.GET("/api/sheets")), 30_000);
  const rules = usePoll(() => call(api.GET("/api/rules")), 600_000);
  const [hist, setHist] = useState<string | null>(null);
  return (
    <aside className="sk-drawer pl-sheet" aria-label={t("play.tab.sheet")}>
      <div className="sk-drawer-head">
        <h3>{t("play.tab.sheet")}</h3>
        <button type="button" className="sk-link" onClick={onClose}>
          {t("play.close")}
        </button>
      </div>
      {(sheets.data ?? []).map((s) => {
        const tpl = ((rules.data?.templates ?? []) as unknown as Schemas["EntityTemplate"][]).find((x) => x.name === s.template);
        const fdef = (k: string) => tpl?.fields?.find((f) => f.name === k);
        const ddef = (k: string) => tpl?.derived?.find((d) => d.name === k);
        const sheet = s.sheet as { name?: string; fields?: Record<string, unknown>; groups?: Record<string, { name: string; description?: string }[]>; statuses?: { tag: string }[]; items?: { name: string; description?: string; qty?: number }[] };
        return (
          <section key={s.entity_id} className="pl-sheet-card">
            <h3>{s.label || sheet.name}</h3>
            {skills.some((x) => x.entity_id === s.entity_id) && (
              <div className="pl-skills">
                <strong>{t("skill.title")}</strong>
                <ul>
                  {skills
                    .filter((x) => x.entity_id === s.entity_id)
                    .map((x) => (
                      <li key={x.name}>
                        <button type="button" className="sk-primary" disabled={x.cooldown} onClick={() => onUse(x)}>
                          {t("skill.use")}
                        </button>{" "}
                        <b>{x.name}</b> <span className="sk-hint">{x.group_label || x.group}{x.toggle_on !== null && x.toggle_on !== undefined ? ` · ${t(x.toggle_on ? "plan.on" : "plan.off")}` : ""}{x.cooldown ? ` · ${t("skill.cooldown")}` : ""}</span>
                        {x.description && <div className="sk-hint pl-skill-desc">{x.description}</div>}
                      </li>
                    ))}
                </ul>
              </div>
            )}
            <table className="sk-table">
              <tbody>
                {Object.entries(sheet.fields ?? {}).map(([k, v]) => (
                  <tr key={k}>
                    <th>{fdef(k)?.label || k}</th>
                    <td>{typeof v === "boolean" ? t(v ? "sheet.yes" : "sheet.no") : typeof v === "number" ? (fdef(k)?.choices?.length ? showNumber(fdef(k)?.choices, v) : withUnit(v, fdef(k)?.unit)) : String(v)}</td>
                  </tr>
                ))}
                {s.derived.map((d) => (
                  <tr key={d.name}>
                    <th>{ddef(d.name)?.label || d.name}</th>
                    <td>{d.text != null ? d.text || "—" : withUnit(d.value, ddef(d.name)?.unit)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {Object.entries(sheet.groups ?? {}).map(([g, entries]) => (
              <details key={g}>
                <summary>
                  <strong>{tpl?.groups?.find((x) => x.name === g)?.label || g}</strong> <span className="sk-hint">({entries.length})</span>
                </summary>
                <ul>
                  {entries.map((en, i) => (
                    <li key={i}>
                      <strong>{en.name}</strong> <span className="sk-hint">{en.description}</span>
                    </li>
                  ))}
                </ul>
              </details>
            ))}
            <div className="pl-items">
              <strong>{t("sheet.items")}</strong>
              {(sheet.items ?? []).length === 0 ? (
                <span className="sk-hint"> {t("sheet.items_none")}</span>
              ) : (
                <ul>
                  {(sheet.items ?? []).map((it) => (
                    <li key={it.name}>
                      <b>{it.name}</b>
                      {(it.qty ?? 1) > 1 && ` ×${it.qty}`} {it.description && <span className="sk-hint">{it.description}</span>}
                    </li>
                  ))}
                </ul>
              )}
            </div>
            {(sheet.statuses ?? []).length > 0 && (
              <p>
                <strong>{t("sheet.statuses")}</strong> {(sheet.statuses ?? []).map((x) => x.tag).join(", ")}
              </p>
            )}
            <button className="sk-link" onClick={() => setHist(hist === s.entity_id ? null : s.entity_id)}>
              {t("sheet.history")} ({s.history.length})
            </button>
            {hist === s.entity_id && (
              <ul className="sk-hint">
                {s.history.map((h, i) => (
                  <li key={i}>
                    {t("sheet.change", { path: h.path, old: JSON.stringify(h.old), new: JSON.stringify(h.new) })}
                    {h.source_seq ? ` #${h.source_seq}` : ""} · {t(`sheet.source.${h.source_kind}`)}
                  </li>
                ))}
              </ul>
            )}
          </section>
        );
      })}
    </aside>
  );
}

/** 游戏页：一屏。左边地图和身边的人，右边聊天（KP、广播、对话、私聊都是会话）；角色卡在侧栏。每 10 秒左右轮询。 */
export function PlayPage() {
  const { t, lang } = useI18n();
  const [channel, setChannel] = useState<ChannelKey>("kp");
  const [draft, setDraft] = useState("");
  const [quotes, setQuotes] = useState<number[]>([]);
  const [sheetOpen, setSheetOpen] = useState(false);
  const inTalk = channel.startsWith("talk:");
  const status = usePoll(() => call(api.GET("/api/status")), 10_000);
  const events = usePoll(() => call(api.GET("/api/events", { params: { query: { since: 0 } } })), 8_000);
  const scene = usePoll(() => call(api.GET("/api/scene")), 10_000);
  const skills = usePoll(() => call(api.GET("/api/skills")), 15_000);
  const map = usePoll(async () => (await call(api.GET("/api/map"))) as unknown as DisplayMap, 3_600_000);
  const talks = usePoll(() => call(api.GET("/api/talks")), inTalk ? 2_000 : 6_000, [inTalk]);
  const [picked, setPicked] = useState<Picked | null>(null);
  const [focus, setFocus] = useState<{ lon: number; lat: number; key: number } | null>(null);
  const err = useAction();
  const evs = events.data ?? [];
  // 来了新消息（例如 KP 的反馈、新一轮开始）：马上刷新状态和场景，不等各自的定时刷新
  const lastSeq = evs.length ? evs[evs.length - 1]!.seq : 0;
  useEffect(() => {
    if (!lastSeq) return;
    void status.refresh();
    void scene.refresh();
    void skills.refresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [lastSeq]);
  const refresh = () => {
    void status.refresh();
    void events.refresh();
    void scene.refresh();
    void talks.refresh();
    void skills.refresh();
  };
  const mentionables: Mentionable[] = useMemo(() => {
    const s = scene.data;
    if (!s) return [];
    const out = new Map<string, Mentionable>();
    s.entities.forEach((e) => out.set(e.ref, { ref: e.ref, label: e.name, kind: t("at.own") }));
    s.seen.forEach((p) => out.set(p.ref, { ref: p.ref, label: p.label, kind: t("at.seen") }));
    s.entities.forEach((e) => e.presence.forEach((p) => out.set(p.ref, { ref: p.ref, label: p.label, kind: t("at.near") })));
    // 我知道名字的地点：在楼里地面上的写成这栋楼，其余写成坐标（带高度）
    for (const p of s.places ?? []) {
      const ref = p.feature && p.pos.z < 0.5 ? `feature:${p.feature}` : `point:${Math.round(p.pos.x * 10) / 10},${Math.round(p.pos.y * 10) / 10},${Math.round(p.pos.z * 10) / 10}`;
      out.set(`place:${p.id}`, { ref, label: p.name, kind: t("at.place") });
    }
    return [...out.values()];
  }, [scene.data, t]);
  // 本回合行动：自己的角色、能用的技能和动作；行动列表（地图上设目的地、角色卡上点“使用”也往里加）
  const own = useMemo(() => {
    const s = scene.data;
    const ents = s?.entities ?? [];
    // 引用 -> 叫法：自己的角色是名字，别人是代号
    const labels = new Map<string, string>();
    for (const e of ents) labels.set(e.ref, e.name);
    for (const e of ents) for (const p of e.presence) if (!labels.has(p.ref)) labels.set(p.ref, p.label);
    for (const x of s?.seen ?? []) if (!labels.has(x.ref)) labels.set(x.ref, x.label);
    const named = (ref: string) => ({ ref, label: labels.get(ref) ?? "?" });
    const cars = new Map((s?.vehicles ?? []).map((v) => [v.id, v.label]));
    return ents.map((e) => ({
      ref: e.ref,
      name: e.name,
      pos: e.pos ? { x: e.pos.x, y: e.pos.y, z: e.pos.z } : null,
      inside: e.inside,
      fly: e.fly_ceiling ?? 0,
      falling: e.falling ? { height: e.falling.height, response: e.falling.response ?? "" } : null,
      ride: {
        vehicle: e.vehicle ? { id: e.vehicle.id ?? null, label: e.vehicle.label, seats: e.vehicle.seats, passengers: (e.vehicle.passengers ?? []).map(named), pending: (e.vehicle.pending ?? []).map(named) } : null,
        riding: e.riding ? named(e.riding) : null,
        offer: e.ride_offer ? named(e.ride_offer) : null,
        boardable: (e.boardable ?? []).map(named),
        drivable: (e.drivable ?? []).map((id) => ({ id, label: cars.get(id) ?? id })),
      },
    }));
  }, [scene.data]);
  const skillList = useMemo<Skill[]>(() => {
    const names = new Map(own.map((o) => [o.ref, o.name]));
    return (skills.data ?? []).map((s) => ({ ...s, owner: names.get(s.entity_id) ?? "?" }));
  }, [skills.data, own]);
  const planState = usePlanState(own, skillList);
  const collecting = status.data?.game_status === "running" && (status.data.me === "act" || status.data.me === "change" || status.data.me === "submitted");
  // 路线：正在走的（服务器给的剩余路线）和行动列表里还没提交的移动（问服务器会怎么走）
  // 计划里的每一段从这个角色的上一个停靠点出发：上一个停靠点变了（删了、插了一条）就重新问
  const legKey = (p: Planned) => `${planState.roads ? "r" : "f"}|${p.key}|${JSON.stringify(lastStop(planState.plan, p.actor, p.key)?.to ?? null)}|${JSON.stringify(p.to?.to ?? null)}`;
  const [plannedRoutes, setPlannedRoutes] = useState<Record<string, { coords: [number, number, number][]; stops: [number, number, number][] }>>({});
  useEffect(() => {
    let alive = true;
    for (const p of planState.plan) {
      const key = legKey(p);
      if (!p.to || plannedRoutes[key]) continue;
      const body = { actor: p.actor, to: p.to.to, start: lastStop(planState.plan, p.actor, p.key)?.to ?? null, roads: planState.roads };
      void call(api.POST("/api/route", { body }))
        .then((r) => {
          if (alive) setPlannedRoutes((x) => ({ ...x, [key]: { coords: r.points.map((q) => [q.lon, q.lat, q.z] as [number, number, number]), stops: r.stops.map((q) => [q.lon, q.lat, q.z] as [number, number, number]) } }));
        })
        .catch(() => undefined); // 算不出来就不画
    }
    return () => {
      alive = false;
    };
  }, [planState.plan, planState.roads]); // eslint-disable-line react-hooks/exhaustive-deps
  // 拖名牌（加一站）或拖计划里的停靠点（挪一站）：拖动中、松手后的目标。问服务器经过它的几段怎么走（只认最后一次问的）：
  // 加一站是“这个角色最后一站 -> 这里”；挪一站是“上一站 -> 这里”和“这里 -> 下一站”
  const [dragging, setDragging] = useState<GhostView | null>(null);
  const [dropped, setDropped] = useState<GhostView | null>(null);
  type Leg = { coords: [number, number, number][]; seconds: number; fly: boolean } | { error: unknown };
  // 最近一次问到的路线：拖动中一动就发新的问题，回答到之前一直画着上一条（不清掉，不闪）；
  // 问题按顺序编号，晚到的旧回答不会盖掉新的。key 是问的那个位置（松手后的菜单只认正好是这一点的回答）
  const [ghostRoute, setGhostRoute] = useState<{ key: string; legs: Leg[] } | null>(null);
  const ghostSeq = useRef({ sent: 0, shown: 0 });
  const ghostNow = dragging ?? dropped;
  const STOP = "stop:";
  // 正在挪的那一站（计划里的条目）和它的角色；不是挪站时是 null
  const moving = ghostNow?.ref.startsWith(STOP) ? (planState.plan.find((p) => p.key === ghostNow.ref.slice(STOP.length)) ?? null) : null;
  const nextStop = (p: Planned) => {
    const mine = planState.plan.filter((q) => q.actor === p.actor && q.to);
    return mine[mine.findIndex((q) => q.key === p.key) + 1] ?? null;
  };
  // 经过目标 to 的几段：[起点, 终点]（null 是现在的位置）
  const legsThrough = (g: GhostView, to: Schemas["SpotIn"]): { actor: string; start: Schemas["SpotIn"] | null; to: Schemas["SpotIn"] }[] => {
    if (!g.ref.startsWith(STOP)) return [{ actor: g.ref, start: lastStop(planState.plan, g.ref)?.to ?? null, to }];
    const p = planState.plan.find((q) => q.key === g.ref.slice(STOP.length));
    if (!p) return [];
    const next = nextStop(p);
    return [{ actor: p.actor, start: lastStop(planState.plan, p.actor, p.key)?.to ?? null, to }, ...(next?.to ? [{ actor: p.actor, start: to, to: next.to.to }] : [])];
  };
  const fetchLegs = async (g: GhostView): Promise<Leg[]> => {
    const to = ghostSpot(g);
    if (!to) return [];
    return Promise.all(
      legsThrough(g, to).map((body) =>
        call(api.POST("/api/route", { body: { ...body, roads: planState.roads } }))
          .then((r): Leg => ({ coords: r.points.map((q) => [q.lon, q.lat, q.z] as [number, number, number]), seconds: r.seconds, fly: r.fly }))
          .catch((error: unknown): Leg => ({ error })),
      ),
    );
  };
  const ghostSpot = (g: GhostView): Schemas["SpotIn"] | null => {
    const o = map.data?.origin;
    if (!o) return null;
    const { x, y } = toMeters(o, g.lon, g.lat);
    return { point: { x: Math.round(x * 10) / 10, y: Math.round(y * 10) / 10, z: g.z } };
  };
  const ghostKey = ghostNow ? `${planState.roads ? "r" : "f"}|${ghostNow.ref}|${ghostNow.lon.toFixed(7)}|${ghostNow.lat.toFixed(7)}|${ghostNow.z}` : "";
  useEffect(() => {
    if (!ghostNow) {
      // 不拖了：丢掉画着的和还没回来的
      ghostSeq.current.shown = ghostSeq.current.sent;
      setGhostRoute(null);
      return;
    }
    const n = ++ghostSeq.current.sent;
    const key = ghostKey;
    void fetchLegs(ghostNow).then((legs) => {
      if (n <= ghostSeq.current.shown) return; // 更新的回答已经画了，或者已经不拖了
      ghostSeq.current.shown = n;
      setGhostRoute({ key, legs });
    });
  }, [ghostKey]); // eslint-disable-line react-hooks/exhaustive-deps
  // 拖完一站：先问一遍经过它的几段，都走得通才换过去；走不通就留在原处，说明原因
  const moveStop = (g: GhostView) =>
    void err.run(async () => {
      const p = planState.plan.find((q) => q.key === g.ref.slice(STOP.length));
      const to = ghostSpot(g);
      if (!p || !to) return;
      const bad = (await fetchLegs(g)).find((x) => "error" in x);
      if (bad && "error" in bad) throw bad.error;
      planState.update(p.key, { to: { to, label: stopLabel(g), z: g.z } });
    });
  const onGhost = (g: GhostView | null, done: boolean) => {
    if (!g) {
      setDragging(null);
      setDropped(null);
      return;
    }
    if (done) {
      setDragging(null);
      if (g.ref.startsWith(STOP)) moveStop(g);
      else setDropped(g);
    } else {
      setDropped(null);
      setDragging(g);
    }
  };
  // 拖动中鼠标每动一下 dragging 都是新的：路线只看“在不在拖”，不跟着每一下重算（不然停靠点的标记一直重建、闪）
  const isDragging = dragging !== null;
  const hasGhost = ghostNow !== null;
  const routes = useMemo<RouteView[]>(
    () => [
      ...(scene.data?.entities ?? [])
        .filter((e) => e.route.length >= 2)
        .map((e) => {
          const coords = e.route.map((q) => [q.lon, q.lat, q.z] as [number, number, number]);
          return { coords, stops: coords.slice(-1), planned: false };
        }),
      ...planState.plan
        .filter((p) => plannedRoutes[legKey(p)])
        // 正在挪的那一站：进出它的两段换成正在拖的预览
        .filter((p) => !moving || !isDragging || (p.key !== moving.key && p.key !== nextStop(moving)?.key))
        .map((p) => {
          const n = planState.plan.filter((q) => q.actor === p.actor && q.to).findIndex((q) => q.key === p.key) + 1;
          const who = own.find((o) => o.ref === p.actor);
          return {
            ...plannedRoutes[legKey(p)]!,
            labels: [p.stop === "end" ? "⚑" : String(n)],
            planned: true,
            drag: collecting && who ? { ref: `${STOP}${p.key}`, label: who.name, ceiling: who.fly ?? 0 } : undefined,
          };
        }),
      ...(ghostRoute && hasGhost ? ghostRoute.legs.flatMap((x) => ("coords" in x ? [{ coords: x.coords, stops: [], planned: true, ghost: true }] : [])) : []),
    ],
    [scene.data, planState.plan, plannedRoutes, ghostRoute, hasGhost, moving, isDragging, own, collecting], // eslint-disable-line react-hooks/exhaustive-deps
  );
  // 瞄范围技能：范围从这个角色出手的地方（计划里他最后一个停靠点，没有是现在的位置）朝瞄准的那一点展开。
  // 瞄准点一变就问服务器范围的样子和谁在里面（只认最后一次问的）；点地图确定后加进行动列表
  const aiming = planState.aiming;
  const aimFrom = aiming ? lastStop(planState.plan, aiming.skill.entity_id) : null;
  const aimZ0 = aimFrom?.z ?? own.find((o) => o.ref === aiming?.skill.entity_id)?.pos?.z ?? 0;
  const aimMode = useMemo(() => (aiming ? { z0: aimZ0 } : null), [aiming]); // eslint-disable-line react-hooks/exhaustive-deps
  const [aimAt, setAimAt] = useState<AimPoint | null>(null);
  type AimShot = { rings: [number, number, number][][]; hits: string[]; inRange: boolean; buildings: string[] } | { error: unknown };
  // 最近一次问到的范围：鼠标一动就发新的问题，回答到之前一直显示上一个（不清掉，不闪）；
  // 问题按顺序编号，晚到的旧回答不会盖掉新的
  const [aimShot, setAimShot] = useState<AimShot | null>(null);
  const aimSeq = useRef({ sent: 0, shown: 0 });
  const aimSpot = (g: AimPoint): Schemas["SpotIn"] | null => ghostSpot({ ref: "", lon: g.lon, lat: g.lat, z: g.z, roof: null, place: "", label: "" });
  const askAim = (actor: string, entry: string, point: Schemas["Point"], start: Schemas["SpotIn"] | null): Promise<AimShot> =>
    call(api.POST("/api/aim", { body: { actor, entry, point, start } }))
      .then((r): AimShot => ({ rings: r.rings.map((ring) => ring.map((q) => [q.lon, q.lat, q.z] as [number, number, number])), hits: r.hits, inRange: r.in_range, buildings: r.buildings ?? [] }))
      .catch((error: unknown): AimShot => ({ error }));
  const aimKey = aiming && aimAt ? `${aiming.skill.entity_id}|${aiming.skill.name}|${JSON.stringify(aimFrom?.to ?? null)}|${aimAt.lon.toFixed(7)}|${aimAt.lat.toFixed(7)}|${aimAt.z}` : "";
  useEffect(() => {
    if (!aiming || !aimAt) return;
    const point = aimSpot(aimAt)?.point;
    if (!point) return;
    const n = ++aimSeq.current.sent;
    void askAim(aiming.skill.entity_id, aiming.skill.name, point, aimFrom?.to ?? null).then((shot) => {
      if (n <= aimSeq.current.shown) return; // 更新的回答已经显示了，或者已经不瞄了
      aimSeq.current.shown = n;
      setAimShot(shot);
    });
  }, [aimKey]); // eslint-disable-line react-hooks/exhaustive-deps
  const shotNow = aiming ? aimShot : null;
  const stopAiming = () => {
    planState.setAiming(null);
    setAimAt(null);
    setAimShot(null);
    aimSeq.current.shown = aimSeq.current.sent;
  };
  const onAim = (g: AimPoint | null, done: boolean) => {
    if (!g || !aiming) return stopAiming();
    if (!done) return setAimAt(g);
    const to = aimSpot(g);
    // 已知够不着（射程不够）：不加，接着瞄
    if (!to || (shotNow && "inRange" in shotNow && !shotNow.inRange)) return;
    const h = heightCode(g.z, null);
    const label = [t("kp.a_point"), g.z > 0.5 ? t(h.key, h.params) : ""].filter(Boolean).join(" · ");
    planState.setActor(aiming.skill.entity_id);
    planState.add({ actor: aiming.skill.entity_id, entry: aiming.skill.name, aim: { to, label, z: g.z }, companions: [], params: aiming.params });
    setChannel("kp");
    stopAiming();
  };
  // 计划里瞄好的范围：一直画着（虚线）；出手的地方或瞄的地方变了就重新问
  const areaKey = (p: Planned) => `${p.key}|${JSON.stringify(lastStop(planState.plan, p.actor, p.key)?.to ?? null)}|${JSON.stringify(p.aim?.to ?? null)}`;
  const [plannedAreas, setPlannedAreas] = useState<Record<string, [number, number, number][][]>>({});
  useEffect(() => {
    let alive = true;
    for (const p of planState.plan) {
      const key = areaKey(p);
      const point = p.aim?.to.point;
      if (!p.entry || !point || plannedAreas[key]) continue;
      void askAim(p.actor, p.entry, point, lastStop(planState.plan, p.actor, p.key)?.to ?? null).then((shot) => {
        if (alive && "rings" in shot) setPlannedAreas((x) => ({ ...x, [key]: shot.rings }));
      });
    }
    return () => {
      alive = false;
    };
  }, [planState.plan]); // eslint-disable-line react-hooks/exhaustive-deps
  const areas = useMemo<AreaView[]>(
    () => [
      ...planState.plan.flatMap((p) => (plannedAreas[areaKey(p)] ? [{ rings: plannedAreas[areaKey(p)]! }] : [])),
      ...(shotNow && "rings" in shotNow ? [{ rings: shotNow.rings, ghost: true }] : []),
    ],
    [planState.plan, plannedAreas, shotNow], // eslint-disable-line react-hooks/exhaustive-deps
  );
  // 范围会影响到的人：内容没变就是同一个数组（名牌不用重画）
  const hitKey = shotNow && "hits" in shotNow ? shotNow.hits.join("|") : "";
  const aimHits = useMemo(() => (hitKey ? hitKey.split("|") : []), [hitKey]);
  const doomKey = shotNow && "buildings" in shotNow ? shotNow.buildings.join("|") : "";
  const aimDoomed = useMemo(() => (doomKey ? doomKey.split("|") : []), [doomKey]);
  // 地图上显示哪些角色的哪种感知范围（操作面板上的开关）
  const [shown, setShown] = useState<Shown>({});
  const toggleSphere = (ref: string, ch: Channel) => setShown((x) => ({ ...x, [ref]: { ...x[ref], [ch]: !isShown(x, ref, ch) } }));
  // 点地图吸附到路：每个浏览器记住自己的选择（存不了就每次默认关）
  const [snap, setSnap] = useState(() => {
    try {
      return localStorage.getItem("sk.map.snap") === "1";
    } catch {
      return false;
    }
  });
  const toggleSnap = () =>
    setSnap((v) => {
      try {
        localStorage.setItem("sk.map.snap", v ? "0" : "1");
      } catch {
        // 存不了：这次照样切换
      }
      return !v;
    });
  // 气息不受墙挡：以角色为球心的圆罩；自己放的设置物（整栋楼的除外）也是以它为球心的球
  const spheres = useMemo<SphereView[]>(
    () =>
      (scene.data?.entities ?? []).flatMap((e) => [
        ...(e.pos && isShown(shown, e.ref, "presence") ? [{ lon: e.pos.lon, lat: e.pos.lat, z: e.pos.z, radius: e.presence_radius ?? 0, kind: "presence" as const }] : []),
        ...(isShown(shown, e.ref, "placements") ? ownSpheres(e.placements ?? []).map((x) => ({ ...x, kind: "placement" as const })) : []),
      ]),
    [scene.data, shown],
  );
  // 视觉要有视线：问服务器按楼和楼层算好的看得到的地面；角色挪了位置再问一次
  const [sightOf, setSightOf] = useState<Record<string, { key: string; area: SightArea }>>({});
  useEffect(() => {
    let alive = true;
    for (const e of scene.data?.entities ?? []) {
      if (!e.pos || !isShown(shown, e.ref, "sight") || !(e.sight_radius ?? 0)) continue;
      const key = `${e.pos.lon},${e.pos.lat},${e.pos.z},${e.inside ?? ""},${e.sight_radius},${scene.data?.map_changes.length ?? 0}`;
      if (sightOf[e.ref]?.key === key) continue;
      void call(api.GET("/api/viewshed", { params: { query: { ref: e.ref } } }))
        .then((r) => {
          if (alive) setSightOf((x) => ({ ...x, [e.ref]: { key, area: { slabs: r.slabs.map((s) => ({ base: s.base, top: s.top, polygons: s.polygons as [number, number][][][] })) } } }));
        })
        .catch(() => undefined); // 算不出来就不画
    }
    return () => {
      alive = false;
    };
  }, [scene.data, shown]); // eslint-disable-line react-hooks/exhaustive-deps
  const sightAreas = useMemo<SightArea[]>(() => (scene.data?.entities ?? []).filter((e) => isShown(shown, e.ref, "sight") && sightOf[e.ref]).map((e) => sightOf[e.ref]!.area), [scene.data, shown, sightOf]);
  const panelEntities = useMemo(
    () => (scene.data?.entities ?? []).map((e) => ({ ref: e.ref, name: e.name, sight: e.sight_radius ?? 0, presence: e.presence_radius ?? 0, placements: Math.max(0, ...ownSpheres(e.placements ?? []).map((x) => x.radius)) })),
    [scene.data],
  );
  const placeViews = useMemo<PlaceView[]>(() => (scene.data?.places ?? []).map((p) => ({ id: p.id, name: p.name, lon: p.pos.lon, lat: p.pos.lat, feature: p.feature, radius: p.radius })), [scene.data]);
  // 别人在哪一层、离地多高（站在楼外地面上的不写）：找过去用
  const whereOf = useCallback(
    (p: Schemas["PresenceOut"]): string | null => {
      const roof = p.inside && map.data ? roofAt(map.data.features, p.inside, p.pos.lon, p.pos.lat, map.data.origin) : null;
      const c = whereCode(p.pos.z, p.inside, roof);
      return c ? t(c.key, c.params) : null;
    },
    [map.data, t],
  );
  const markers = useMemo<MarkerView[]>(() => {
    const s = scene.data;
    if (!s) return [];
    const out = new Map<string, MarkerView>();
    // 自己的角色一人一个名牌（站在一起的往上错开）；收行动时能拖（坐在别人车上的、正在坠落的不能）
    for (const e of s.entities) {
      if (!e.pos) continue;
      const free = collecting && !e.riding && !e.falling;
      const z0 = lastStop(planState.plan, e.ref)?.z ?? e.pos.z;
      out.set(e.ref, { ref: e.ref, label: e.name, lon: e.pos.lon, lat: e.pos.lat, z: e.pos.z, own: true, drag: free ? { ceiling: e.fly_ceiling ?? 0, z0 } : undefined });
    }
    // 自己停着的车（只有自己看得见；有人在开的跟着驾驶者，不另画）
    for (const v of s.vehicles ?? []) if (!v.driver) out.set(`vehicle:${v.id}`, { ref: `vehicle:${v.id}`, label: v.label, lon: v.pos.lon, lat: v.pos.lat, z: v.pos.z, own: true, vehicle: true });
    for (const e of s.entities) {
      for (const p of e.presence) out.set(p.ref, { ref: p.ref, label: [p.label, whereOf(p)].filter(Boolean).join(" · "), lon: p.pos.lon, lat: p.pos.lat, z: p.pos.z, own: false, sensed: p.sensed, dead: p.dead });
      for (const x of e.placements ?? []) out.set(x.ref, { ref: x.ref, label: x.label || t("play.placement_unknown"), lon: x.pos.lon, lat: x.pos.lat, z: x.pos.z, own: x.mine });
    }
    return [...out.values()];
  }, [scene.data, t, whereOf, collecting, planState.plan]);

  if (status.error && !status.data) {
    return (
      <main className="sk-page">
        <p>{t("join.no_session")}</p>
        <p>
          <a className="sk-button sk-primary" href="/">
            {t("join.to_lobby")}
          </a>
        </p>
      </main>
    );
  }

  // 点人就是在行动里 @ 他；点地图上别的地方（建筑、地点、空地）先插图钉，看看是哪里、走过去要多久，再决定
  const onPick = (p: Pick) =>
    void err.run(async () => {
      if (p.kind === "entity") {
        setDraft(`${draft}@[${p.label}](${p.ref}) `);
        setChannel("kp");
        return;
      }
      if (p.kind === "place") {
        await openPlace({ kind: "place", id: p.id, name: "" });
        return;
      }
      const feature = p.kind === "feature" ? { id: p.id, name: p.name, kind: p.featureKind, height: p.height, top: p.top } : null;
      // 点到的地物是一个我知道名字的地点（例如教会所在的楼）：卡片上写这个名字
      // 一栋楼有几个名字时（例如“教会”和一片范围“教会中立区”）用不带范围的、最短的那个
      const named = feature
        ? (scene.data?.places ?? []).filter((x) => x.feature === feature.id).sort((a, b) => Number(Boolean(a.radius)) - Number(Boolean(b.radius)) || a.name.length - b.name.length)[0]
        : undefined;
      await openAt(p.lon, p.lat, feature, named?.name);
    });
  // 在一个位置插图钉、开卡片：是哪里、走过去要多久
  const openAt = async (lon: number, lat: number, feature: Picked["feature"], title?: string, z?: number, fly = false) => {
    const m = await call(api.GET("/api/map/project", { params: { query: { lon, lat } } }));
    const list = await call(api.GET("/api/travel", { params: { query: { lon, lat, roads: planState.roads } } }));
    setPicked({ lon, lat, x: m.x, y: m.y, feature, list, title, z });
    if (fly) setFocus({ lon, lat, key: Date.now() });
  };
  const featureInfo = (id: string): Picked["feature"] => {
    const f = map.data?.features.find((x) => x.properties.id === id);
    // 没有点到具体哪一块：楼顶是整栋最高的顶
    return f ? { id, name: f.properties.name, kind: f.properties.kind, height: f.properties.top ?? f.properties.height, top: f.properties.top ?? f.properties.height } : null;
  };
  // 消息里点了地名、地图上点了地名的小旗子：移过去，开卡片
  const openPlace = async (target: PlaceTarget) => {
    if (target.kind === "place") {
      const p = scene.data?.places?.find((x) => x.id === target.id);
      if (!p) return;
      await openAt(p.pos.lon, p.pos.lat, p.feature ? featureInfo(p.feature) : null, p.name, p.pos.z, true);
      return;
    }
    const f = map.data?.features.find((x) => x.properties.id === target.id);
    const c = f ? featureCenter(f.geometry) : null;
    if (!c) return;
    await openAt(c[0], c[1], featureInfo(target.id), target.name, undefined, true);
  };
  // 设为目的地：给选中的角色加一条移动（可以勾选和谁一起走）
  const spotOf = (p: Picked, z: number) => {
    const f = p.feature;
    // 楼（进楼、上楼顶）和地标（一个点）按地物去；路、公园、水面这种一长条、一大片的，去点的那一点
    // （按地物去的话会去它的“代表点”，例如路的一头，和点的地方差得很远）
    if (f && f.kind === "building") return { feature: f.id, z };
    if (f && f.kind === "landmark") return { feature: f.id, z: null };
    return { point: { x: Math.round(p.x * 10) / 10, y: Math.round(p.y * 10) / 10, z } };
  };
  // 设成选中角色计划里的下一个停靠点（从他上一个停靠点走或飞过去）
  const addStop = (actor: string, to: Spot, kind: "via" | "end") => {
    planState.setActor(actor);
    planState.add({ actor, to, stop: kind, companions: [], params: {} });
    setChannel("kp");
  };
  const useStop = (label: string, z: number, kind: "via" | "end") => {
    if (!picked || !planState.actor) return;
    addStop(planState.actor, { to: spotOf(picked, z), label, z }, kind);
    setPicked(null);
  };
  // 停靠点的叫法：附近的地名（楼顶的楼名、吸附到的路名）加高度
  const stopLabel = (g: GhostView) => {
    const h = heightCode(g.z, null);
    const height = g.roof ? t("map.height.roof") : g.z > 0.5 ? t(h.key, h.params) : "";
    return [g.place || t("kp.a_point"), height].filter(Boolean).join(" · ");
  };
  // 拖名牌放下的目标：设成这个角色的下一个停靠点
  const dropStop = (kind: "via" | "end") => {
    if (!dropped) return;
    const to = ghostSpot(dropped);
    if (!to) return;
    addStop(dropped.ref, { to, label: stopLabel(dropped), z: dropped.z }, kind);
    setDropped(null);
  };
  const leg0 = ghostRoute && ghostRoute.key === ghostKey ? ghostRoute.legs[0] : undefined;
  const ghostOk = leg0 !== undefined && "coords" in leg0;
  const ghostMenu = dropped ? (
    <div className="pl-ghost-menu">
      <span className="sk-hint">
        {leg0 === undefined ? t("common.loading") : "coords" in leg0 ? t(leg0.fly ? "play.travel_fly" : "play.travel_walk", { time: formatDuration(t, leg0.seconds) }) : describeError(lang, leg0.error)}
      </span>
      <button type="button" className="sk-primary" disabled={!ghostOk} title={t("plan.stop_via_hint")} onClick={() => dropStop("via")}>
        {t("plan.stop_via")}
      </button>
      <button type="button" disabled={!ghostOk} title={t("plan.stop_end_hint")} onClick={() => dropStop("end")}>
        {t("plan.stop_end")}
      </button>
      <button type="button" className="sk-link" aria-label={t("play.close")} onClick={() => setDropped(null)}>
        ✕
      </button>
    </div>
  ) : null;
  const mentionPicked = () => {
    if (!picked) return;
    const f = picked.feature;
    const label = picked.title || f?.name || f?.id || t("kp.a_point");
    const ref = f ? `feature:${f.id}` : `point:${Math.round(picked.x * 10) / 10},${Math.round(picked.y * 10) / 10},${picked.z ?? 0}`;
    setDraft(`${draft}@[${label}](${ref}) `);
    setPicked(null);
    setChannel("kp");
  };
  // 角色卡上点“使用”：在行动面板里选对象和参数（不用的直接加进行动列表）
  const pickSkill = (s: Skill) => {
    planState.setActor(s.entity_id);
    if (s.shape && s.params.length === 0) planState.setAiming({ skill: s, params: {} });
    else if (s.target === "single" || s.params.length > 0) planState.setConfiguring(s);
    else planState.add({ actor: s.entity_id, entry: s.name, companions: [], params: {} });
    setChannel("kp");
  };
  const startTalk = (from: string, to: string) =>
    void err.run(async () => {
      const talk = await call(api.POST("/api/talks", { body: { to, from } }));
      await talks.refresh();
      setChannel(`talk:${talk.id}`);
    });

  return (
    <ActionPlanProvider value={planState}>
    <div className="pl-shell">
      <TopBar status={status.data} onSheet={() => setSheetOpen(true)} />
      <ReactionPanel onDone={refresh} />
      <ErrorBox error={err.error} />
      <div className="pl-main">
        <section className="pl-left">
          <div className="pl-map">
            {map.data && scene.data ? (
              <MapView map={map.data} markers={markers} changes={scene.data.map_changes} onPick={onPick} height="100%" pin={picked ? { lon: picked.lon, lat: picked.lat } : null} places={placeViews} focus={focus} routes={routes} spheres={spheres} sightAreas={sightAreas} snap={snap} onGhost={onGhost} ghost={dropped} ghostMenu={ghostMenu} aim={aimMode} onAim={onAim} areas={areas} hits={aimHits} doomed={aimDoomed}>
                <MapPanel entities={panelEntities} shown={shown} onToggle={toggleSphere} snap={snap} onSnap={toggleSnap} roads={planState.roads} onRoads={() => planState.setRoads(!planState.roads)} />
                {aiming && (
                  <div className="pl-aim-bar" role="status" onClick={(e) => e.stopPropagation()}>
                    <div>{t("map.aim_bar", { skill: aiming.skill.name, m: String(Math.round(aimAt?.z ?? aimZ0)) })}</div>
                    {shotNow && "error" in shotNow ? (
                      <div className="sk-warn">{describeError(lang, shotNow.error)}</div>
                    ) : shotNow ? (
                      <>
                        {!shotNow.inRange && <div className="sk-warn">{t("map.aim_out_of_range")}</div>}
                        <div className="sk-hint">
                          {shotNow.hits.length
                            ? t("map.aim_hits", { who: markers.filter((mv) => aimHits.includes(mv.ref)).map((mv) => mv.label).join(t("intel.list_sep")) })
                            : t("map.aim_nobody")}
                        </div>
                        {shotNow.buildings.length > 0 && <div className="sk-warn">{t("map.aim_wrecks", { n: String(shotNow.buildings.length) })}</div>}
                      </>
                    ) : null}
                    <button type="button" className="sk-link" onClick={stopAiming}>
                      {t("common.cancel")}
                    </button>
                  </div>
                )}
              </MapView>
            ) : map.error || scene.error ? (
              <ErrorBox error={map.error ?? scene.error} />
            ) : (
              <p className="sk-hint">{t("common.loading")}</p>
            )}
            {picked && <PickCard key={`${picked.lon},${picked.lat}`} picked={picked} onStop={useStop} onMention={mentionPicked} onClose={() => setPicked(null)} />}
          </div>
          {scene.data && (
            <ScenePanel
              scene={scene.data}
              whereOf={whereOf}
              onPick={onPick}
              onRename={async (ref, label, note) => {
                await err.run(() => call(api.PATCH("/api/handles/{ref}", { params: { path: { ref } }, body: { label, note } })));
                void scene.refresh();
              }}
              canTalk={status.data?.me === "act" || status.data?.me === "change" || status.data?.me === "submitted"}
              onTalk={startTalk}
            />
          )}
        </section>
        <ChatPanel
          events={evs}
          status={status.data}
          talks={talks.data ?? []}
          channel={channel}
          setChannel={setChannel}
          draft={draft}
          setDraft={setDraft}
          quotes={quotes}
          setQuotes={setQuotes}
          mentionables={mentionables}
          onChanged={refresh}
          places={scene.data?.places ?? []}
          onPlace={(p) => void err.run(() => openPlace(p))}
          onPerson={(p) => onPick({ kind: "entity", ref: p.ref, label: p.name })}
        />
      </div>
      {sheetOpen && (
        <SheetDrawer
          onClose={() => setSheetOpen(false)}
          onUse={(s) => {
            pickSkill(s);
            setSheetOpen(false);
          }}
        />
      )}
    </div>
    </ActionPlanProvider>
  );
}
