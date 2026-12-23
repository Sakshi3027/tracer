export const SOURCE_COLOURS: Record<string, string> = {
  user: "bg-rose-500/15 text-rose-300", metric: "bg-sky-500/15 text-sky-300",
  k8s: "bg-amber-500/15 text-amber-300", log: "bg-slate-500/20 text-slate-300",
  change: "bg-violet-500/15 text-violet-300", network: "bg-red-500/20 text-red-300",
  router: "bg-teal-500/15 text-teal-300",
};

export function Pill({ children, className = "" }: { children: React.ReactNode; className?: string }) {
  return <span className={`inline-block rounded px-1.5 py-0.5 font-mono text-[11px] ${className}`}>{children}</span>;
}

export function Verdict({ right }: { right: boolean }) {
  return right
    ? <Pill className="bg-emerald-500/15 text-emerald-300">right</Pill>
    : <Pill className="bg-rose-500/15 text-rose-300">wrong</Pill>;
}

export const secs = (t: number) => `${t >= 0 ? "+" : ""}${t}s`;
export const pretty = (s: string) => s.replace(/_/g, " ");
