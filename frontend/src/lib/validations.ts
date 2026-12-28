import type { Period } from "./evidence";

export type Choice = Period & { id: string; fingerprint: string };
export type Base = "BTC" | "ETH";
export type Regime = "up" | "down" | "flat";
export type Criteria = {
  development_end: string; basis: string; observation_days: number; regime_pct: string; regimes: Record<Regime, number>;
  min_pairs: number; min_closed: number; final_min_pairs: number; final_min_closed: number; min_common_days: number;
  passing_windows: number; scenario_windows: number; cutoff_minutes: number;
  min_return_pct: string; min_excess_pp: string; max_drawdown_pct: string; recovery_minutes: number; recovery_required: boolean;
  parameter: "volume" | "take" | "body"; low: string; high: string; maker_bps: string; taker_bps: string; slippage_bps: string;
  max_drop_pp: string; max_drawdown_increase_pp: string;
};
type Identity = { instrument: string; path_id: string; source_hash: string; parameters_hash: string; assumptions_hash: string };
type Approval = { owner: string; approved_at: string };
export type Qualification = {
  status: "active" | "suspended" | "revoked" | "unknown";
  history: { owner: string; time: string; reason: string; before: string; after: string }[];
};
export type Admission = { allowed: boolean; reason: string; status: string; report_revision?: string };
export type Origin = { experiment_id: string; revision: number; run_id: string; report_revision: string };
type Source = Origin & {
  freeze_id: string; hypothesis: string; criteria: string; development_end: string; reproduced: boolean;
  parameters: Record<string, string | number>; results: Record<Base, { pairs: number; conclusion: string; benchmark_path_id: string }>;
};
export type Summary = {
  validation_id: string; revision: number; fingerprint: string; created_at: string; reason: string; question: string;
  report_revision?: string; experiment_id?: string; verdicts?: Record<string, string>;
  status: "draft" | "running" | "waiting" | "screened" | "discarded" | "complete" | "failed" | "publishing";
};
export type ValidationIndex = { choices: Choice[]; validations: Summary[] };

export type Detail = Summary & {
  rolling?: Stage; final?: Stage; exposure_end?: string; validator?: string;
  stages?: Record<string, { run_id: string; registered_at: string; report_revision?: string; receipt?: string;
    access: { window: string; opened_at: string; warmup: Period }[] }>;
  difference?: { window: string; path_id: string; time: number | null; sequence?: number; field: string;
    event?: string; original: unknown; replay: unknown };
  source: Source; issues: string[]; error?: string; identities: Record<Base, Identity>; criteria: Partial<Criteria>;
  windows: Choice[]; holdout: Choice | null; approval?: Approval; final_approval?: Approval; roster: Base[]; lock_id?: string;
  receipt?: string; qualifications: Partial<Record<Base, Qualification>>; notes: { time: string; text: string }[];
};

type Verdict = "pass" | "fail" | "insufficient" | "invalid";
export type Check = {
  metric: string; unit: string; operator: string; threshold: string | number; value: string | number | null;
  delta: string | null; status: Verdict; reason: string; required: boolean;
  total?: number; unknown?: number; worst_window?: string | null;
};
export type Drawdown = {
  peak_time: number; peak: string; trough_time: number; trough: string; recovery_time: number | null;
  depth_pct: string; minutes: number; from_trough_minutes: number;
};
type Entries = {
  submitted: number; unfilled: number; fill_rate: string | null; completion: string | null; fee_per_10000: string | null;
  quantity: string; planned: string; filled_orders: number; fees: string; notional: string;
};
export type Arm = Entries & {
  path_id: string; return_pct: string; max_drawdown_pct: string; deepest: Drawdown | null; slowest: Drawdown | null;
  drawdowns: Drawdown[]; closed: number; open: number; candidates: number; paired: Entries; mark: string; position: string;
  floating: string; pending: number; exit_pending: number; opening: string; closing: string;
};
export type Row = Period & {
  window: string; scenario: string; base: Base; regime: Regime | null; A?: Arm; B?: Arm; pairs: number;
  excluded: { signal_id: string; reasons: string[] }[]; excess_pp: string; cash_pct: string; drop_pp: string;
  drawdown_increase_pp: string; signals_delta?: number; closed_delta?: number; pairs_delta?: number;
  verdict: Verdict; checks: Check[]; reason: string;
};
type Daily = { pnl: string; return_pct: string; weight_pct: string | null };
export type Stage = {
  checks: Record<Base, Check[]>; verdicts: Record<Base, Verdict>; rows: Row[];
  portfolio: {
    common_days: number; loss_days: number; missing_days: string[]; correlation: string | null; reason: string;
    worst_day: { date: string; BTC: string; ETH: string } | null; days: { date: string; BTC: Daily; ETH: Daily }[];
  };
};
