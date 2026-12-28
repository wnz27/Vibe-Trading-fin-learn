import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Link } from "react-router";
import { useTranslation } from "react-i18next";
import { ChartCandlestick, RefreshCw, X } from "lucide-react";
import { useDialogFocus } from "@/components/command/useDialogFocus";
import { EvidenceBars } from "./EvidenceBars";
import { Experiments } from "./Experiments";
import { instruments } from "@/lib/experiments";
import { request } from "@/lib/api";
import { span, utc, type Choice, type Disclosure, type EvidenceResponse, type LinkedEvidence, type Selection } from "@/lib/evidence";
import "@/i18n/evidence";

const button = "inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-sm hover:bg-muted disabled:opacity-50";
type Props = { project: string; reference: string };

function WindowForm({ current, select }: { current: Selection; select: (next: Selection) => void }) {
  const { t } = useTranslation("evidence");
  const [invalid, setInvalid] = useState(false);
  return <form className="flex flex-wrap items-end gap-2" onSubmit={event => {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const read = (key: string) => Date.parse(data.get(key) + "Z");
    const start = read("start");
    const end = read("end");
    setInvalid(end <= start);
    if (end > start) select({ snapshot_id: current.snapshot_id, start, end, cutoff: read("cutoff") });
  }}>
    {(["start", "end", "cutoff"] as const).map(key => <label key={key} className="text-xs text-muted-foreground">
      {t(key)}
      <input name={key} type="datetime-local" required step="0.001" defaultValue={new Date(current[key]).toISOString().slice(0, -1)}
        className="mt-1 block rounded-md border bg-background px-2 py-1.5 text-foreground" />
    </label>)}
    <button className={button}>{t("read")}</button>
    {invalid && <p role="alert" className="text-warning">{t("invalid")}</p>}
  </form>;
}

function Revision({ previous, reason, changes }: Pick<Disclosure, "previous" | "reason" | "changes">) {
  const { t } = useTranslation("evidence");
  return previous && <p className="break-all text-xs">{t("previous")} · {previous} · {reason}
    {changes && <> · {span(changes)} · {changes.fields.join(", ")}</>}
  </p>;
}

function ResearchDraft({ project, view }: { project: string; view: LinkedEvidence }) {
  const { t } = useTranslation(["evidence", "translation"]);
  const { series, instrument, run } = view;
  const { filed_reference, snapshot_id, origin, start, end, cutoff } = view;
  const comparison = instruments.includes(instrument.id) && series.interval === "1m" && series.price_type === "trade" &&
    <Experiments project={project} source={{ filed_reference, snapshot_id, origin, start, end, cutoff }} />;
  if (!view.bars.length || view.gaps.length || view.engine_error || view.engine.length !== view.bars.length) return comparison;
  const lines = [
    t("translation:home.periodPrompt", { symbol: instrument.id }),
    [instrument.product, series.interval, series.price_type, series.adjustment, span(view)].join(" · "),
    [t("snapshot"), view.snapshot_id, t("cutoff"), utc(view.cutoff)].join(" · "),
  ];
  if (run?.series_id && run.inputs.some(input => input.snapshot_id === view.snapshot_id)) {
    lines.push(t("ledger") + " · " + run.series_id);
  }
  return <>{comparison}<Link className={button} to="/" state={{ paperDraft: lines.join("\n") }}>{t("draft")}</Link></>;
}

function Disclosures({ events }: { events: Disclosure[] }) {
  const { t } = useTranslation("evidence");
  return events.map(event => <section key={event.snapshot_id} className="space-y-1 border-t pt-3">
    <h4 className="font-medium">{t(event.kind)} · {event.source} · {t(event.coverage)}</h4>
    <p className="break-all text-xs text-muted-foreground">{span(event)} · {event.purpose} · {event.snapshot_id}</p>
    {event.actual_start != null && event.actual_end != null &&
      <p className="text-xs">{t("actual")} · {span({ start: event.actual_start, end: event.actual_end })}</p>}
    {event.limitation && <p className="text-warning">{event.limitation}</p>}
    <Revision previous={event.previous} reason={event.reason} changes={event.changes} />
    {!event.records.length && event.coverage === "complete" && !event.limitation && <p>{t("empty")}</p>}
    {event.records.map(row => <article key={row.id} className="space-y-1 py-1">
      <strong>{row.title ?? [row.issuer, row.period, row.metric, row.value, row.unit].join(" ")}</strong>
      {row.summary && <p>{row.summary}</p>}
      <p className="break-all text-xs text-muted-foreground">
        {row.url ?? row.id}
        {row.first_published_at != null && row.first_published_at !== row.published_at && <> · {t("first")} {utc(row.first_published_at)}</>}
        {" · "}{t("published")} {row.published_date ?? utc(row.published_at)} · {t("available")} {utc(row.available_at)}
        {row.collected_at != null && <> · {t("collected")} {utc(row.collected_at)}</>}
      </p>
    </article>)}
  </section>);
}

