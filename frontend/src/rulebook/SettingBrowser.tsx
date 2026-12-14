import {
  forceCollide,
  forceLink,
  forceManyBody,
  forceSimulation,
  forceX,
  forceY,
  type Simulation,
  type SimulationLinkDatum,
  type SimulationNodeDatum,
} from "d3-force";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { Schemas } from "../api/client";
import { useI18n } from "../i18n";

type Graph = Schemas["SettingOut"];
type Node = Schemas["SettingNodeOut"];
type Dot = SimulationNodeDatum & { id: string; node: Node; degree: number };
type Edge = SimulationLinkDatum<Dot> & { label: string };
type View = { x: number; y: number; k: number };

const KINDS = ["concept", "rule", "ability", "precedent", "danger"];
const HIDDEN = ["precedent"]; // 一开始不画的种类：原作的交手先例很多，每条连着好几个节点，画出来是一团
const FOUND = 12; // 搜索结果最多列这么多
const MIN_K = 0.15;
const MAX_K = 4;

const radius = (d: Dot) => 5 + Math.min(10, Math.sqrt(d.degree) * 2.2);
const end = (e: Edge, which: "source" | "target"): Dot => e[which] as Dot;

/** 力导向布局：先在后台跑到大致稳定再画，拖动节点时接着跑。只画 hidden 以外的种类。 */
function layout(all: Graph, hidden: ReadonlySet<string>): { dots: Dot[]; edges: Edge[]; sim: Simulation<Dot, Edge> } {
  const nodes = all.nodes.filter((n) => !hidden.has(n.kind));
  const ids = new Set(nodes.map((n) => n.id));
  const g = { nodes, links: all.links.filter((l) => ids.has(l.source) && ids.has(l.target)) };
  const degree = new Map<string, number>();
  for (const l of g.links) {
    degree.set(l.source, (degree.get(l.source) ?? 0) + 1);
    degree.set(l.target, (degree.get(l.target) ?? 0) + 1);
  }
  const dots: Dot[] = g.nodes.map((n, i) => ({
    id: n.id,
    node: n,
    degree: degree.get(n.id) ?? 0,
    x: Math.cos(i * 2.4) * 12 * Math.sqrt(i + 1),
    y: Math.sin(i * 2.4) * 12 * Math.sqrt(i + 1),
  }));
  const edges: Edge[] = g.links.map((l) => ({ source: l.source, target: l.target, label: l.label ?? "" }));
  const sim = forceSimulation<Dot, Edge>(dots)
    .force(
      "link",
      forceLink<Dot, Edge>(edges)
        .id((d) => d.id)
        .distance(70)
        .strength(0.4),
    )
    .force("charge", forceManyBody<Dot>().strength(-220))
    .force("x", forceX<Dot>(0).strength(0.05))
    .force("y", forceY<Dot>(0).strength(0.05))
    .force(
      "collide",
      forceCollide<Dot>((d) => radius(d) + 12),
    )
    .stop();
  for (let i = 0; i < 400; i++) sim.tick();
  return { dots, edges, sim };
}

/** 搜索：名字和别名命中的排在正文命中的前面，名字正好是这个词的排最前。 */
export function search(nodes: Node[], q: string): Node[] {
  const named = (n: Node) => [n.name, ...(n.aliases ?? [])].map((s) => s.toLowerCase());
  const exact = nodes.filter((n) => named(n).some((s) => s === q));
  const head = nodes.filter((n) => !exact.includes(n) && named(n).some((s) => s.includes(q)));
  const body = nodes.filter(
    (n) => !exact.includes(n) && !head.includes(n) && [n.gist ?? "", n.text ?? "", n.premise ?? ""].some((s) => s.toLowerCase().includes(q)),
  );
  return [...exact, ...head, ...body];
}

/** 设定图谱：节点和连线画成可以拖、可以缩放的图，按名字、别名和正文搜，点一个节点在旁边看全文、前提和连着的节点。
 *  图上画哪些种类可以切换；旁边的条目、搜索和连着的节点不管画没画都能打开。 */
