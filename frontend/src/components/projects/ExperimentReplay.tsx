import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useDialogFocus } from "@/components/command/useDialogFocus";
import { request } from "@/lib/api";
import { compareBars, utc, type ChartView, type Period, type Reading } from "@/lib/evidence";
import type { Anomaly, EventRow, Path } from "@/lib/experiments";
import { VelaCandles } from "./VelaCandles";

const button = "rounded-md border px-2 py-1.5 text-sm hover:bg-muted disabled:opacity-50";
export type Target = { arm?: string; time?: number; sequence?: number; signal?: string; anomaly?: Anomaly };
type TradeInput = Period & { snapshot_id: string; checksum: string };
type Props = {
  base: string; instrument: string; paths: Path[]; url: string; target: Target;
  input?: TradeInput; close: () => void; saveNote: (body: object) => Promise<boolean>;
};
type Step = { path: Path; event: EventRow };

export function Candle({ view, time }: { view: ChartView; time: number }) {
  const { t } = useTranslation("experiments");
  const [mismatch, setMismatch] = useState(false);
  const [selection, select] = useState<number>();
  // Open orders and quotes can occur inside a bar. Display only the last completed minute.
  const end = time - time % 60_000;
  const last = view.bars.findIndex(row => row.close_time === end && row.time === end - 60_000);
  const first = Math.max(0, last - 95);
  const page = useMemo(() => view.bars.slice(first, last + 1), [view, first, last]);
  const verify = useCallback((index: number, candle: Reading) => {
    const bar = [view.bars[index]];
    if (compareBars(view.snapshot_id, bar, bar, bar, [candle])) setMismatch(true);
  }, [view]);
  if (last < 0 || mismatch || page.some(row => row.close_time > time || row.available_at > time)) {
    return <p role="alert" className="text-warning">{t("gap")} · {utc(end)}</p>;
  }
  return <section className="space-y-1 break-all text-xs" data-snapshot={view.snapshot_id}>
    <p>{t("lastClosed")} · {utc(end)}</p>
    <VelaCandles view={view} page={page} first={first} compareCursor={verify} choose={select}
      selection={{ index: selection ?? last, missing: false }} />
  </section>;
}

export function Label({ event }: { event: EventRow }) {
  const { sequence, time, kind, signal_id, before, after, ...fields } = event;
  return <>
    {Object.entries(fields).map(([key, value]) =>
      <span className="me-2 inline-block" key={key}>{key} {value}</span>)}
    {before != null && <strong>{before} → {after}</strong>}
    {signal_id && <span className="block text-muted-foreground">{signal_id}</span>}
  </>;
}

function Note({ step, save }: { step: Step; save: Props["saveNote"] }) {
  const { t } = useTranslation("experiments");
  const [state, setState] = useState<"saving" | "saved" | "failure">();
  return <form className="flex flex-wrap items-center gap-2" onSubmit={async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const text = String(new FormData(form).get("text")).trim();
    if (!text) return;
    setState("saving");
    const saved = await save({ path_id: step.path.path_id, sequence: step.event.sequence, text });
    setState(saved ? "saved" : "failure");
    if (saved) form.reset();
  }}>
    <label className="min-w-0 basis-60 text-xs">{step.path.path_id} #{step.event.sequence}</label>
    <input name="text" className="min-w-0 flex-1 rounded-md border bg-background p-2" required maxLength={500}
      aria-label={t("note")} placeholder={t("note")} />
    <button className={button} disabled={state === "saving"}>{t("saveNote")}</button>
    {state && state !== "saving" && <p role="status">{t(state)}</p>}
  </form>;
}

function locateStep(steps: Step[], target: Target, signal?: string) {
  return steps.findIndex(({ path, event }) => path.arm === target.arm && event.sequence === target.sequence &&
    event.time === target.time && (!signal || event.signal_id === signal));
}

function useCursor(first: number, steps: Step[]) {
  const [cursor, select] = useState(first);
  const [playing, play] = useState(false);
  const step = steps[cursor];
  const last = cursor === steps.length - 1;
  function jump(index: number) {
    play(false);
    select(index);
  }
  useEffect(() => {
    if (!playing || last) return;
    const timer = window.setTimeout(() => select(cursor + 1), 900);
    return () => window.clearTimeout(timer);
  }, [playing, cursor, last]);
  return { cursor, step, last, jump, playing, play };
}

function ArmEvents({ steps, cursor, jump }: { steps: Step[]; cursor: number; jump: (index: number) => void }) {
  const { t } = useTranslation("experiments");
  return <div className="grid gap-2 sm:grid-cols-2">
    {(["A", "B"] as const).map(arm => <section key={arm} className="min-w-0">
      <h4 className="mb-1 font-medium">{arm} · {t(arm === "A" ? "left" : "right")}</h4>
      <div className="max-h-48 overflow-auto rounded-md border">
        {steps.slice(0, cursor + 1).map((entry, index) => ({ ...entry, index })).reverse()
          .filter(item => item.path.arm === arm).map(({ event, index }) =>
            <button key={event.sequence} className="block w-full break-all border-b p-2 text-start font-mono text-xs hover:bg-muted aria-[current=step]:bg-primary/10"
              aria-current={cursor === index ? "step" : undefined} data-arm={arm} data-sequence={event.sequence}
              data-time={event.time} data-kind={event.kind} onClick={() => jump(index)}>
              <strong className="block">{arm} #{event.sequence} · {utc(event.time)} · {event.kind}</strong>
              <Label event={event} />
            </button>)}
      </div>
    </section>)}
  </div>;
}