function Records({ view, project, close }: { view: LinkedEvidence; project: string; close: () => void }) {
  const { t } = useTranslation("evidence");
  const { run } = view;
  return <>
    {run && <details className="break-all border-t pt-2 text-xs">
      <summary className="cursor-pointer text-sm font-medium">
        {t("run")} · {run.study_date} · {run.series_id} · r{run.revision}
      </summary>
      <dl className="my-2 grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1 font-mono">
        {(["run_id", "path_id", "freeze_id", "engine", "strategy_version", "parameters"] as const).map(key =>
          <div key={key} className="contents"><dt className="text-muted-foreground">{key}</dt>
            <dd>{key === "parameters" ? JSON.stringify(run.parameters) : run[key]}</dd>
          </div>)}
      </dl>
      {run.inputs.map((input, index) => <p key={index} className="border-t py-1">
        {input.purpose} · {span(input)} · {input.snapshot_id}<br />SHA-256 · {input.checksum}
      </p>)}
    </details>}
    {run?.observations && (["book", "funding"] as const).map(kind =>
      <details key={kind} className="border-t pt-2 text-xs">
        <summary className="cursor-pointer font-medium">{t(kind)} · {run.observations![kind].length}</summary>
        <div className="max-h-44 overflow-auto font-mono">
          {run.observations![kind].map((row, index) => <p key={index}>
            {utc(row.time)} · {"rate" in row ? row.rate : `${row.bid} / ${row.ask} ${view.instrument.quote}`}
            {" · "}{t("available")} {utc(row.available_at)}
          </p>)}
        </div>
      </details>)}
    <section className="border-t pt-2">
      <h4 className="font-medium">{t("references")} · {view.references.length}</h4>
      {view.references.map((item, index) => <p key={index} className="break-all py-1 text-xs">
        {item.filed_reference && <Link className="text-primary underline" onClick={close}
          to={`/projects/${encodeURIComponent(project)}?note=${encodeURIComponent(item.filed_reference)}`}>
          {item.filed_reference}
        </Link>} {item.run_id} · {item.purpose} · {span(item)} · {item.snapshot_id}
        {item.cutoff != null && <> · {t("cutoff")} {utc(item.cutoff)}</>}
        {item.experiment_id && item.revision && item.run_id && <>
          {" · "}{item.path_id} · {item.report_revision} {item.original_run_id}
          <Experiments project={project} initial={{ experiment_id: item.experiment_id, revision: item.revision, run_id: item.run_id }} />
        </>}
      </p>)}
    </section>
    <Disclosures events={view.events} />
  </>;
}

export function Evidence({ project, reference }: Props) {
  const { t } = useTranslation("evidence");
  const [open, setOpen] = useState(false);
  return <>
    <button type="button" className={button} onClick={() => setOpen(true)}>
      <ChartCandlestick className="size-4" aria-hidden />{t("view")}
    </button>
    {open && createPortal(<EvidenceDialog project={project} reference={reference} close={() => setOpen(false)} />, document.body)}
  </>;
}

