import type { Suspect } from "@/lib/data";
import { Pill, pretty, secs } from "./bits";

export function Suspects({ suspects }: { suspects: Suspect[] }) {
  return (
    <div className="space-y-3">
      {suspects.map((s, i) => (
        <div key={i} className={`panel p-4 ${i === 0 ? "border-rose-500/40" : ""}`}>
          <div className="flex items-center gap-3">
            <span className="font-mono text-dim">{i + 1}</span>
            <span className="font-mono text-white">{s.name}</span>
            <Pill className="bg-white/5 text-slate-300">{pretty(s.kind)}</Pill>
            <span className="text-xs text-dim">{s.cloud} · first seen {secs(s.onset)}</span>
            {s.right && <Pill className="ml-auto bg-emerald-500/15 text-emerald-300">what broke</Pill>}
            <span className={`font-mono text-xs text-dim ${s.right ? "" : "ml-auto"}`}>score {s.score}</span>
          </div>
          <ul className="mt-2 space-y-1 text-sm text-slate-300">
            {s.evidence.map((e, j) => <li key={j} className="truncate" title={e}>· {e}</li>)}
          </ul>
        </div>
      ))}
    </div>
  );
}
