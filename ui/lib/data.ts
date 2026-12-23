// read the json `tracer export` wrote, at build time
import fs from "node:fs";
import path from "node:path";

const DIR = path.join(process.cwd(), "public", "data");

export type Truth = { service: string; component: string; kind: string };
export type IndexRow = {
  id: string; fault: string; truth: Truth; answer: string; right: boolean;
  users_hurt: boolean; when: number;
};
export type Anomaly = {
  t: number; cloud: string; service: string; component: string; signal: string;
  source: string; detail: string; score: number; user_facing: boolean;
};
export type Suspect = {
  name: string; cloud: string; kind: string; score: number; onset: number;
  instances: string[]; evidence: string[]; right: boolean;
};
export type TopoNode = { name: string; service: string; namespace: string; kind: string };
export type TopoEdge = { src: string; dst: string; port: string; via: string; allowed: boolean };
export type Topo = { cloud: string; nodes: Record<string, TopoNode>; edges: TopoEdge[] };
export type Run = {
  id: string; fault: string; cloud: string; truth: Truth; injected: number; reverted: number;
  users_hurt: boolean; users: Record<string, Record<string, [number, number][]>>;
  anomalies: Anomaly[]; suspects: Suspect[];
  topology: Record<string, { before: Topo; now: Topo | null }>;
  investigation: { model: string; seconds: number; verdict: Record<string, unknown>;
                   tool_calls: { tool: string; args: Record<string, string> }[] } | null;
};
export type EvalBlock = { runs: number; top1: number; top3: number; kind: number;
                          median_lead_s: number | null; median_rank_ms: number | null };
export type Eval = { summary: { overall: EvalBlock; faults: Record<string, EvalBlock> } };

function read<T>(p: string, fallback: T): T {
  const f = path.join(DIR, p);
  return fs.existsSync(f) ? (JSON.parse(fs.readFileSync(f, "utf8")) as T) : fallback;
}

export const index = (): IndexRow[] => read("index.json", []);
export const run = (id: string): Run => read(`runs/${id}.json`, null as unknown as Run);
export const evaluation = (): Eval | null => read("eval.json", null);
