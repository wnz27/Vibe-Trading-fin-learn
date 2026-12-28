import { JournalEvidence, journalLabel } from "./JournalEvidence";
import { ContributionTable } from "./ContributionTable";
import { AttributionError, SessionAttribution, type SessionPoint } from "./SessionAttribution";
import { ReturnPeriods, type ReturnPeriod } from "./ReturnPeriods";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { personalApi, request, type PersonalVersion } from "@/lib/api";
import { CombinedJournals } from "./CombinedJournals";
import { MiniEquityChart } from "@/components/charts/MiniEquityChart";

type Effects = { price: number; dividends: number; fees: number; net: number };
type Report = Effects & {
  currency: string; version: string; start: string; end: string; opening_close: string | null;
  converted_records?: Record<string, number>;
  opening: number; closing: number; cash_flow: number; asset_flow: number;
  twr: number | null; max_drawdown: number | null;
  positions: (Effects & { symbol: string })[];
  return_periods?: ReturnPeriod[];
  curve: SessionPoint[];
};
const input = "max-w-full rounded-md border bg-background px-2 py-1.5 text-xs";
const lines = ["opening", "cash_flow", "asset_flow", "price", "dividends", "fees", "closing"] as const;

type Check = {
  matched: boolean;
  checked: number;
  daily?: { sessions: number; fields: string[]; mismatched_sessions: number; first_difference: string | null };
  differences: {field: string; journal: string; statement: string; difference: string}[];
};

type Translation = Omit<Report, "version" | "start" | "end" | "opening_close" | "positions"> & {
  fx_effect: number;
  cash_fx: number;
  positions: (Effects & { symbol: string; fx_effect: number })[];
  opening_rate: string;
  closing_rate: string;
};

function useCheck<T>({ version, start, end }: Report, path: string) {
  const [result, show] = useState<T>();
  const [busy, wait] = useState(false);
  const [failed, fail] = useState<string>();

  function reset() {
    show(undefined);
    fail(undefined);
  }

  async function submit(data: Record<string, FormDataEntryValue | null>, explain: (message: string) => string) {
    wait(true);
    reset();
    try {
      show(await request<T>(path, {
        method: "POST", body: JSON.stringify({ version, start, end, ...data }),
      }));
    } catch (error) {
      fail(explain(error instanceof Error ? error.message : ""));
    } finally {
      wait(false);
    }
  }

  return { result, busy, failed, reset, submit, fail };
}

function Performance({ report }: { report: Pick<Report, "twr" | "max_drawdown"> }) {
  const { t, i18n } = useTranslation();
  const percent = new Intl.NumberFormat(i18n.language, { style: "percent", maximumFractionDigits: 2 });
  return <>{t("portfolio.attribution.twr")} {report.twr == null ? "—" : percent.format(report.twr)} · {t("runDetail.maxDrawdown")} {report.max_drawdown == null ? "—" : percent.format(report.max_drawdown)}</>;
}

function formattedAmount(format: Intl.NumberFormat, key: string, value: number) {
  return format.format(key === "fees" && value ? -value : value);
}