export function SettingBrowser({ graph }: { graph: Graph }) {
  const { t } = useI18n();
  const [hidden, setHidden] = useState<ReadonlySet<string>>(() => new Set(HIDDEN));
  const world = useMemo(() => layout(graph, hidden), [graph, hidden]);
  const byId = useMemo(() => new Map(world.dots.map((d) => [d.id, d])), [world]);
  const nodeById = useMemo(() => new Map(graph.nodes.map((n) => [n.id, n])), [graph]);
  const toggle = (k: string) =>
    setHidden((h) => {
      const next = new Set(h);
      if (next.has(k)) next.delete(k);
      else next.add(k);
      return next;
    });
  const svg = useRef<SVGSVGElement>(null);
  const [view, setView] = useState<View>({ x: 0, y: 0, k: 1 });
  const viewRef = useRef(view);
  viewRef.current = view;
  const [, redraw] = useState(0);
  const [open, setOpen] = useState<string | null>(null);
  const [q, setQ] = useState("");

  const size = () => {
    const r = svg.current?.getBoundingClientRect();
    return { w: r?.width ?? 800, h: r?.height ?? 600 };
  };
  const fit = useCallback(() => {
    const { w, h } = size();
    if (!world.dots.length) return;
    const xs = world.dots.map((d) => d.x ?? 0);
    const ys = world.dots.map((d) => d.y ?? 0);
    const [x0, x1, y0, y1] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
    const k = Math.max(MIN_K, Math.min(MAX_K, 0.9 * Math.min(w / (x1 - x0 + 80), h / (y1 - y0 + 80))));
    setView({ k, x: w / 2 - ((x0 + x1) / 2) * k, y: h / 2 - ((y0 + y1) / 2) * k });
  }, [world]);
  useEffect(fit, [fit]);
  useEffect(() => {
    return () => {
      world.sim.stop();
    };
  }, [world]);

  const focus = (id: string) => {
    setOpen(id);
    const d = byId.get(id);
    if (!d) return;
    const { w, h } = size();
    const k = Math.max(viewRef.current.k, 1);
    setView({ k, x: w / 2 - (d.x ?? 0) * k, y: h / 2 - (d.y ?? 0) * k });
  };

  // 滚轮缩放（以指针为中心）：要能阻止页面滚动，只能自己挂监听
  useEffect(() => {
    const el = svg.current;
    if (!el) return;
    const wheel = (ev: WheelEvent) => {
      ev.preventDefault();
      const r = el.getBoundingClientRect();
      const cx = ev.clientX - r.left;
      const cy = ev.clientY - r.top;
      const v = viewRef.current;
      const k = Math.max(MIN_K, Math.min(MAX_K, v.k * Math.exp(-ev.deltaY * 0.0015)));
      setView({ k, x: cx - ((cx - v.x) * k) / v.k, y: cy - ((cy - v.y) * k) / v.k });
    };
    el.addEventListener("wheel", wheel, { passive: false });
    return () => el.removeEventListener("wheel", wheel);
  }, []);

  // 拖背景平移，两指缩放，拖节点移动节点（布局接着跑）；没怎么动就算点了一下
  const pointers = useRef(new Map<number, { x: number; y: number }>());
  const gesture = useRef<{ dot: Dot | null; moved: number; pinch: number }>({ dot: null, moved: 0, pinch: 0 });
  const local = (ev: React.PointerEvent) => {
    const r = svg.current!.getBoundingClientRect();
    return { x: ev.clientX - r.left, y: ev.clientY - r.top };
  };
  const down = (ev: React.PointerEvent, dot: Dot | null) => {
    ev.stopPropagation();
    svg.current?.setPointerCapture(ev.pointerId);
    pointers.current.set(ev.pointerId, local(ev));
    if (pointers.current.size === 2) {
      const [a, b] = [...pointers.current.values()] as [{ x: number; y: number }, { x: number; y: number }];
      gesture.current = { dot: null, moved: 99, pinch: Math.hypot(a.x - b.x, a.y - b.y) };
      return;
    }
    gesture.current = { dot, moved: 0, pinch: 0 };
    if (dot) {
      dot.fx = dot.x;
      dot.fy = dot.y;
      world.sim.on("tick", () => redraw((n) => n + 1));
      world.sim.alphaTarget(0.2).restart();
    }
  };
  const move = (ev: React.PointerEvent) => {
    const prev = pointers.current.get(ev.pointerId);
    if (!prev) return;
    const p = local(ev);
    pointers.current.set(ev.pointerId, p);
    const v = viewRef.current;
    const gst = gesture.current;
    if (pointers.current.size === 2 && gst.pinch) {
      const [a, b] = [...pointers.current.values()] as [{ x: number; y: number }, { x: number; y: number }];
      const dist = Math.hypot(a.x - b.x, a.y - b.y);
      const cx = (a.x + b.x) / 2;
      const cy = (a.y + b.y) / 2;
      const k = Math.max(MIN_K, Math.min(MAX_K, (v.k * dist) / gst.pinch));
      gst.pinch = dist;
      setView({ k, x: cx - ((cx - v.x) * k) / v.k, y: cy - ((cy - v.y) * k) / v.k });
      return;
    }
    gst.moved += Math.abs(p.x - prev.x) + Math.abs(p.y - prev.y);
    if (gst.dot) {
      gst.dot.fx = (p.x - v.x) / v.k;
      gst.dot.fy = (p.y - v.y) / v.k;
    } else {
      setView({ ...v, x: v.x + p.x - prev.x, y: v.y + p.y - prev.y });
    }
  };
  const up = (ev: React.PointerEvent) => {
    pointers.current.delete(ev.pointerId);
    const gst = gesture.current;
    if (gst.dot) {
      gst.dot.fx = null;
      gst.dot.fy = null;
      world.sim.alphaTarget(0);
      if (gst.moved < 5) setOpen(gst.dot.id);
    } else if (gst.moved < 5 && pointers.current.size === 0 && !gst.pinch) {
      setOpen(null);
    }
    gesture.current = { dot: null, moved: 0, pinch: 0 };
  };

  const query = q.trim().toLowerCase();
  const found = useMemo(() => (query ? search(graph.nodes, query) : []), [graph, query]);
  const hit = new Set(found.map((n) => n.id));
  const near = new Set<string>();
  if (open) {
    near.add(open);
    for (const e of world.edges) {
      if (end(e, "source").id === open) near.add(end(e, "target").id);
      if (end(e, "target").id === open) near.add(end(e, "source").id);
    }
  }
  const lit = (id: string) => (open ? near.has(id) : query ? hit.has(id) : true);
  const counts = KINDS.map((k) => [k, graph.nodes.filter((n) => n.kind === k).length] as const).filter(([, n]) => n > 0);
  const current = open ? nodeById.get(open) : undefined;
  const named = (id: string) => nodeById.get(id)?.name ?? id;
  const out = open ? graph.links.filter((l) => l.source === open) : [];
  // 连向它的先例另列（一个概念可能是几百场交手的一例），折起来
  const isCase = (l: Graph["links"][number]) => nodeById.get(l.source)?.kind === "precedent";
  const into = open ? graph.links.filter((l) => l.target === open && !isCase(l)) : [];
  const cases = open ? graph.links.filter((l) => l.target === open && isCase(l)) : [];
  const kindName = (k: string) => (KINDS.includes(k) ? t(`setting.kind.${k}`) : k);

  return (
    <section className="sk-setting">
      <p className="sk-hint">{t("setting.hint", { n: String(graph.nodes.length), links: String(graph.links.length) })}</p>
      <div className="sk-row sk-setting-tools">
        <input
          className="sk-setting-search"
          value={q}
          placeholder={t("setting.search")}
          onChange={(e) => setQ(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && found[0] && focus(found[0].id)}
        />
        <button type="button" onClick={fit}>
          {t("setting.fit")}
        </button>
        <span className="sk-setting-legend">
          {counts.map(([k, n]) => (
            <button
              key={k}
              type="button"
              className={hidden.has(k) ? "sk-setting-kind off" : "sk-setting-kind"}
              title={t("setting.toggle")}
              aria-pressed={!hidden.has(k)}
              onClick={() => toggle(k)}
            >
              <i className={`sk-dot k-${k}`} /> {kindName(k)} {n}
            </button>
          ))}
          {graph.nodes.some((n) => n.premise) && (
            <span>
              <i className="sk-dot premise" /> {t("setting.premise_legend")}
            </span>
          )}
        </span>
      </div>
      {query && (
        <div className="sk-setting-found">
          {found.slice(0, FOUND).map((n) => (
            <button key={n.id} type="button" className="sk-link" onClick={() => focus(n.id)}>
              {n.name}
            </button>
          ))}
          {found.length > FOUND && <span className="sk-hint">{t("setting.more", { n: String(found.length - FOUND) })}</span>}
          {found.length === 0 && <span className="sk-hint">{t("setting.none")}</span>}
        </div>
      )}
      <div className="sk-setting-body">
        <svg
          ref={svg}
          className="sk-graph"
          onPointerDown={(e) => down(e, null)}
          onPointerMove={move}
          onPointerUp={up}
          onPointerCancel={up}
        >
          <defs>
            <marker id="sk-arrow" viewBox="0 0 10 10" refX="10" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
              <path d="M 0 0 L 10 5 L 0 10 z" />
            </marker>
          </defs>
          <g transform={`translate(${view.x},${view.y}) scale(${view.k})`}>
            {world.edges.map((e, i) => {
              const a = end(e, "source");
              const b = end(e, "target");
              const dx = (b.x ?? 0) - (a.x ?? 0);
              const dy = (b.y ?? 0) - (a.y ?? 0);
              const len = Math.hypot(dx, dy) || 1;
              const tx = (b.x ?? 0) - (dx / len) * (radius(b) + 2);
              const ty = (b.y ?? 0) - (dy / len) * (radius(b) + 2);
              const on = open !== null && (a.id === open || b.id === open);
              const dim = (open !== null && !on) || (!open && query !== "" && !(hit.has(a.id) && hit.has(b.id)));
              return (
                <g key={i} className={on ? "sk-edge on" : dim ? "sk-edge dim" : "sk-edge"}>
                  <line x1={a.x} y1={a.y} x2={tx} y2={ty} markerEnd="url(#sk-arrow)" />
                  {on && e.label && (
                    <text
                      x={((a.x ?? 0) + (b.x ?? 0)) / 2}
                      y={((a.y ?? 0) + (b.y ?? 0)) / 2 - 3}
                      textAnchor="middle"
                      fontSize={10 / Math.min(1, view.k)}
                      strokeWidth={3 / Math.min(1, view.k)}
                    >
                      {e.label}
                    </text>
                  )}
                </g>
              );
            })}
            {world.dots.map((d) => {
              const on = lit(d.id);
              const label = on && (view.k >= 0.8 || d.degree >= 4 || open !== null || query !== "");
              return (
                <g
                  key={d.id}
                  className={`sk-node k-${d.node.kind}${d.id === open ? " open" : ""}${on ? "" : " dim"}${d.node.premise ? " premise" : ""}`}
                  transform={`translate(${d.x},${d.y})`}
                  onPointerDown={(e) => down(e, d)}
                >
                  <circle r={radius(d)} />
                  {label && (
                    <text y={radius(d) + 12 / Math.min(1, view.k)} textAnchor="middle" fontSize={11 / Math.min(1, view.k)} strokeWidth={3 / Math.min(1, view.k)}>
                      {d.node.name}
                    </text>
                  )}
                </g>
              );
            })}
          </g>
        </svg>
        <article className="sk-setting-entry">
          {current ? (
            <>
              <h2>{current.name}</h2>
              <p className="sk-hint">
                <i className={`sk-dot k-${current.kind}`} /> {kindName(current.kind)}
                {current.aliases?.length ? ` · ${t("setting.aliases")}：${current.aliases.join("、")}` : ""}
              </p>
              {current.premise && (
                <p className="sk-setting-premise">
                  <strong>{t("setting.premise")}</strong>
                  {current.premise}
                </p>
              )}
              {(current.text || current.gist || "").split("\n").map((line, i) => (line.trim() ? <p key={i}>{line}</p> : null))}
              {(current.parts ?? []).length > 0 && (
                <ul>
                  {(current.parts ?? []).map((p) => (
                    <li key={p.part}>
                      <strong>{p.part}</strong>：{p.text}
                    </li>
                  ))}
                </ul>
              )}
              {out.length + into.length + cases.length > 0 && (
                <>
                  <h3>{t("setting.links")}</h3>
                  <ul className="sk-setting-links">
                    {out.map((e, i) => (
                      <li key={`o${i}`}>
                        {current.name} —{e.label || "·"}→{" "}
                        <button type="button" className="sk-link" onClick={() => focus(e.target)}>
                          {named(e.target)}
                        </button>
                      </li>
                    ))}
                    {into.map((e, i) => (
                      <li key={`i${i}`}>
                        <button type="button" className="sk-link" onClick={() => focus(e.source)}>
                          {named(e.source)}
                        </button>{" "}
                        —{e.label || "·"}→ {current.name}
                      </li>
                    ))}
                  </ul>
                  {cases.length > 0 && (
                    <details className="sk-setting-cases">
                      <summary>{t("setting.cases", { n: String(cases.length) })}</summary>
                      <ul className="sk-setting-links">
                        {cases.map((e, i) => (
                          <li key={`c${i}`}>
                            <button type="button" className="sk-link" onClick={() => focus(e.source)}>
                              {named(e.source)}
                            </button>
                          </li>
                        ))}
                      </ul>
                    </details>
                  )}
                </>
              )}
            </>
          ) : (
            <>
              {graph.basis && (
                <>
                  <h2>{t("setting.basis")}</h2>
                  <p>{graph.basis}</p>
                </>
              )}
              <p className="sk-hint">{t("setting.pick")}</p>
            </>
          )}
        </article>
      </div>
    </section>
  );
}
