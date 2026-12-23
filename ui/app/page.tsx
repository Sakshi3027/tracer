import Link from "next/link";
import { evaluation, index } from "@/lib/data";
import { Pill, Verdict, pretty } from "@/components/bits";

export default function Home() {
  const ev = evaluation();
  const rows = index();
  const o = ev?.summary.overall;
  return (
    <div className="space-y-10">
      {ev && o && (
        <section className="space-y-4">
          <div className="flex items-end justify-between">
            <h1 className="text-xl text-white">Scoreboard</h1>
            <span className="text-sm text-dim">{o.runs} fresh runs, none used to build tracer</span>
          </div>
          <div className="grid grid-cols-4 gap-4">
            {[["right first", `${o.top1}/${o.runs}`], ["in the top 3", `${o.top3}/${o.runs}`],
              ["kind right too", `${o.kind}/${o.runs}`], ["to rank one incident", `${o.median_rank_ms?.toFixed(0)} ms`]]
              .map(([k, v]) => (
                <div key={k} className="panel p-4">
                  <div className="font-mono text-2xl text-white">{v}</div>
                  <div className="label mt-1">{k}</div>
                </div>
              ))}
          </div>
          <div className="panel overflow-hidden">
            <table className="w-full text-sm">
              <thead className="text-left label"><tr className="border-b border-line">
                <th className="px-4 py-2">fault</th><th>right first</th><th>top 3</th><th>kind</th>
                <th>cause seen vs users noticing</th></tr></thead>
              <tbody>
                {Object.entries(ev.summary.faults).map(([f, b]) => (
                  <tr key={f} className="border-b border-line/60 last:border-0">
                    <td className="px-4 py-2 font-mono">{f}</td>
                    <td>{b.top1}/{b.runs}</td><td>{b.top3}/{b.runs}</td><td>{b.kind}/{b.runs}</td>
                    <td className="font-mono text-dim">
                      {b.median_lead_s === null ? "users never felt it" : `${b.median_lead_s > 0 ? "+" : ""}${b.median_lead_s.toFixed(0)}s`}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
      <section className="space-y-4">
        <h2 className="text-xl text-white">Runs</h2>
        <div className="panel overflow-hidden">
          <table className="w-full text-sm">
            <thead className="text-left label"><tr className="border-b border-line">
              <th className="px-4 py-2">run</th><th>fault</th><th>what broke</th><th>tracer said</th><th></th><th>users</th></tr></thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.id} className="border-b border-line/60 last:border-0 hover:bg-white/[0.02]">
                  <td className="px-4 py-2 font-mono"><Link className="text-sky-300 hover:underline" href={`/runs/${r.id}`}>{r.id}</Link></td>
                  <td className="font-mono">{r.fault}</td>
                  <td>{r.truth.component}: {pretty(r.truth.kind)}</td>
                  <td>{pretty(r.answer)}</td>
                  <td><Verdict right={r.right} /></td>
                  <td>{r.users_hurt ? <Pill className="bg-rose-500/15 text-rose-300">hurt</Pill> : <span className="text-dim">fine</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
