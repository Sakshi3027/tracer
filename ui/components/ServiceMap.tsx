import type { Anomaly, Topo } from "@/lib/data";

type Props = { before: Topo; now: Topo | null; suspect?: string; truth: string; anomalies: Anomaly[] };

// entry points on the left, apps in the middle, shared data on the right
function column(n: { name: string; namespace: string; kind: string }) {
  if (n.kind === "Ingress") return 0;
  if (n.namespace === "data") return 2;
  return 1;
}

export function ServiceMap({ before, now, suspect, truth, anomalies }: Props) {
  const nodes = Object.values(before.nodes);
  const cols: string[][] = [[], [], []];
  for (const n of nodes.sort((a, b) => a.name.localeCompare(b.name))) cols[column(n)].push(n.name);
  const W = 900, rowH = 46, colX = [20, 340, 660], boxW = 220, boxH = 30;
  const H = Math.max(...cols.map((c) => c.length)) * rowH + 20;
  const pos: Record<string, { x: number; y: number }> = {};
  cols.forEach((c, ci) => {
    const offset = (H - c.length * rowH) / 2;
    c.forEach((name, ri) => (pos[name] = { x: colX[ci], y: offset + ri * rowH }));
  });
  const blocked = new Set((now?.edges ?? []).filter((e) => !e.allowed).map((e) => `${e.src}>${e.dst}`));
  const noisy = new Set(anomalies.filter((a) => a.cloud === before.cloud && !a.user_facing)
    .map((a) => a.component.replace(/-\d+$/, "")));
  const hit = (name: string, target?: string) => {
    if (!target) return false;
    if (target === "cloud") return true;
    if (target.startsWith("netpol/")) return before.nodes[name]?.namespace === target.slice(7) && before.nodes[name]?.kind !== "Ingress";
    return name === target || name === target.replace(/-\d+$/, "");
  };
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="w-full">
      <defs>
        <marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto">
          <path d="M0,0 L10,5 L0,10 z" fill="#475569" />
        </marker>
        <marker id="arrow-red" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto">
          <path d="M0,0 L10,5 L0,10 z" fill="#f43f5e" />
        </marker>
      </defs>
      {before.edges.filter((e) => e.src !== e.dst && pos[e.src] && pos[e.dst]).map((e, i) => {
        const a = pos[e.src], b = pos[e.dst];
        const cut = blocked.has(`${e.src}>${e.dst}`);
        const [x1, y1, x2, y2] = [a.x + boxW, a.y + boxH / 2, b.x, b.y + boxH / 2];
        const mx = (x1 + x2) / 2;
        return (
          <path key={i} d={`M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2 - 2},${y2}`} fill="none"
                stroke={cut ? "#f43f5e" : "#334155"} strokeWidth={cut ? 2 : 1.3}
                strokeDasharray={cut ? "6 4" : undefined} markerEnd={`url(#${cut ? "arrow-red" : "arrow"})`} />
        );
      })}
      {nodes.map((n) => {
        const p = pos[n.name];
        const isSuspect = hit(n.name, suspect);
        const isTruth = hit(n.name, truth);
        const stroke = isSuspect ? "#f43f5e" : isTruth ? "#fbbf24" : "#1f2633";
        return (
          <g key={n.name}>
            <rect x={p.x} y={p.y} width={boxW} height={boxH} rx={7} fill="#121722" stroke={stroke}
                  strokeWidth={isSuspect || isTruth ? 2 : 1} />
            <text x={p.x + 12} y={p.y + 19} fill="#e2e8f0" fontSize={12} fontFamily="ui-monospace, monospace">
              {n.name.replace("ingress/", "")}
            </text>
            {noisy.has(n.name) && <circle cx={p.x + boxW - 12} cy={p.y + boxH / 2} r={4} fill="#fbbf24" opacity={0.8} />}
          </g>
        );
      })}
    </svg>
  );
}
