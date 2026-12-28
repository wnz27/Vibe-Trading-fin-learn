import { useState } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import { span, utc } from "@/lib/evidence";
import type { Comparison, EventRow, Experiment, Path } from "@/lib/experiments";
import { ExperimentReplay, type Target } from "./ExperimentReplay";

const units = new Set(["quantity", "planned", "rounding_quantity", "canceled_quantity", "pending_quantity", "unfilled_quantity"]);
const money = new Set(["notional", "maker", "taker", "fees", "fee_per_10000", "unused_budget", "opening", "closing", "gross",
  "floating", "funding", "wealth_delta", "difference"]);
const aliases: Record<string, string> = { maker: "makerFees", taker: "takerFees", difference: "residual" };
const metrics = [
  "completion", "fee_per_10000", "planned", "quantity", "rounding_quantity", "unused_budget", "fill_rate", "filled_orders",
  "submitted", "fills", "notional", "vwap", "maker", "taker", "fees", "candidates", "skipped", "downgraded", "rejected",
  "canceled", "canceled_quantity", "pending", "pending_quantity", "full", "partial", "unfilled", "unfilled_quantity",
  "opening", "closing", "gross", "floating", "funding", "wealth_delta", "difference",
];

type Open = (target: Target) => void;
const related: Record<string, string[]> = {
  completion: ["submit", "fill"], fill_rate: ["submit", "fill"], submitted: ["submit"], planned: ["submit"],
  quantity: ["fill"], fills: ["fill"], fees: ["fill"], maker: ["fill"], taker: ["fill"], fee_per_10000: ["fill"],
  funding: ["funding"], canceled: ["cancel"], rejected: ["reject"], candidates: ["signal"], skipped: ["skip"],
};

function Events({ path, open, rows }: { path: Path; open: Open; rows: EventRow[] }) {
  const { t } = useTranslation("experiments");
  return <div className="max-h-52 overflow-auto break-all font-mono text-xs">
    {!rows.length && <p>{t("none")}</p>}
    {rows.map(({ sequence, time, kind, ...entry }) => <button key={sequence}
      className="block w-full border-t py-1 text-start hover:bg-muted" onClick={() => open({ arm: path.arm, sequence, time })}>
      <strong>#{sequence} · {utc(time)} · {kind}</strong><br />
      {Object.entries(entry).map(([k, v]) => k + " " + v).join(" · ")}
    </button>)}
  </div>;
}

type Drill = { path: Path; metric: string };
type Scope = "whole" | "paired";

function matchesEntry(event: EventRow, prefix: string, metric: string) {
  if (event.leg && event.leg !== (prefix === "exit_" ? "exit" : "entry")) return false;
  if (prefix.startsWith("tier") && prefix !== "tier" + event.tier + "_") return false;
  return !["maker", "taker"].includes(metric) || metric === event.role;
}

function metricEvents(selected: Drill, prefix: string, scope: Scope, result: Comparison) {
  const included = new Set(result.included);
  const trades = new Set<string>();
  return selected.path.events.filter(event => {
    if (!related[selected.metric].includes(event.kind)) return false;
    if (event.kind === "fill" && event.trade_id) {
      if (trades.has(event.trade_id)) return false;
      trades.add(event.trade_id);
    }
    if (scope === "paired" && (!event.signal_id || !included.has(event.signal_id))) return false;
    return matchesEntry(event, prefix, selected.metric);
  });
}

type MetricProps = {
  base: string; table: Comparison[Scope]; paths: Path[]; prefix: string; metric: string;
  drill: (item: Drill) => void;
};

function metricSuffix(metric: string, side: string, point: string) {
  if (!["fill_rate", "completion"].includes(metric)) return "";
  return side === "delta" ? " " + point : "%";
}

