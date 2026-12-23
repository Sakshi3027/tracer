import Link from "next/link";
import { index, run as loadRun } from "@/lib/data";
import { UsersView } from "@/components/UsersView";
import { Timeline } from "@/components/Timeline";
import { ServiceMap } from "@/components/ServiceMap";
import { Suspects } from "@/components/Suspects";
import { Investigation } from "@/components/Investigation";
import { Pill, Verdict, pretty } from "@/components/bits";

export function generateStaticParams() {
  return index().map((r) => ({ id: r.id }));
}

export default async function RunPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const run = loadRun(id);
  const top = run.suspects[0];
  const topo = run.topology[run.cloud];
  return (
    <div className="space-y-10">
      <div className="space-y-3">
        <Link href="/" className="text-sm text-dim hover:text-slate-300">← all runs</Link>
        <div className="flex items-center gap-3">
          <h1 className="font-mono text-xl text-white">{run.id}</h1>
          <Pill className="bg-white/5">{run.fault}</Pill>
          {run.users_hurt ? <Pill className="bg-rose-500/15 text-rose-300">users hurt</Pill>
                          : <Pill className="bg-white/5 text-dim">users didn&apos;t notice</Pill>}
        </div>
        <div className="grid grid-cols-2 gap-4">
          <div className="panel p-4"><div className="label">what actually broke</div>
            <div className="mt-1 font-mono text-amber-200">{run.truth.component}: {pretty(run.truth.kind)}</div></div>
          <div className="panel p-4"><div className="label">tracer&apos;s answer</div>
            <div className="mt-1 flex items-center gap-3 font-mono text-white">
              {top ? `${top.name}: ${pretty(top.kind)}` : "-"} <Verdict right={!!top?.right} /></div></div>
        </div>
      </div>

      <section className="space-y-3">
        <h2 className="text-white">What users saw</h2>
        <p className="text-sm text-dim">Share of failed requests per thing users do. The red band is the fault{run.users_hurt ? "; time 0 is when users noticed" : ""}.</p>
        <UsersView run={run} />
      </section>

      {topo && (
        <section className="space-y-3">
          <h2 className="text-white">The service map ({run.cloud})</h2>
          <p className="text-sm text-dim">Red: tracer&apos;s top suspect, and connections the network blocks. Amber: what actually broke. Dots: anything with anomalies.</p>
          <div className="panel p-4"><ServiceMap before={topo.before} now={topo.now} suspect={top?.name}
                                                 truth={run.truth.component} anomalies={run.anomalies} /></div>
        </section>
      )}

      <section className="space-y-3">
        <h2 className="text-white">Suspects</h2>
        <Suspects suspects={run.suspects} />
      </section>

      {run.investigation && (
        <section className="space-y-3">
          <h2 className="text-white">The investigator</h2>
          <Investigation inv={run.investigation} />
        </section>
      )}

      <section className="space-y-3">
        <h2 className="text-white">Everything that changed</h2>
        <Timeline anomalies={run.anomalies} truth={run.truth.component} />
      </section>
    </div>
  );
}
