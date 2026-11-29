import { useState } from "react";
import { useI18n } from "../i18n";

/** 面板上的一个自己的角色：此刻的视觉、气息感知半径（米，0 是没有这个通道）。 */
export type PanelEntity = { ref: string; name: string; sight: number; presence: number };
export type Shown = Record<string, { sight?: boolean; presence?: boolean }>;
type Channel = "sight" | "presence";

const HELP = ["person", "pin", "snap", "landmark", "place", "route", "sight", "sphere"] as const;

/** 叠在地图左下角的操作面板：每个自己的角色两个开关（视觉、气息的感知范围），一个“吸附到路”开关，一个“?”按钮看操作说明。 */
export function MapPanel({ entities, shown, onToggle, snap, onSnap }: { entities: PanelEntity[]; shown: Shown; onToggle: (ref: string, ch: Channel) => void; snap: boolean; onSnap: () => void }) {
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
            </tr>
          </thead>
          <tbody>
            {entities.map((e) => (
              <tr key={e.ref}>
                <td className="pl-mp-name" title={e.name}>
                  {e.name}
                </td>
                {(["sight", "presence"] as const).map((ch) => {
                  const r = e[ch];
                  const on = Boolean(shown[e.ref]?.[ch]) && r > 0;
                  return (
                    <td key={ch}>
                      <label className={`sk-toggle sk-toggle-${ch}`} title={r > 0 ? t("map.panel.range", { m: String(Math.round(r)) }) : t("map.panel.none")}>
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