function MetricCell({ table, paths, prefix, metric, drill, side, label }: MetricProps & {
  side: "A" | "B" | "delta"; label: string;
}) {
  const { t } = useTranslation("experiments");
  const n = table[side][prefix + metric];
  if (prefix.startsWith("tier") && side !== "A") return <td>—</td>;
  if (n == null) return <td>{t(n === null ? "noSample" : "gap")}</td>;
  const suffix = metricSuffix(metric, side, t("point"));
  const text = String(n).replace(/(\.\d{6})\d+$/, "$1…") + suffix;
  const path = paths.find(p => p?.arm === side);
  return <td title={String(n)} className="font-mono">
    {path && related[metric] ? <button className="text-primary hover:underline"
      aria-label={[side, label, text].join(" · ")} onClick={() => drill({ path, metric })}>{text}</button> : text}
  </td>;
}

function MetricRow(props: MetricProps) {
  const { t } = useTranslation("experiments");
  const { table, prefix, metric, base } = props;
  if (!((prefix + metric) in table.A)) return null;
  const label = t(aliases[metric] ?? metric, { defaultValue: metric });
  const unit = units.has(metric) ? base : money.has(metric) ? "USDT" : metric === "vwap" ? "USDT/" + base : "";
  const highlight = ["completion", "fee_per_10000"].includes(metric);
  return <tr data-metric={metric} className={`border-t ${highlight ? "bg-primary/5" : ""}`}>
    <th scope="row" className="text-start font-normal">{label} {unit}</th>
    {(["A", "B", "delta"] as const).map(side => <MetricCell key={side} {...props} label={label} side={side} />)}
  </tr>;
}

function Table({ base, scope, result, paths, open }: {
  base: string; scope: Scope; result: Comparison; paths: Path[]; open: Open;
}) {
  const { t } = useTranslation("experiments");
  const [prefix, select] = useState("");
  const [selected, drill] = useState<Drill>();
  const table = result[scope];
  const name = base + " · " + t(scope);
  const label = (key: string) => t(aliases[key] ?? key, { defaultValue: key });
  const rows = selected && metricEvents(selected, prefix, scope, result);
  return <div className="min-w-0">
    <div className="mb-2 flex items-center justify-between gap-2">
      <strong>{t(scope)}</strong>
      <select className="rounded-md border bg-background p-1" aria-label={name} value={prefix} onChange={e => {
        select(e.target.value);
        drill(undefined);
      }}>
        <option value="">{t("entry")}</option>
        {[1, 2, 3].map(i => <option key={i} value={"tier" + i + "_"}>A · {t("tier")} {i}</option>)}
        {scope === "whole" && <option value="exit_">{t("exit")}</option>}
      </select>
    </div>
    <div className="max-h-80 overflow-auto rounded-md border" dir="ltr">
      <table aria-label={name} className="w-full whitespace-nowrap text-end text-xs tabular-nums [&_td]:p-1.5 [&_th]:p-1.5">
        <thead className="sticky top-0 bg-muted"><tr>
          <th className="text-start">{t("metric")}</th><th>A</th><th>B</th><th>A − B</th>
        </tr></thead>
        <tbody>{metrics.map(metric => <MetricRow key={metric} metric={metric} base={base} paths={paths}
          table={table} prefix={prefix} drill={drill} />)}</tbody>
      </table>
    </div>
    {selected && rows && <section className="mt-2 space-y-2 text-xs"
      aria-label={[name, selected.path.arm, label(selected.metric)].join(" · ")}>
      <button className="float-end text-primary" onClick={() => drill(undefined)}>{t("close")}</button>
      <b>{selected.path.arm} · {label(selected.metric)} · {rows.length}</b>
      <Events path={selected.path} rows={rows} open={open} />
    </section>}
  </div>;
}

