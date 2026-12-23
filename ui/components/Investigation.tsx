import type { Run } from "@/lib/data";
import { Pill, pretty } from "./bits";

export function Investigation({ inv }: { inv: NonNullable<Run["investigation"]> }) {
  const v = inv.verdict as Record<string, string & string[]>;
  return (
    <div className="panel p-5 space-y-4">
      <div className="flex items-center gap-3">
        <span className="font-mono text-white">{v.cause}</span>
        <Pill className="bg-white/5">{pretty(v.kind ?? "")}</Pill>
        <span className="text-xs text-dim">confidence {v.confidence} · {inv.model} · {inv.seconds}s · {inv.tool_calls.length} tool calls</span>
        {v.fallback && <Pill className="ml-auto bg-amber-500/15 text-amber-300">ranker fallback</Pill>}
      </div>
      <p className="text-slate-300">{v.summary}</p>
      {[["evidence", v.evidence], ["ruled out", v.ruled_out], ["next steps", v.next_steps]].map(([k, xs]) =>
        Array.isArray(xs) && xs.length > 0 && (
          <div key={k as string}><div className="label mb-1">{k as string}</div>
            <ul className="text-sm space-y-1">{(xs as string[]).map((x, i) => <li key={i}>· {x}</li>)}</ul></div>
        ))}
      <div className="label">steps</div>
      <div className="font-mono text-xs text-dim space-y-0.5">
        {inv.tool_calls.map((c, i) => <div key={i}>&gt; {c.tool}({Object.entries(c.args).map(([k, a]) => `${k}=${a}`).join(", ")})</div>)}
      </div>
    </div>
  );
}
