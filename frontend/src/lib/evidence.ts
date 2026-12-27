export type Period = { start: number; end: number };
export type Selection = Period & { snapshot_id: string; cutoff: number };
export type Choice = {
  snapshot_id: string;
  in_run: boolean;
  instrument: {
    id: string; name: string; symbol: string; venue: string; product: "equity" | "perpetual";
    unit: string; raw_unit: string; quote: string; multiplier: string; price_step: string;
    size_step: string; calendar: string; timezone: string; version: string;
  };
  series: Period & {
    interval: string; price_type: string; adjustment: string; source: string;
    factor?: { version: string; base_date: string; published_at: number; effective_at: number };
  };
};

type Revision = { previous?: string; changes?: Period & { fields: string[] }; reason?: string };

export type Disclosure = Period & Revision & {
  kind: "news" | "fundamentals"; source: string; snapshot_id: string; purpose: string;
  coverage: "complete" | "partial" | "unavailable" | "unknown";
  actual_start?: number; actual_end?: number; limitation?: string;
  records: {
    id: string; published_at: number; available_at: number; title?: string; url?: string;
    published_date?: string; first_published_at?: number; collected_at?: number;
    summary?: string; period?: string; metric?: string; value?: string; unit?: string; issuer?: string;
  }[];
};

export type LinkedEvidence = Omit<Choice, "in_run"> & Selection & Revision & {
  status: "linked"; filed_reference: string; origin: string; choices: Choice[];
  gaps: (Period & { reason: string })[]; events: Disclosure[];
  coverage?: {
    expected: number; actual: number; duplicates: number;
    closures: (Period & { status: "closed" | "halt" | "break" })[];
  };
  bars: (TimedReading & { available_at: number; published_at: number | null; raw_volume: string | null; trade_date: string })[];
  engine: TimedReading[]; engine_error?: string; original_engine?: TimedReading[];
  run: null | {
    run_id: string; path_id: string; freeze_id: string; engine: string; strategy_version: string;
    parameters: Record<string, unknown>; series_id: string; study_date: string; revision: number;
    inputs: (Period & { snapshot_id: string; purpose: string; checksum: string })[];
    fills: { sequence: number; time: number; price: string; before: string; after: string }[];
    positions: { time: number; quantity: string }[];
    observations?: {
      book: { time: number; available_at: number; bid: string; ask: string }[];
      funding: { time: number; available_at: number; rate: string }[];
    };
  };
  references: (Period & { snapshot_id: string; filed_reference: string; run_id?: string; purpose: string; cutoff?: number;
    experiment_id?: string; path_id?: string; revision?: number; original_run_id?: string; report_revision?: string })[];
};

export type EvidenceResponse = LinkedEvidence | { status: "unlinked" | "unavailable"; reason?: string };
export type ChartView = Pick<LinkedEvidence, "instrument" | "series" | "snapshot_id" | "gaps" | "bars">;

export const fields = ["open", "high", "low", "close", "volume"] as const;
export type Reading = { time: number; open: string; high: string; low: string; close: string; volume: string | null };
export type TimedReading = Reading & { close_time: number };

function canonical(value: string | number | null | undefined) {
  if (typeof value !== "string" || !value.includes(".")) return value;
  return value.replace(/0+$/, "").replace(/\.$/, "");
}

function compareCandle(i: number, expected: TimedReading[], vibe: TimedReading[], engine: TimedReading[], vela?: Reading[]) {
  // An absent candle differs from a mark bar's explicit null volume.
  for (const field of ["time", "close_time", ...fields] as const) {
    const want = expected[i]?.[field];
    const values = [vibe[i]?.[field], engine[i]?.[field]];
    if (vela && field !== "close_time") values.push(vela[i]?.[field]);
    if (values.some(value => canonical(value) !== canonical(want))) {
      return { field, expected: want, vibe: values[0], engine: values[1], vela: values[2] };
    }
  }
}

// Compare as decimals, never by rounding to JavaScript's floating point precision.
export function compareBars(snapshot: string, expected: TimedReading[], vibe: TimedReading[], engine: TimedReading[], vela?: Reading[]) {
  const chart = vela ?? [];
  const count = Math.max(expected.length, vibe.length, engine.length, chart.length);
  for (let i = 0; i < count; i++) {
    const difference = compareCandle(i, expected, vibe, engine, vela);
    if (difference) return { snapshot, time: (expected[i] ?? vibe[i] ?? engine[i] ?? chart[i]).time, ...difference };
  }
  return null;
}

export function utc(ms: number) {
  return new Date(ms).toISOString().replace("T", " ").replace(".000Z", "Z");
}

export function span({ start, end }: Period) {
  return `[${utc(start)}, ${utc(end)})`;
}
