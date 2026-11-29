import { useState } from "react";
import { api, call, type Schemas } from "../api/client";
import { useI18n } from "../i18n";
import { ErrorBox } from "../ui/components";
import { useAction, usePoll } from "../ui/hooks";

type Save = Schemas["SaveInfo"];
type Link = { display_name: string; url: string };

/** 存档的显示名：自动存档写“加载「X」前自动存的”。 */
export function saveLabel(t: ReturnType<typeof useI18n>["t"], s: Save): string {
  return s.before_load !== null && s.before_load !== undefined && !s.name ? t("saves.auto", { name: s.before_load }) : s.name;
}

/** 这个存档能不能加载到这样一局：同一套规则书、同一个剧本（剧本名没记的不拦，由服务器再查一遍）。 */
export function fits(s: Save, rulepack: string, scenario: string | null | undefined): boolean {
  return s.rulepack_id === rulepack && (!s.scenario || !scenario || s.scenario === scenario);
}

/** 存档里还在用的玩家，按名字排。 */
function seatsOf(s: Save) {
  return (s.players ?? []).filter((p) => p.active).sort((a, b) => a.display_name.localeCompare(b.display_name));
}

export function useSaves() {
  return usePoll(() => call(api.GET("/api/admin/saves")), 60_000);
}

/** 新座位的加入链接：只显示这一次。 */
export function SeatLinks({ links }: { links: Link[] }) {
  const { t } = useI18n();
  if (!links.length) return null;
  return (
    <div className="sk-saves-links">
      <p>{t("saves.loaded")}</p>
      {[...links].sort((x, y) => x.display_name.localeCompare(y.display_name)).map((l) => (
        <div key={l.url} className="sk-invite">
          {l.display_name}: <code>{l.url}</code>
        </div>
      ))}
      <p className="sk-hint">{t("games.invite_once")}</p>
    </div>
  );
}

/** 一局的“存档”卡片：存下此刻；列出能加载到这一局的存档，加载（手动对应玩家）、删除。 */
export function SavesCard({ game, players, busy, onChanged }: { game: Schemas["Game"]; players: Schemas["PlayerRow"][]; busy: boolean; onChanged: () => void }) {
  const { t } = useI18n();
  const saves = useSaves();
  const [name, setName] = useState("");
  const [loading, setLoading] = useState<string | null>(null);
  const [seats, setSeats] = useState<Record<string, string>>({});
  const [deleting, setDeleting] = useState<string | null>(null);
  const [links, setLinks] = useState<Link[]>([]);
  const act = useAction();
  const mine = (saves.data ?? []).filter((s) => fits(s, game.rulepack_id, game.scenario));
  const here = players.filter((p) => p.active);
  // 打开对应表：默认同名的玩家接手，没有同名的新建座位（管理员再逐个改）
  const startLoad = (s: Save) => {
    setLoading(s.id);
    setLinks([]);
    setSeats(Object.fromEntries(seatsOf(s).map((p) => [p.id, here.find((q) => q.display_name === p.display_name)?.id ?? ""])));
  };
  const chosen = Object.values(seats).filter(Boolean);
  const twice = chosen.length !== new Set(chosen).size;
  return (
    <div className="sk-card">
      <h3>{t("saves.title")}</h3>
      <p className="sk-hint">{t("saves.hint")}</p>
      <div className="sk-row">
        <input value={name} onChange={(e) => setName(e.target.value)} placeholder={t("saves.name")} />
        <button
          className="sk-primary"
          disabled={!name.trim() || busy || act.busy}
          title={busy ? t("saves.busy") : undefined}
          onClick={() =>
            void act.run(async () => {
              await call(api.POST("/api/admin/games/{game_id}/saves", { params: { path: { game_id: game.id } }, body: { name } }));
              setName("");
              void saves.refresh();
            })
          }
        >
          {t("saves.save")}
        </button>
      </div>
      {busy && <p className="sk-hint">{t("saves.busy")}</p>}
      <ErrorBox error={act.error} />
      <SeatLinks links={links} />
      {mine.length === 0 && <p className="sk-hint">{t("saves.none")}</p>}
      <ul className="sk-saves">
        {mine.map((s) => (
          <li key={s.id}>
            <div className="sk-saves-head">
              <strong>{saveLabel(t, s)}</strong>
              <span className="sk-hint">
                {t("saves.from", { game: s.source_game_name })} · {s.current_round ? t("saves.progress", { status: t(`games.status.${s.status}`), round: String(s.current_round) }) : t(`games.status.${s.status}`)} · {new Date(s.created_at).toLocaleString()}
              </span>
              {seatsOf(s).length > 0 && <span className="sk-hint">{t("saves.players", { names: seatsOf(s).map((p) => p.display_name).join("、") })}</span>}
            </div>
            <div className="sk-row">
              <button disabled={busy} onClick={() => (loading === s.id ? setLoading(null) : startLoad(s))}>
                {t("saves.load_here")}
              </button>
              {deleting === s.id ? (
                <>
                  <span className="sk-hint">{t("saves.delete_confirm")}</span>
                  <button className="sk-danger" onClick={() => void act.run(async () => { await call(api.DELETE("/api/admin/saves/{save_id}", { params: { path: { save_id: s.id } } })); setDeleting(null); void saves.refresh(); })}>
                    {t("saves.delete_yes")}
                  </button>
                  <button className="sk-link" onClick={() => setDeleting(null)}>{t("games.cancel")}</button>
                </>
              ) : (
                <button className="sk-link" onClick={() => setDeleting(s.id)}>{t("saves.delete")}</button>
              )}
            </div>
            {loading === s.id && (
              <div className="sk-saves-seats">
                <p className="sk-hint">{t("saves.seat_hint")}</p>
                <table className="sk-table">
                  <tbody>
                    {seatsOf(s).map((p) => (
                      <tr key={p.id}>
                        <td>{p.display_name}</td>
                        <td>→</td>
                        <td>
                          <select value={seats[p.id] ?? ""} onChange={(e) => setSeats({ ...seats, [p.id]: e.target.value })}>
                            <option value="">{t("saves.seat_new")}</option>
                            {here.map((q) => (
                              <option key={q.id} value={q.id}>{q.display_name}</option>
                            ))}
                          </select>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                {twice && <p className="sk-error">{t("codes.save.seat_twice", { player: here.find((q) => chosen.filter((c) => c === q.id).length > 1)?.display_name ?? "" })}</p>}
                <div className="sk-row">
                  <button
                    className="sk-danger"
                    disabled={twice || busy || act.busy}
                    onClick={() =>
                      void act.run(async () => {
                        const out = await call(api.POST("/api/admin/games/{game_id}/load", { params: { path: { game_id: game.id } }, body: { save_id: s.id, seats: Object.fromEntries(Object.entries(seats).map(([k, v]) => [k, v || null])) } }));
                        setLinks(out.seats);
                        setLoading(null);
                        void saves.refresh();
                        onChanged();
                      })
                    }
                  >
                    {t("saves.load_yes")}
                  </button>
                  <button className="sk-link" onClick={() => setLoading(null)}>{t("games.cancel")}</button>
                </div>
              </div>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}