function Receipt({ path, open }: { path: Path; open: Open }) {
  const { t } = useTranslation("experiments");
  const [index, select] = useState(path.minutes.length - 1);
  const [visible, show] = useState(false);
  const point = path.minutes[index];
  return <details className="space-y-2 break-all border-t pt-2 text-xs" onToggle={e => show(e.currentTarget.open)}>
    <summary className="cursor-pointer font-medium">{path.arm} · {t("ledger")} · {path.path_id}</summary>
    <p>{span(path)} · run_id {path.run_id} · freeze_id {path.freeze_id}</p>
    <pre className="whitespace-pre-wrap">{JSON.stringify({ received: path.received, closing: path.closing }, null, 2)}</pre>
    {point && <label className="block">{t("minutes")} · {utc(point.time)}
      <input type="range" className="block w-full" value={index} max={path.minutes.length - 1} onChange={e => select(Number(e.target.value))} />
      {t("wealth")} {point.wealth} USDT · {t("mark")} {point.mark} · {t("position")} {point.position} · {t("floating")} {point.floating}
    </label>}
    {visible && <Events path={path} rows={path.events} open={open} />}
  </details>;
}

export function ExperimentReport({ detail, url, saveNote }: {
  detail: Experiment; url: string; saveNote: (body: object) => Promise<boolean>;
}) {
  const { t } = useTranslation("experiments");
  const [target, setTarget] = useState<{ base: string; item: Target }>();
  return detail.plan.markets.map(market => {
    const base = market.instrument.split("-")[0];
    const result = detail.comparisons[base];
    const paths = [detail.paths[base + "-A"], detail.paths[base + "-B"]];
    const open = (item: Target) => setTarget({ base, item });
    const input = paths.every(path => path?.run_id === detail.run_id)
      ? market.inputs.find(item => item.purpose === "trade") : undefined;
    return <section key={base} data-comparison={base} className="space-y-3 border-t pt-3">
      {result?.instrument === market.instrument ? <>
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="font-semibold">{market.instrument}</h3>
          <strong>{result.verdict}</strong>
          <span className="text-muted-foreground">{result.reasons.join(" · ")}</span>
        </div>
        <p className="text-xs">A · {t("left")}　 B · {t("right")}　 {t("included")} {result.included.length} · {t("excluded")} {result.excluded.length}</p>
        <div className="grid gap-3 lg:grid-cols-2">
          <Table base={base} scope="whole" result={result} paths={paths} open={open} />
          <Table base={base} scope="paired" result={result} paths={paths} open={open} />
        </div>
        <div className="flex max-h-48 flex-wrap items-center gap-2 overflow-auto">
          <strong>{t("anomalies")} · {result.anomalies.length}</strong>
          {result.anomalies.map((item, i) => <button key={i} data-anomaly={item.sequence} className="rounded-md border px-2 py-1 text-xs hover:bg-muted"
            onClick={() => open({ arm: item.first_arm, sequence: item.first_sequence, time: item.first_time, signal: item.signal_id, anomaly: item })}>
            {item.arm} #{item.sequence} · {item.reason} · {utc(item.time)}
          </button>)}
        </div>
        <div className="flex max-h-48 flex-wrap gap-2 overflow-auto">
          {[...result.included.map(signal_id => ({ signal_id, reasons: [] })), ...result.excluded].map(({ signal_id, reasons }) =>
            <button key={signal_id} data-signal={signal_id} className="break-all text-start text-xs text-primary underline"
              onClick={() => open({ signal: signal_id })}>
              {t(reasons.length ? "excluded" : "included")} · {signal_id} {reasons.join(" · ")}
            </button>)}
        </div>
      </> : <h3 className="font-medium text-warning">{market.instrument} · {t("gap")} · {market.gaps.join(" · ")}</h3>}
      {paths.map(path => path && <Receipt key={path.path_id} path={path} open={open} />)}
      {target?.base === base && createPortal(<ExperimentReplay base={base} paths={paths} target={target.item}
        url={url + "/runs/" + encodeURIComponent(detail.run_id!) + "/bars?instrument=" + encodeURIComponent(market.instrument)}
        instrument={market.instrument} input={input} close={() => setTarget(undefined)}
        saveNote={body => saveNote({ run_id: detail.run_id, ...body })} />, document.body)}
    </section>;
  });
}
