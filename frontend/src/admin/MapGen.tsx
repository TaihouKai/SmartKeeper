import { useEffect, useState } from "react";
import { api, call, type Schemas } from "../api/client";
import { useI18n } from "../i18n";
import { ErrorBox } from "../ui/components";
import { translateCode } from "../ui/errors";
import { useAction } from "../ui/hooks";

type Candidate = Schemas["PlaceCandidate"];
type Job = Schemas["MapJob"];
/** 范围的一块：地点、按边界还是取周围一圈（radius 米）。 */
type Piece = { place: Candidate; radius: number | null };

const DEFAULT_RADIUS = 500;
const MIN_BOUNDARY_KM2 = 0.25;

/** 输入地名生成地图：查地名 → 加进范围（可以好几块）→ 看估算 → 生成，轮询进度。 */
export function MapGen({ onDone }: { onDone: (mapId: string) => void }) {
  const { t, lang } = useI18n();
  const [query, setQuery] = useState("");
  const [found, setFound] = useState<Candidate[] | null>(null);
  const [pieces, setPieces] = useState<Piece[]>([]);
  const [plan, setPlan] = useState<Schemas["MapPlan"] | null>(null);
  const [planError, setPlanError] = useState<unknown>(null);
  const [mapId, setMapId] = useState("");
  const [name, setName] = useState("");
  const [refresh, setRefresh] = useState(false);
  const [job, setJob] = useState<Job | null>(null);
  const act = useAction();
  const body = pieces.map((p) => ({ place: p.place.id, radius_m: p.radius }));
  const key = JSON.stringify(body);

  // 范围一变就重新估算
  useEffect(() => {
    setPlan(null);
    setPlanError(null);
    if (!pieces.length) return;
    let live = true;
    call(api.POST("/api/admin/mapgen/plan", { body: { pieces: body } }))
      .then((p) => live && setPlan(p))
      .catch((e: unknown) => live && setPlanError(e));
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);

  // 打开时看看有没有进行中的任务；进行中每两秒问一次
  useEffect(() => {
    void call(api.GET("/api/admin/mapgen/job")).then((j) => setJob(j ?? null)).catch(() => undefined);
  }, []);
  const running = job?.state === "running";
  useEffect(() => {
    if (!running) return;
    const id = window.setInterval(() => {
      void call(api.GET("/api/admin/mapgen/job"))
        .then((j) => {
          setJob(j ?? null);
          if (j?.state === "done") onDone(j.map_id);
        })
        .catch(() => undefined);
    }, 2000);
    return () => window.clearInterval(id);
  }, [running, onDone]);

  const search = () => void act.run(async () => setFound(await call(api.GET("/api/admin/mapgen/places", { params: { query: { q: query, lang } } }))));
  const add = (c: Candidate) => {
    if (pieces.some((p) => p.place.id === c.id)) return;
    // 边界小的（一栋楼、一个广场）默认取周围一圈，大的（区、公园）按边界
    setPieces([...pieces, { place: c, radius: c.area_km2 >= MIN_BOUNDARY_KM2 ? null : DEFAULT_RADIUS }]);
    if (!name) setName(c.name.split(",")[0] ?? "");
  };
  const update = (i: number, radius: number | null) => setPieces(pieces.map((p, k) => (k === i ? { ...p, radius } : p)));
  const start = () =>
    void act.run(async () => {
      setJob(await call(api.POST("/api/admin/mapgen/jobs", { body: { map_id: mapId, name: name || mapId, pieces: body, refresh } })));
    });
  const tooBig = plan ? plan.area_km2 > plan.max_km2 : false;

  return (
    <div className="sk-card">
      <h4>{t("mapgen.title")}</h4>
      <p className="sk-hint">{t("mapgen.hint")}</p>
      <ErrorBox error={act.error} />
      <div className="sk-row">
        <input value={query} onChange={(e) => setQuery(e.target.value)} onKeyDown={(e) => e.key === "Enter" && query.trim() && search()} placeholder={t("mapgen.query")} />
        <button disabled={!query.trim() || act.busy} onClick={search}>{t("mapgen.search")}</button>
      </div>
      {found && !found.length && <p className="sk-hint">{t("mapgen.nothing")}</p>}
      {found && found.length > 0 && (
        <ul className="sk-list">
          {found.map((c) => (
            <li key={c.id}>
              {/* 整行点一下就加进范围 */}
              <button className="sk-link" title={t("mapgen.add")} disabled={pieces.some((p) => p.place.id === c.id)} onClick={() => add(c)}>
                ＋ {c.name}
                <span className="sk-hint"> · {c.type || "-"} · {c.area_km2 > 0 ? t("mapgen.area", { km2: fmt(c.area_km2) }) : t("mapgen.point")}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
      {pieces.length > 0 && (
        <>
          <h5>{t("mapgen.pieces")}</h5>
          <div>
            {pieces.map((p, i) => (
              <div key={p.place.id} className="sk-row">
                <span className="sk-grow">{p.place.name}</span>
                <select style={{ flex: "0 1 auto" }} value={p.radius === null ? "boundary" : "radius"} onChange={(e) => update(i, e.target.value === "boundary" ? null : DEFAULT_RADIUS)}>
                  {p.place.area_km2 > 0 && <option value="boundary">{t("mapgen.by_boundary", { km2: fmt(p.place.area_km2) })}</option>}
                  <option value="radius">{t("mapgen.by_radius")}</option>
                </select>
                {p.radius !== null && (
                  <label>
                    {t("mapgen.radius")}
                    <input style={{ width: "7em" }} type="number" min={50} max={10000} step={50} value={p.radius} onChange={(e) => update(i, Number(e.target.value) || DEFAULT_RADIUS)} />
                  </label>
                )}
                <button className="sk-link" onClick={() => setPieces(pieces.filter((_, k) => k !== i))}>{t("mapgen.remove")}</button>
              </div>
            ))}
          </div>
          {plan && (
            <p className={tooBig ? "sk-error" : "sk-hint"}>
              {t("mapgen.plan", { km2: fmt(plan.area_km2), max: fmt(plan.max_km2), tiles: plan.tiles, cached: plan.cached })}
              {plan.oldest ? ` ${t("mapgen.oldest", { date: plan.oldest })}` : ""}
            </p>
          )}
          <ErrorBox error={planError} />
          <div className="sk-row">
            <input value={mapId} onChange={(e) => setMapId(e.target.value)} placeholder={t("materials.map_id")} />
            <input value={name} onChange={(e) => setName(e.target.value)} placeholder={t("mapgen.name")} />
            <label>
              <input type="checkbox" checked={refresh} onChange={(e) => setRefresh(e.target.checked)} />
              {t("mapgen.refresh")}
            </label>
            <button className="sk-primary" disabled={!mapId || !plan || tooBig || running || act.busy} onClick={start}>
              {t("mapgen.start")}
            </button>
          </div>
        </>
      )}
      {job && <JobLine job={job} />}
    </div>
  );
}

function JobLine({ job }: { job: Job }) {
  const { t, lang } = useI18n();
  if (job.state === "failed") {
    return <p className="sk-error">{t("mapgen.failed", { id: job.map_id })} {job.error ? translateCode(lang, job.error.code, job.error.params) : ""}</p>;
  }
  if (job.state === "done") {
    const c = job.counts ?? {};
    return (
      <p className="sk-hint">
        {t("mapgen.done", { id: job.map_id, buildings: c.building ?? 0, roads: c.road ?? 0, landmarks: c.landmark ?? 0, cached: job.cached ?? 0, tiles: job.tiles ?? 0 })}
      </p>
    );
  }
  const stage = job.stage ?? "download";
  return <p className="sk-hint">{stage === "download" ? t("mapgen.downloading", { done: job.done ?? 0, tiles: job.tiles ?? 0, cached: job.cached ?? 0 }) : t(`mapgen.stage.${stage}`)}</p>;
}

function fmt(km2: number): string {
  return km2 >= 10 ? km2.toFixed(0) : km2 >= 1 ? km2.toFixed(1) : km2.toFixed(2);
}
