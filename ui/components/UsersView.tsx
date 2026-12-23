import type { Run } from "@/lib/data";

// one small chart per thing users do: how many of their requests failed,
// with the fault's window shaded. what tracer is trying to explain.
export function UsersView({ run }: { run: Run }) {
  const ops = Object.entries(run.users).filter(([, s]) => s.user_error_rate);
  const all = ops.flatMap(([, s]) => s.user_error_rate.map(([t]) => t));
  if (!all.length) return null;
  const [lo, hi] = [Math.min(...all), Math.max(...all)];
  const W = 260, H = 70, P = 4;
  const x = (t: number) => P + ((t - lo) / Math.max(hi - lo, 1)) * (W - 2 * P);
  const y = (v: number) => H - P - v * (H - 2 * P);
  return (
    <div className="grid grid-cols-3 gap-3">
      {ops.map(([name, s]) => {
        const pts = s.user_error_rate;
        const worst = Math.max(...pts.map(([, v]) => v));
        const broke = worst > 0.05;
        return (
          <div key={name} className="panel p-3">
            <div className="flex justify-between text-xs">
              <span className="font-mono">{name}</span>
              <span className={broke ? "text-rose-300" : "text-dim"}>
                {broke ? `${Math.round(worst * 100)}% failing` : "fine"}
              </span>
            </div>
            <svg viewBox={`0 0 ${W} ${H}`} className="mt-2 w-full">
              <rect x={x(run.injected)} y={0} width={Math.max(x(run.reverted) - x(run.injected), 1)}
                    height={H} fill="#f43f5e" opacity={0.07} />
              <line x1={x(run.injected)} x2={x(run.injected)} y1={0} y2={H} stroke="#f43f5e"
                    strokeDasharray="2 3" opacity={0.5} />
              <line x1={P} x2={W - P} y1={y(0)} y2={y(0)} stroke="#1f2633" />
              <polyline fill="none" stroke={broke ? "#fb7185" : "#64748b"} strokeWidth={1.6}
                        points={pts.map(([t, v]) => `${x(t)},${y(v)}`).join(" ")} />
            </svg>
          </div>
        );
      })}
    </div>
  );
}
