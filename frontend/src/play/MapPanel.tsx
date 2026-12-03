import { useState } from "react";
import { useI18n } from "../i18n";

/** 面板上的一个自己的角色：此刻的视觉、气息感知半径（米，0 是没有这个通道），他放的设置物里最大的球形范围（米，没有是 0）。 */
export type PanelEntity = { ref: string; name: string; sight: number; presence: number; placements: number };
/** 各角色打开了哪些范围。设置物没设过算开着（放了结界就想看到它罩着哪里）。 */
export type Shown = Record<string, { sight?: boolean; presence?: boolean; placements?: boolean }>;
export type Channel = "sight" | "presence" | "placements";
const CHANNELS = ["sight", "presence", "placements"] as const;

/** 这个范围开着没有。 */
export function isShown(shown: Shown, ref: string, ch: Channel): boolean {
  const v = shown[ref]?.[ch];
  return ch === "placements" ? v !== false : Boolean(v);
}

const HELP = ["person", "drag", "pin", "snap", "roads", "landmark", "place", "route", "sight", "sphere", "placement"] as const;

/** 叠在地图左下角的操作面板：每个自己的角色三个开关（视觉、气息的感知范围，自己放的设置物的范围），“吸附到路”“沿路走”两个开关，一个“?”按钮看操作说明。 */
export function MapPanel({
  entities,
  shown,
  onToggle,
  snap,
  onSnap,
  roads,
  onRoads,
}: {
  entities: PanelEntity[];
  shown: Shown;
  onToggle: (ref: string, ch: Channel) => void;
  snap: boolean;
  onSnap: () => void;
  roads: boolean;
  onRoads: () => void;
}) {
  const { t } = useI18n();
  const [help, setHelp] = useState(false);
  const [open, setOpen] = useState(true);
  return (
    <div className="pl-map-panel" onClick={(e) => e.stopPropagation()}>
      <div className="pl-mp-head">
        <button type="button" className="sk-link pl-mp-title" onClick={() => setOpen(!open)} aria-expanded={open}>
          {open ? "▾" : "▸"} {t("map.panel.title")}
        </button>
        <button type="button" className={help ? "pl-mp-help active" : "pl-mp-help"} onClick={() => setHelp(!help)} title={t("map.panel.help")} aria-pressed={help}>
          ?
        </button>
      </div>
      {open && (
        <table className="pl-mp-table">
          <thead>
            <tr>
              <th />
              <th>{t("map.panel.sight")}</th>
              <th>{t("map.panel.presence")}</th>
              <th>{t("map.panel.placements")}</th>
            </tr>
          </thead>
          <tbody>
            {entities.map((e) => (
              <tr key={e.ref}>
                <td className="pl-mp-name" title={e.name}>
                  {e.name}
                </td>
                {CHANNELS.map((ch) => {
                  const r = e[ch];
                  const on = isShown(shown, e.ref, ch) && r > 0;
                  return (
                    <td key={ch}>
                      <label className={`sk-toggle sk-toggle-${ch}`} title={r > 0 ? t("map.panel.range", { m: String(Math.round(r)) }) : t(ch === "placements" ? "map.panel.no_placements" : "map.panel.none")}>
                        <input type="checkbox" role="switch" checked={on} disabled={r <= 0} onChange={() => onToggle(e.ref, ch)} />
                        <span className="sk-toggle-track" />
                      </label>
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {open && (
        <label className="pl-mp-snap" title={t("map.panel.snap_hint")}>
          <span>{t("map.panel.snap")}</span>
          <span className="sk-toggle sk-toggle-snap">
            <input type="checkbox" role="switch" checked={snap} onChange={onSnap} />
            <span className="sk-toggle-track" />
          </span>
        </label>
      )}
      {open && (
        <label className="pl-mp-roads" title={t("map.panel.roads_hint")}>
          <span>{t("map.panel.roads")}</span>
          <span className="sk-toggle sk-toggle-snap">
            <input type="checkbox" role="switch" checked={roads} onChange={onRoads} />
            <span className="sk-toggle-track" />
          </span>
        </label>
      )}
      {help && (
        <dl className="pl-mp-help-list">
          {HELP.map((k) => (
            <div key={k}>
              <dt>{t(`map.help.${k}`)}</dt>
              <dd>{t(`map.help.${k}_do`)}</dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  );
}