function Navigation({ state, first, signal, anomaly }: {
  state: ReturnType<typeof useCursor>; first: number; signal: number; anomaly: number;
}) {
  const { t } = useTranslation("experiments");
  const { cursor, step, last, jump, playing, play } = state;
  return <nav className="flex flex-wrap items-center gap-2">
    <button className={button} disabled={cursor === 0} onClick={() => jump(cursor - 1)}>{t("previous")}</button>
    <button className={button} disabled={last} onClick={() => play(!playing)}>{t(playing && !last ? "pause" : "play")}</button>
    <button className={button} disabled={last} onClick={() => jump(cursor + 1)}>{t("next")}</button>
    {signal >= 0 && <button className={button} onClick={() => jump(signal)}>{t("signal")}</button>}
    {anomaly >= 0 && <>
      <button className={button} onClick={() => jump(first)}>{t("difference")}</button>
      <button className={button} onClick={() => jump(anomaly)}>{t("jump")}</button>
    </>}
    <span className="ms-auto font-mono text-xs">{utc(step.event.time)}</span>
  </nav>;
}

function Timeline({ steps, target, view, saveNote }: { steps: Step[]; target: Target; view: ChartView; saveNote: Props["saveNote"] }) {
  const { t } = useTranslation("experiments");
  const signal = steps.findIndex(({ event }) => event.kind === "signal" && event.signal_id === target.signal);
  const first = target.arm ? locateStep(steps, target, target.signal) : signal;
  const anomaly = target.anomaly ? locateStep(steps, target.anomaly, target.signal) : -1;
  const state = useCursor(first, steps);
  const { cursor, step, last, jump, playing } = state;
  if (!step || target.anomaly && anomaly < 0) return <p role="alert">{t("gap")}</p>;

  return <>
    <Navigation state={state} first={first} signal={signal} anomaly={anomaly} />
    <Candle key={Math.floor(step.event.time / 60_000)} view={view} time={step.event.time} />
    <ArmEvents steps={steps} cursor={cursor} jump={jump} />
    {!playing || last ? <Note key={`note-${cursor}`} step={step} save={saveNote} /> : null}
  </>;
}

function sameWindow(a: Period, b: Period) {
  return a.start === b.start && a.end === b.end;
}

function matchesChart(result: ChartView, input: TradeInput, instrument: string) {
  return result.snapshot_id === input.snapshot_id && result.instrument.id === instrument &&
    sameWindow(result.series, input) &&
    result.series.interval === "1m" && result.series.price_type === "trade" && !result.gaps.length;
}

function useChart(url: string, instrument: string, input?: TradeInput) {
  const [view, setView] = useState<ChartView | null>();
  useEffect(() => {
    if (!input) return;
    const abort = new AbortController();
    request<ChartView>(url, { signal: abort.signal, cache: "no-store" }).then(result => {
      if (!abort.signal.aborted) setView(matchesChart(result, input, instrument) ? result : null);
    }).catch(() => { if (!abort.signal.aborted) setView(null); });
    return () => abort.abort();
  }, [input, instrument, url]);
  return view;
}

function matchesTrade(path: Path, instrument: string, input: TradeInput) {
  return path && path.instrument === instrument && sameWindow(path, input) && path.received.trade === input.checksum;
}

function matchesPaths(paths: Path[], instrument: string, input: TradeInput) {
  const freeze = paths[0]?.freeze_id;
  if (!freeze || paths.length !== 2) return false;
  return paths.every((path, index) => matchesTrade(path, instrument, input) &&
    path.freeze_id === freeze && path.arm === (index ? "B" : "A"));
}

export function ExperimentReplay({ base, paths, instrument, input, target, url, close, saveNote }: Props) {
  const { t } = useTranslation("experiments");
  const panel = useRef<HTMLDivElement>(null);
  useDialogFocus(true, panel, close, { restore: true });
  const valid = input && matchesPaths(paths, instrument, input);
  const view = useChart(url, instrument, valid ? input : undefined);
  const steps = useMemo(() => valid ? paths.flatMap(path => path.events.map(event => ({ path, event })))
    .sort((a, b) => a.event.time - b.event.time || a.event.sequence - b.event.sequence) : [], [paths, valid]);

  return <div className="fixed inset-0 z-[100] grid grid-cols-1 grid-rows-1 place-items-center bg-scrim/40 p-2 sm:p-6">
    <div role="dialog" ref={panel} aria-modal="true" aria-label={"Vela · " + base} data-replay={base}
      className="max-h-full w-full max-w-5xl space-y-3 overflow-y-auto overscroll-contain rounded-xl border bg-background p-4 text-sm text-foreground shadow-xl">
      <header className="flex items-center justify-between gap-2">
        <h3 className="font-semibold">Vela · {instrument} · UTC</h3>
        <button className={button} onClick={close}>{t("back")}</button>
      </header>
      {!valid || view === null ? <p role="alert" className="text-warning">{t("gap")}</p> : view ?
        <Timeline view={view} target={target} steps={steps} saveNote={saveNote} /> : <progress />}
    </div>
  </div>;
}
