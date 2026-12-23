import type { Anomaly } from "@/lib/data";
import { Pill, SOURCE_COLOURS, secs } from "./bits";

// everything that changed, in order, from when users noticed
export function Timeline({ anomalies, truth }: { anomalies: Anomaly[]; truth: string }) {
  return (
    <div className="panel divide-y divide-line/60 max-h-[520px] overflow-auto">
      {anomalies.map((a, i) => {
        const onTruth = a.component === truth || a.component.startsWith(`${truth}-`);
        return (
          <div key={i} className={`grid grid-cols-[56px_80px_170px_1fr] gap-3 px-4 py-2 text-sm ${a.user_facing ? "bg-rose-500/[0.04]" : ""}`}>
            <span className="font-mono text-dim">{secs(a.t)}</span>
            <span><Pill className={SOURCE_COLOURS[a.source] ?? ""}>{a.source}</Pill></span>
            <span className={`font-mono truncate ${onTruth ? "text-amber-200" : ""}`} title={a.component}>
              {a.component}{a.cloud !== "aws" && <span className="text-dim"> ({a.cloud})</span>}
            </span>
            <span className="truncate text-slate-300" title={a.detail}>
              <span className="text-dim">{a.signal}</span> {a.detail}
            </span>
          </div>
        );
      })}
    </div>
  );
}
