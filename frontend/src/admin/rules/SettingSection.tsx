import { useState } from "react";
import type { Schemas } from "../../api/client";
import { useI18n } from "../../i18n";
import type { Pack } from "./model";
import { SectionHead } from "./sections";

type Graph = Schemas["SettingGraph"];
type Node = Graph["nodes"][number];

/** CanonEngine 资料包（.canon.json）里的设定图谱：只取 setting 一节（旧格式叫 combat）。 */
function graphOf(text: string): Graph | null {
  const raw: unknown = JSON.parse(text);
  if (!raw || typeof raw !== "object") return null;
  const obj = raw as Record<string, unknown>;
  const g = (obj.setting ?? obj.combat ?? (Array.isArray(obj.nodes) ? obj : null)) as Record<string, unknown> | null;
  if (!g || !Array.isArray(g.nodes)) return null;
  return {
    basis: typeof g.basis === "string" ? g.basis : "",
    nodes: g.nodes as Node[],
    links: Array.isArray(g.links) ? (g.links as Graph["links"]) : [],
  };
}

/** 设定图谱：这个世界的设定本身（概念、规律、能力、先例和连线）。KP 按回合里的文字提到了什么取一段，
 * 判断规则书代码不管的事。从 CanonEngine 的资料包导入；总说明可以改成这个规则包自己的。 */
export function SettingSection({ pack, onChange }: { pack: Pack; onChange: (p: Pack) => void }) {
  const { t } = useI18n();
  const [bad, setBad] = useState(false);
  const g = pack.setting ?? null;
  const kinds = new Map<string, number>();
  for (const n of g?.nodes ?? []) {
    const k = String(n.kind ?? "");
    kinds.set(k, (kinds.get(k) ?? 0) + 1);
  }
  const importFile = async (file: File) => {
    try {
      const got = graphOf(await file.text());
      setBad(!got);
      if (got) onChange({ ...pack, setting: { ...got, basis: g?.basis || got.basis } });
    } catch {
      setBad(true);
    }
  };
  return (
    <>
      <SectionHead title={t("rules.setting_title")} hint={t("rules.setting_hint")} />
      <div className="sk-row">
        <label className="sk-inline">
          {t("rules.setting.import")}
          <input type="file" accept=".json" onChange={(e) => e.target.files?.[0] && void importFile(e.target.files[0])} />
        </label>
        {g && <button onClick={() => onChange({ ...pack, setting: null })}>{t("rules.setting.remove")}</button>}
      </div>
      {bad && <p className="sk-error">{t("rules.setting.bad_file")}</p>}
      {g ? (
        <>
          <p className="sk-hint">
            {t("rules.setting.count", { n: String(g.nodes.length), links: String(g.links.length) })}{" "}
            {[...kinds.entries()].map(([k, n]) => `${k} ${n}`).join("、")}
          </p>
          <label>
            {t("rules.setting.basis")}
            <textarea rows={6} value={g.basis ?? ""} onChange={(e) => onChange({ ...pack, setting: { ...g, basis: e.target.value } })} />
          </label>
        </>
      ) : (
        <p className="sk-hint">{t("rules.setting.empty")}</p>
      )}
    </>
  );
}
