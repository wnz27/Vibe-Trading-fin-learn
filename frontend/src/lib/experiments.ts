import type { Period, Selection } from "./evidence";

// Only publish diagnostics with a known-safe path or snapshot reference.
export const experimentDiagnostics = [
  /^(?:BTC|ETH)-[AB] · run_[a-f0-9]{32} 原始账本或结束凭据损坏$/,
  /^(?:BTC|ETH)-USDT-SWAP\.OKX A\/B · (?:trade|mark|book|funding|warmup) · [a-f0-9]{64} 缺失、损坏或已撤权$/,
  /^A\/B · 原版 (?:template|strategy|runner) [a-f0-9]{64} 缺失或损坏$/,
  /^(?:A\/B · 原版策略参数变化或缺失|引擎、依赖、模板或分析版本变更，需新修订|方案已变更，请重新核对|请仅提交脱敏的研究文本)$/,
];

export const instruments = ["BTC-USDT-SWAP.OKX", "ETH-USDT-SWAP.OKX"];
export type Source = Selection & { filed_reference: string; origin: string };
export type Snapshot = Period & { instrument: string; snapshot_id: string };
export type Summary = {
  experiment_id: string; revision: number; question: string; status: string; run_id?: string; original_run_id?: string;
};
export type Run = Pick<Summary, "experiment_id" | "revision" | "run_id">;
export type Citation = {
  note_id: string; revision: number; text: string; available_at: string; line: number; filed_reference?: string;
  snapshot_id?: string; event_id?: string; instrument?: string; source: string; url?: string; after_cutoff?: boolean;
  identity_hash: string; run_id?: string; revision_id: string;
};
type Plan = {
  question: string; definition: string; source: Partial<Source>; hypothesis: string; criteria: string; template: string;
  parameters: Record<string, string | number>; defaults: Record<string, string | number>; rules: Record<string, string>;
  versions: object; evidence: { support: Citation[]; against: Citation[]; selected?: Citation[]; unknown: string[]; scope: string };
  markets: {
    instrument: string; rules: object; gaps: string[];
    inputs: (Period & { purpose: string; snapshot_id: string; checksum: string })[];
  }[];
  issues: string[]; changes: string[]; reason: string;
};
export type Experiment = Summary & {
  fingerprint: string; idea_id: string; plan_revision: string; plan: Plan; progress: Record<string, string>;
  approval?: object; strategy?: { source: string; checksum: string; versions: object; parameters: Plan["parameters"] };
  report_revision?: string; report?: string; difference?: object | null; notes: object[];
  paths: Record<string, Path>; comparisons: Record<string, Comparison>;
};

export type EventRow = {
  sequence: number; time: number; kind: string; signal_id?: string; order_id?: string; leg?: string; tier?: number;
  trade_id?: string; price?: string; quantity?: string; role?: string; before?: string; after?: string; reason?: string;
};
export type Path = Period & {
  arm: "A" | "B"; instrument: string; path_id: string; run_id: string; freeze_id: string;
  events: EventRow[]; received: Record<string, string>; closing: Record<string, string>;
  minutes: { time: number; wealth: string; mark: string; position: string; floating: string }[];
};
export type Anomaly = {
  arm: string; signal_id: string; sequence: number; time: number; reason: string;
  first_arm: string; first_time: number; first_sequence: number;
};
type Table = Record<"A" | "B" | "delta", Record<string, string | number | null>>;
export type Comparison = {
  instrument: string; verdict: string; reasons: string[]; included: string[];
  excluded: { signal_id: string; reasons: string[] }[]; anomalies: Anomaly[]; whole: Table; paired: Table;
};