function EvidenceDialog({ project, reference, close }: Props & { close: () => void }) {
  const { t } = useTranslation(["evidence", "translation"]);
  const panel = useRef<HTMLDivElement>(null);
  useDialogFocus(true, panel, close, { restore: true });
  const original = useRef<Selection | null>(null);
  const [choices, setChoices] = useState<Choice[]>([]);
  const [selection, setSelection] = useState<Selection>();
  const [formRevision, setFormRevision] = useState(0);
  const [view, setView] = useState<LinkedEvidence>();
  const [error, setError] = useState("");

  function select(next: Selection) {
    setError("");
    setView(undefined);
    // Reselecting the same interval must also discard unsubmitted dates and validation errors.
    setFormRevision(revision => revision + 1);
    setSelection({ ...next });
  }

  useEffect(() => {
    const abort = new AbortController();
    const query = new URLSearchParams({ filed_reference: reference });
    if (selection) for (const [key, value] of Object.entries(selection)) query.set(key, String(value));
    request<EvidenceResponse>(`/api/projects/${encodeURIComponent(project)}/evidence?${query}`, {
      signal: abort.signal, cache: "no-store",
    }).then(result => {
      if (abort.signal.aborted) return;
      if (result.status !== "linked") {
        setError([t(result.status), result.reason].filter(Boolean).join(" · "));
        return;
      }
      const { snapshot_id, start, end, cutoff } = result;
      const pin = { snapshot_id, start, end, cutoff };
      const candidate = result.choices.find(item => item.snapshot_id === snapshot_id);
      if (reference !== result.filed_reference || !candidate || candidate.instrument.id !== result.instrument.id ||
          (selection && (start !== selection.start || end !== selection.end || cutoff !== selection.cutoff ||
            snapshot_id !== selection.snapshot_id)) ||
          result.origin !== (original.current?.snapshot_id ?? snapshot_id)) {
        setError(t("wrong"));
        return;
      }
      original.current ??= pin;
      setChoices(result.choices);
      setView(result);
    }).catch(() => { if (!abort.signal.aborted) setError(t("unavailable")); });
    return () => abort.abort();
  }, [project, reference, selection, t]);

  const current = selection ?? original.current;
  return <div className="fixed inset-0 z-[80] grid grid-cols-1 grid-rows-1 place-items-center bg-scrim/40 p-2 sm:p-6">
    <div role="dialog" ref={panel} aria-modal="true" aria-label={t("view")}
      className="flex max-h-full w-full max-w-6xl flex-col overflow-hidden rounded-xl border bg-background text-foreground shadow-xl">
      <header className="flex items-center justify-between gap-3 border-b p-3">
        <h3 className="font-semibold">{t("view")} · {reference.split("@")[0]}</h3>
        <button type="button" aria-label={t("translation:projects.close")} onClick={close} className={button}>
          <X className="size-4" aria-hidden />
        </button>
      </header>
      <div className="space-y-3 overflow-y-auto overscroll-contain p-4 text-sm">
        {current && <div className="flex flex-wrap items-center gap-2">
          <select className="min-w-0 basis-full rounded-md border bg-background p-2 sm:flex-1" aria-label={t("picker")}
            value={current.snapshot_id} onChange={event => select({ ...current, snapshot_id: event.target.value })}>
            {choices.map(({ instrument: i, snapshot_id, series, in_run }) =>
              <option key={snapshot_id} value={snapshot_id}>
                {i.name} · {i.venue} · {i.product} · {i.name !== i.symbol && i.symbol + " · "}{series.interval} {series.price_type} {series.adjustment}
                {" · "}{in_run ? t("input") : t("outside")} · {snapshot_id}
              </option>)}
          </select>
          <button type="button" className={button} onClick={() => select(current)} aria-label={t("translation:projects.refresh")}>
            <RefreshCw className="size-4" aria-hidden />
          </button>
          <button type="button" className={button} onClick={() => select(original.current!)}>{t("back")}</button>
        </div>}
        {current && <WindowForm key={formRevision} current={current} select={select} />}
        {error ? <p role="alert" className="text-warning">{error}</p> : !view ? <progress /> : <>
          <p className="flex flex-wrap gap-2">
            <strong>{view.instrument.id} · {view.series.interval} · {view.series.price_type} · {view.series.adjustment}</strong>
            {!choices.find(item => item.snapshot_id === view.snapshot_id)?.in_run && <strong className="text-warning">{t("outside")}</strong>}
            {!view.run && <span>{t("noRun")}</span>}
            <ResearchDraft project={project} view={view} />
          </p>
          <div className="space-y-1 break-all text-xs text-muted-foreground">
            <p>{t("snapshot")} · {view.snapshot_id} · {t("source")} · {view.series.source} · {view.instrument.symbol}</p>
            <p>{t("coverage")} · {span(view.series)} · {view.instrument.calendar} · {view.instrument.timezone}</p>
            <p>{t("rules")} · {view.instrument.version} · {view.instrument.price_step} {view.instrument.quote}
              {" · "}{view.instrument.size_step} {view.instrument.unit}
              {view.series.price_type === "trade" && view.instrument.unit !== view.instrument.raw_unit &&
                <> · 1 {view.instrument.raw_unit} = {view.instrument.multiplier} {view.instrument.unit}</>}
              {view.series.factor && <> · {t("factor")} · {view.series.factor.version} · {view.series.factor.base_date}
                {" · "}{t("published")} {utc(view.series.factor.published_at)} · {t("effective")} {utc(view.series.factor.effective_at)}</>}
            </p>
            {view.coverage && <p>{t("count")} · {view.coverage.actual} / {view.coverage.expected} · {t("duplicates")} {view.coverage.duplicates}
              {view.coverage.closures.map((entry, index) => <span key={index}> · {t(entry.status)} {span(entry)}</span>)}
            </p>}
            {(view.series.start !== view.start || view.series.end !== view.end) &&
              <button type="button" className="text-primary underline"
                onClick={() => select({ snapshot_id: view.snapshot_id, cutoff: view.cutoff, start: view.series.start, end: view.series.end })}>
                {t("inputRange")}
              </button>}
            <Revision previous={view.previous} reason={view.reason} changes={view.changes} />
          </div>
          {view.gaps.map((gap, index) => <p key={index} className="text-warning">{t("gap")} · {span(gap)} · {gap.reason}</p>)}
          <EvidenceBars view={view} />
          <Records project={project} view={view} close={close} />
        </>}
      </div>
    </div>
  </div>;
}