function TranslatedTotals({ currency, result }: { currency: string; result: Translation }) {
  const { t, i18n } = useTranslation();
  const amount = new Intl.NumberFormat(i18n.language, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return <div role="status" className="space-y-2">
    <p className="font-semibold"><bdi>{currency} → {result.currency} · {result.opening_rate} → {result.closing_rate}</bdi></p>
    <dl>{([...lines.slice(0, -1), "fx_effect", "closing", "net"] as const).map(key =>
      <div key={key} className="flex justify-between gap-2 border-b py-1.5 last:font-semibold">
        <dt>{key === "fx_effect" ? t("paper.fxEffect") : t(`portfolio.attribution.${key}`)}</dt>
        <dd><bdi>{formattedAmount(amount, key, result[key])}</bdi></dd>
      </div>)}</dl>
    <p><Performance report={result} /></p>
    <ReturnPeriods periods={result.return_periods} />
  </div>;
}

function highlightRate(message: string, area: HTMLTextAreaElement | null, dates: string[]) {
  const day = /^journal_fx_invalid: expected (opening|\d{4}-\d{2}-\d{2}),/.exec(message)?.[1];
  if (!day) return "";
  const row = dates.indexOf(day) + 1;
  if (area && row > 0) {
    const entries = area.value.split("\n");
    const offset = entries.slice(0, row).join("\n").length + 1;
    area.focus();
    area.setSelectionRange(offset, offset + (entries[row]?.length ?? 0));
  }
  return day;
}

function CurrencyCheck({ report }: { report: Report }) {
  const { t } = useTranslation();
  const { result, busy, failed, reset, submit } = useCheck<Translation>(report, "/api/portfolio/attribution/fx");
  const rates = useRef<HTMLTextAreaElement>(null);
  const { currency, opening_close, curve } = report;
  const dates = [opening_close ?? "opening", ...curve.map(row => row.date)];
  const template = [currency, ...dates].map(value => value + ",").join("\n");
  return <details className="rounded-lg border p-3 text-xs">
    <summary className="cursor-pointer font-semibold">{t("portfolio.attribution.translate")}</summary>
    <div className="mt-3 grid items-start gap-4 md:grid-cols-2">
      <form className="grid gap-3" onChange={reset} onSubmit={event => {
        event.preventDefault();
        const fx_csv = new FormData(event.currentTarget).get("rates");
        void submit({ fx_csv }, message => highlightRate(message, rates.current, dates));
      }}>
        <label className="grid gap-2 leading-relaxed text-muted-foreground">
          {t("portfolio.attribution.rateHint", { currency })}
          <textarea ref={rates} name="rates" required maxLength={131072} rows={9} dir="ltr" spellCheck={false}
            defaultValue={template} readOnly={busy} className={input + " w-full font-mono text-foreground"} />
        </label>
        <button disabled={busy} className="justify-self-start rounded-md bg-primary px-3 py-1.5 text-primary-foreground">
          {busy ? "…" : t("portfolio.attribution.translate")}
        </button>
        {failed !== undefined && <p role="alert" className="text-warning">
          {t("portfolio.attribution.rateError")} {failed && <bdi>{failed}</bdi>}
        </p>}
      </form>
      <div className="space-y-3">
        <p className="leading-relaxed text-muted-foreground">{t("portfolio.attribution.fxMethod")}</p>
        {result && <TranslatedTotals currency={currency} result={result} />}
      </div>
    </div>
    {result && <SessionAttribution curve={result.curve} currency={result.currency} />}
    {result && <CurrencyAllocation result={result} />}
  </details>;
}

function CurrencyAllocation({ result }: { result: Translation }) {
  const { t } = useTranslation();
  if (!result.positions || result.cash_fx == null) return null;
  return <div className="mt-4 space-y-2">
    <p className="leading-relaxed text-muted-foreground">{t("portfolio.attribution.fxAllocation")}</p>
    <ContributionTable report={result} />
  </div>;
}

const statementLimit = 131072;
const statementFields = ["opening", "cash_flow", "asset_flow", "dividends", "fees", "closing", "closing_cash", "positions"] as const;

async function decodeStatement(file: File) {
  // Bound allocation before decoding. Count characters after newline normalization.
  if (file.size > 4 * statementLimit + 3) throw new Error();
  const text = new TextDecoder("utf-8", { fatal: true })
    .decode(await file.arrayBuffer()).replace(/\r\n?/g, "\n");
  if (!text.trim() || text.includes("\0") || text.length > statementLimit) throw new Error();
  return text;
}

function useStatementFile(reset: () => void) {
  const [text, setText] = useState<string>();
  const [error, setError] = useState(false);
  const [loading, setLoading] = useState(false);

  async function read(file?: File) {
    reset();
    setError(false);
    setText(undefined);
    if (!file) return;
    setLoading(true);
    try {
      setText(await decodeStatement(file));
    } catch {
      setError(true);
    } finally {
      setLoading(false);
    }
  }

  return { read, text, error, loading, active: loading || error || text !== undefined };
}

function StatementFile({ file, busy }: { file: ReturnType<typeof useStatementFile>; busy: boolean }) {
  const { t } = useTranslation();
  return <>
    <div className="flex flex-wrap items-center gap-2">
      <label className="grid gap-1">
        {t("portfolio.attribution.statementFile")}
        {/* Suspense can detach the input during a click. Clear it on return to manual mode. */}
        <input type="file" accept=".csv,text/csv" disabled={busy} className={input}
          ref={picker => { if (picker && !file.active) picker.value = ""; }}
          onChange={event => void file.read(event.currentTarget.files?.[0])} />
      </label>
      {file.active && <button type="button" disabled={busy}
        className="text-primary underline" onClick={() => void file.read()}>
        {t("portfolio.attribution.manual")}
      </button>}
    </div>
    {file.error && <p role="alert" className="text-warning">{t("portfolio.attribution.fileError")}</p>}
  </>;
}

const rowTemplates = [
  ["daily", "dailyHint", "addDaily", "daily,YYYY-MM-DD,closing,closing_cash[,cash_flow,asset_flow,dividends,fees]"],
  ["holdings", "holdingsHint", "addHoldings", "holdings,YYYY-MM-DD,1,AAPL.US,8"],
  ["valued", "valuedHint", "addValued", "valued,YYYY-MM-DD,1,AAPL.US,8,440.00"],
  ["trades", "tradesHint", "addTrades", "trades,YYYY-MM-DD,2,AAPL.US,buy,4,108.00,1.00,AAPL.US,sell,4,110.00,1.00"],
  ["fills", "fillHint", "addFills", "fills,YYYY-MM-DD,2,AAPL.US,buy,1,27.25,0.50,AAPL.US,buy,3,27.50,0.50"],
  ["credits", "creditHint", "addCredits", "credits,YYYY-MM-DD,1,AAPL.US,12.00,1.00"],
] as const;

type RowKind = typeof rowTemplates[number][0];

function rowGroup(kind: string) {
  return kind === "valued" ? "holdings" : kind;
}

function rowGroups(text: string) {
  return new Set(Array.from(text.matchAll(/^\s*(\w+)\s*,/gm), match => rowGroup(match[1])));
}

function StatementEditor({ report, busy, file, reset, fail }: {
  report: Report; busy: boolean; file: ReturnType<typeof useStatementFile>; reset: () => void; fail: (error: string) => void;
}) {
  const { t } = useTranslation();
  const area = useRef<HTMLTextAreaElement>(null);
  const [groups, setGroups] = useState<Set<string>>(() => new Set());
  const template = [
    `start,${report.start}`, `end,${report.end}`, `currency,${report.currency}`,
    ...statementFields.map(key => key + ","),
  ].join("\n") + "\n";

  function appendRows(kind: RowKind) {
    const box = area.current;
    if (!box) return;
    const before = box.value.trimEnd() + "\n";
    const rows = report.curve.map(({ date }) => kind === "daily" ? `daily,${date},,` : `${kind},${date},`);
    const next = before + rows.join("\n") + "\n";
    reset();
    if (next.length > box.maxLength) { fail(""); return; }
    box.value = next;
    setGroups(rowGroups(next));
    box.focus();
    const offset = before.length + rows[0].length - (kind === "daily" ? 1 : 0);
    box.setSelectionRange(offset, offset);
  }

  return <>
    <div className="grid gap-3 sm:grid-cols-2">
      {file.active && <textarea aria-label={t("portfolio.attribution.statement")} value={file.text ?? ""}
        readOnly rows={12} dir="ltr" spellCheck={false} className={input + " w-full font-mono"} />}
      <textarea ref={area} hidden={file.active} disabled={file.active} name="statement"
        onChange={e => setGroups(rowGroups(e.currentTarget.value))} required maxLength={statementLimit}
        rows={12} dir="ltr" spellCheck={false} aria-label={file.active ? undefined : t("portfolio.attribution.statement")}
        defaultValue={template} readOnly={busy} className={input + " w-full font-mono"} />
      <dl className="space-y-1">
        {statementFields.map(key => <div key={key} className="flex flex-wrap justify-between gap-1 border-b py-1">
          <dt><code>{key}</code></dt><dd>{t(`portfolio.attribution.${key}`)}</dd>
        </div>)}
      </dl>
    </div>
    <RowButtons disabled={busy || file.active} groups={groups} days={report.curve.length} append={appendRows} />
  </>;
}

function RowButtons({ disabled, groups, days, append }: {
  disabled: boolean; groups: Set<string>; days: number; append: (kind: RowKind) => void;
}) {
  const { t } = useTranslation();
  return rowTemplates.map(([kind, hint, label, example]) =>
    <div key={kind} className="space-y-1 text-muted-foreground">
      <p>{t(`portfolio.attribution.${hint}`)}</p>
      <code dir="ltr" className="block break-all">{example}</code>
      <button type="button" disabled={disabled || groups.has(rowGroup(kind)) || !days}
        className="font-medium text-primary underline underline-offset-2 disabled:opacity-50"
        onClick={() => append(kind)}>{t(`portfolio.attribution.${label}`, { days })}</button>
    </div>);
}

function DifferenceLabel({ field }: { field: string }) {
  const { t } = useTranslation();
  const credit = /^daily\.(\d{4}-\d{2}-\d{2})\.credit\|([^|]+)\|([\d.]+)\|([\d.]+)$/.exec(field);
  if (credit) {
    return <><bdi>{credit[1]}</bdi> · <bdi>{credit[2]}</bdi>
      <br />{t("portfolio.attribution.dividends")} <bdi>{credit[3]}</bdi> · {t("paper.fee")} <bdi>{credit[4]}</bdi></>;
  }
  const fill = /^daily\.(\d{4}-\d{2}-\d{2})\.fill\|([^|]+)\|(buy|sell)\|(\d+)\|([\d.]+)\|([\d.]+)$/.exec(field);
  if (fill) {
    return <><bdi>{fill[1]}</bdi> · <bdi>{fill[2]}</bdi> · {fill[3] === "buy" ? t("paper.buy") : t("paper.sell")}
      <br />{t("portfolio.attribution.qty")} <bdi>{fill[4]}</bdi> · {t("paper.price")} <bdi>{fill[5]}</bdi> · {t("paper.fee")} <bdi>{fill[6]}</bdi></>;
  }
  return <DailyLabel field={field} />;
}

function DailyLabel({ field }: { field: string }) {
  const { t } = useTranslation();
  const trade = /^daily\.(\d{4}-\d{2}-\d{2})\.(buy|sell)\.(qty|gross|fees)\.(.+)$/.exec(field);
  if (trade) {
    const side = trade[2] === "buy" ? t("paper.buy") : t("paper.sell");
    const metric = trade[3] === "gross" ? t("portfolio.attribution.tradeGross") :
      trade[3] === "qty" ? t("portfolio.attribution.qty") : t("portfolio.attribution.fees");
    return <><bdi>{trade[1]}</bdi> · <bdi>{trade[4]}</bdi> · {side} · {metric}</>;
  }
  const holding = /^daily\.(\d{4}-\d{2}-\d{2})\.(qty|market_value)\.(.+)$/.exec(field);
  if (holding) {
    const metric = holding[2] === "qty" ? t("portfolio.attribution.qty") : t("portfolio.attribution.market_value");
    return <><bdi>{holding[1]}</bdi> · <bdi>{holding[3]}</bdi> · {metric}</>;
  }
  const daily = /^daily\.(\d{4}-\d{2}-\d{2})\.(\w+)$/.exec(field);
  if (!daily) return <bdi>{field}</bdi>;
  return <><bdi>{daily[1]}</bdi> · {t(`portfolio.attribution.${daily[2]}`, { defaultValue: daily[2] })}</>;
}

const dailyFields = [
  ["qty", "dailyHoldings"], ["market_value", "market_value"], ["trade_groups", "trade_groups"],
  ["fill_count", "fill_count"], ["credit_count", "credit_count"],
] as const;

function DailyDifferences({ daily }: { daily: NonNullable<Check["daily"]> }) {
  const { t } = useTranslation();
  return <p>
    {t("portfolio.attribution.dailyDiff", { days: daily.sessions, changed: daily.mismatched_sessions })}
    {dailyFields.map(([field, label]) => daily.fields?.includes(field) &&
      <span key={field}> · {t(`portfolio.attribution.${label}`)}</span>)}
    {daily.first_difference && <> · {t("portfolio.attribution.firstDiff")} <bdi>{daily.first_difference}</bdi></>}
  </p>;
}

function StatementResult({ result }: { result: Check }) {
  const { t } = useTranslation();
  return <div role="status" className="mt-3 max-h-96 space-y-2 overflow-auto">
    <p className={result.matched ? "font-medium" : "font-medium text-warning"}>
      {t(result.matched ? "portfolio.attribution.matched" : "portfolio.attribution.delta")} · {result.matched ? result.checked : result.differences.length + " / " + result.checked}
    </p>
    {result.daily && <DailyDifferences daily={result.daily} />}
    {!result.matched && <table className="w-full whitespace-nowrap text-end [&_th]:p-2 [&_td]:p-2 [&_tr]:border-b">
      <thead><tr><th /><th>{t("portfolio.attribution.title")}</th><th>{t("portfolio.attribution.statement")}</th><th>Δ</th></tr></thead>
      <tbody>{result.differences.map(row => <tr key={row.field}>
        <th scope="row" className="text-start"><DifferenceLabel field={row.field} /></th>
        <td><bdi>{row.journal}</bdi></td><td><bdi>{row.statement}</bdi></td><td><bdi>{row.difference}</bdi></td>
      </tr>)}</tbody>
    </table>}
  </div>;
}

function statementError(message: string) {
  return /^statement_session_mismatch: (\d{4}-\d{2}-\d{2})$/.exec(message)?.[1] ?? "";
}

function StatementCheck({ report }: { report: Report }) {
  const { t } = useTranslation();
  const { result, busy, failed, reset, fail, submit } = useCheck<Check>(report, "/api/portfolio/attribution/statement");
  const file = useStatementFile(reset);
  const pending = busy || file.loading;
  const disabled = pending || file.error;
  return <details className="rounded-lg border p-3 text-xs">
    <summary className="cursor-pointer font-semibold">{t("portfolio.attribution.check")}</summary>
    <form className="mt-3 space-y-3" onChange={reset} onSubmit={event => {
      event.preventDefault();
      if (disabled) return;
      const statement_csv = file.text ?? new FormData(event.currentTarget).get("statement");
      void submit({ statement_csv }, statementError);
    }}>
      <p className="leading-relaxed text-muted-foreground">{t("portfolio.attribution.instructions")}</p>
      <StatementFile file={file} busy={pending} />
      <StatementEditor report={report} busy={busy} file={file} reset={reset} fail={fail} />
      <button className="rounded-md bg-primary px-3 py-1.5 text-primary-foreground" disabled={disabled}>
        {pending ? "…" : t("portfolio.attribution.check")}
      </button>
    </form>
    {failed !== undefined && <p role="alert" className="mt-2 text-warning">
      {t("portfolio.attribution.invalid")} {t("portfolio.attribution.dailyError")} {failed && <bdi>{failed}</bdi>}
    </p>}
    {result && <StatementResult result={result} />}
  </details>;
}

function usePeriod(version: string) {
  const [query, setQuery] = useState("");
  const [report, setReport] = useState<Report>();
  const [error, setError] = useState<string>();
  const [range, setRange] = useState<string[]>([]);
  useEffect(() => {
    const controller = new AbortController();
    setReport(undefined);
    setError(undefined);
    request<Report>(`/api/portfolio/attribution?version=${encodeURIComponent(version)}${query}`, { signal: controller.signal })
      .then(result => {
        if (controller.signal.aborted) return;
        if (result.version !== version) throw new Error();
        if (!query) setRange([result.start, result.end]);
        setReport(result);
      })
      .catch(err => {
        if (!controller.signal.aborted) setError(err instanceof Error ? err.message : "");
      });
    return () => controller.abort();
  }, [query, version]);

  return { report, range, error, setQuery };
}

function Period({ version }: { version: string }) {
  const { t } = useTranslation();
  const { report, range, error, setQuery } = usePeriod(version);
  return <div className="space-y-4 text-sm tabular-nums">
    {range.length > 0 && <form className="flex flex-wrap items-end gap-3" onSubmit={event => {
      event.preventDefault();
      const fields = new FormData(event.currentTarget);
      setQuery("&" + new URLSearchParams({ start: String(fields.get("start")), end: String(fields.get("end")) }));
    }}>
      {(["start", "end"] as const).map((field, i) => <label key={field} className="grid gap-1 text-xs">
        {t(`reports.${field}Date`)}
        <input className={input} name={field} type="date" required defaultValue={range[i]} min={range[0]} max={range[1]} />
      </label>)}
      <button className="rounded-md bg-primary px-3 py-1.5 text-xs text-primary-foreground">{t("reports.refresh")}</button>
    </form>}
    {error !== undefined ? <p role="alert" className="text-warning"><AttributionError message={error} /></p> : report ? <PeriodReport report={report} /> : "…"}
  </div>;
}

function PeriodSummary({ report }: { report: Report }) {
  const { t, i18n } = useTranslation();
  const format = new Intl.NumberFormat(i18n.language, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return <div className="grid items-start gap-6 lg:grid-cols-2">
    <div>
      <p className="text-xs text-muted-foreground">{t("portfolio.attribution.net")} · {report.currency} · {report.start} → {report.end}</p>
      <div className="my-2 text-2xl font-semibold">{format.format(report.net)}</div>
      <p className="mb-3 text-xs"><Performance report={report} /></p>
      {report.twr != null && <MiniEquityChart data={[{ time: report.opening_close ?? report.start, equity: 0 },
        ...report.curve.map(point => ({ time: point.date, equity: Number(point.twr) }))]} />}
      <p className="mt-3 text-xs leading-relaxed text-muted-foreground">{t("portfolio.attribution.note")}</p>
    </div>
    <dl>{lines.map(key => <div className="flex justify-between gap-2 border-b py-1.5 last:font-semibold" key={key}>
      <dt>{t(`portfolio.attribution.${key}`)}{key === "opening" && report.opening_close ? " · " + report.opening_close : ""}</dt>
      <dd>{formattedAmount(format, key, report[key])}</dd>
    </div>)}</dl>
  </div>;
}

function PeriodReport({ report }: { report: Report }) {
  const { t } = useTranslation();
  return <>
    <PeriodSummary report={report} />
    {report.converted_records && <div className="flex flex-wrap items-center gap-3 text-xs">
      <span className="text-muted-foreground">{t("portfolio.attribution.convertedRows")}</span>
      {Object.entries(report.converted_records).map(([code, count]) =>
        <bdi key={code} className="rounded bg-muted px-2 py-1" dir="ltr">{code} → {report.currency} · {count}</bdi>)}
    </div>}
    <ReturnPeriods periods={report.return_periods} />
    <SessionAttribution key={report.start + report.end} curve={report.curve} currency={report.currency} />
    <CurrencyCheck key={"fx" + report.start + report.end} report={report} />
    <StatementCheck key={"statement" + report.start + report.end} report={report} />
    <ContributionTable report={report} />
  </>;
}

export function JournalWarning({ rows }: { rows: PersonalVersion[] }) {
  const { t } = useTranslation();
  const failed = rows.filter(row => row.error);
  if (!failed.length) return null;
  return <div role="alert" className="space-y-1 rounded-lg border border-border bg-muted/50 p-3 text-sm">
    <p>{t("paper.journalUnavailable")}</p>
    {failed.map(row => <div key={row.version}>
      <bdi>{row.market.toUpperCase()} · {row.through}</bdi>
      <JournalEvidence row={row} />
    </div>)}
  </div>;
}

function JournalSelector({ currencies }: { currencies?: string[] }) {
  const { t } = useTranslation();
  const [rows, setRows] = useState<PersonalVersion[]>();
  const [selection, setSelection] = useState("");
  const [error, setError] = useState(false);
  useEffect(() => {
    let active = true;
    personalApi.list().then(items => {
      if (active) setRows(items);
    }).catch(() => { if (active) setError(true); });
    return () => { active = false; };
  }, []);
  if (error) return <p role="alert">{t("portfolio.attribution.error")}</p>;
  if (!rows) return <>…</>;
  const usable = rows.filter(row => !row.error);
  if (!usable.length) return <><JournalWarning rows={rows} /><a className="text-primary" href="/paper-trading?personal">{t("paper.learn")} →</a></>;
  const current = usable.find(row => row.version === selection) ?? usable[0];
  return <>
    <JournalWarning rows={rows} />
    {usable.length > 1 && <CombinedJournals rows={usable} currencies={currencies} />}
    <select value={current.version} className={input} aria-label={t("paper.file")} onChange={event => setSelection(event.target.value)}>
      {usable.map((row, index) => <option key={row.version} value={row.version}>{journalLabel(row, index, t)}</option>)}
    </select>
    <JournalEvidence row={current} />
    <Period version={current.version} key={current.version} />
  </>;
}

export function JournalAttribution({ version, currencies }: { version?: string; currencies?: string[] }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  return <details className="min-w-0 rounded-xl border bg-card p-5" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary className="cursor-pointer font-semibold">{t("portfolio.attribution.title")}</summary>
    {open && <div className="mt-4 space-y-4">{version ? <Period key={version} version={version} /> : <JournalSelector currencies={currencies} />}</div>}
  </details>;
}
