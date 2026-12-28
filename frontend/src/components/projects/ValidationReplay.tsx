import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useDialogFocus } from "@/components/command/useDialogFocus";
import { request } from "@/lib/api";
import { utc, type ChartView, type Period } from "@/lib/evidence";
import type { Path } from "@/lib/experiments";
import type { Drawdown, Row } from "@/lib/validations";
import { Candle, Label } from "./ExperimentReplay";

export type Target = { side: "A" | "B"; time: number; drawdown?: Drawdown };
type Replay = { view: ChartView; input: Period & { snapshot_id: string; checksum: string }; paths: Path[] };
type Props = { url: string; freeze: string; run?: string; revision: number; row: Row; target: Target; close: () => void };
const button = "rounded-md border px-2 py-1 text-sm hover:bg-muted aria-pressed:bg-primary/10";

function samePeriod(row: Row, part: Period) {
  return row.start === part.start && row.end === part.end;
}

function matchesChart({ view, input }: Replay, row: Row, instrument: string) {
  return view.instrument.id === instrument && view.snapshot_id === input.snapshot_id && !view.gaps.length &&
    view.series.interval === "1m" && view.series.price_type === "trade" && samePeriod(row, view.series) && samePeriod(row, input);
}

function matchesPath(path: Path, side: "A" | "B", row: Row, freeze: string, run: string, checksum: string) {
  return path.arm === side && path.path_id === row[side]?.path_id && path.freeze_id === freeze &&
    path.run_id === run && path.instrument === row.base + "-USDT-SWAP.OKX" &&
    path.received.trade === checksum && samePeriod(row, path);
}

function matches(replay: Replay, row: Row, freeze: string, run?: string) {
  const instrument = row.base + "-USDT-SWAP.OKX";
  const { paths, input } = replay;
  if (!run || paths.length !== 2 || !matchesChart(replay, row, instrument)) return false;
  return paths.every((path, i) => matchesPath(path, i === 0 ? "A" : "B", row, freeze, run, input.checksum));
}

function Navigation({ target, time, select }: { target: Target; time: number; select: (cursor: { time: number }) => void }) {
  const { t } = useTranslation("validations");
  const point = target.drawdown;
  return <nav className="flex flex-wrap items-center gap-2">
    {point && ([["peak", point.peak_time], ["trough", point.trough_time], ["recovered", point.recovery_time]] as const)
      .map(([key, at]) => at != null && <button className={button} key={key} aria-pressed={time === at}
        onClick={() => select({ time: at })}>{target.side} · {t(key)}</button>)}
    <span className="ms-auto font-mono text-xs">{utc(time)}</span>
  </nav>;
}

function Timeline({ replay, target, row }: { replay: Replay; target: Target; row: Row }) {
  const { t } = useTranslation("validations");
  const { t: exp } = useTranslation("experiments");
  const [cursor, select] = useState<{ time: number; side?: string; sequence?: number }>(target);
  const { time } = cursor;
  const minute = time - time % 60_000;
  return <>
    <Navigation target={target} time={time} select={select} />
    {minute > row.start && <Candle key={minute} view={replay.view} time={time} />}
    <input type="range" aria-label={exp("minutes")} className="w-full" min={row.start} max={row.end}
      value={minute} step={60_000} onChange={event => select({ time: Number(event.target.value) })} />
    <div className="grid gap-3 sm:grid-cols-2">
      {replay.paths.map(path => {
        const value = path.minutes[(minute - row.start) / 60_000 - 1];
        return <section key={path.arm} className="min-w-0 space-y-1 break-all text-xs">
          <h4 className="font-medium">{path.arm} · {path.path_id} · {path.run_id}</h4>
          {minute === row.start ? <p>{exp("opening")} {row[path.arm]?.opening} USDT</p> :
            value?.time === minute ? <p>{exp("wealth")} {value.wealth} USDT · {exp("mark")} {value.mark}
              {" · "}{exp("position")} {value.position} · {exp("floating")} {value.floating}</p> : <p role="alert">{t("gap")}</p>}
          <div className="max-h-52 overflow-auto rounded-md border">
            {path.events.map(event => <button key={event.sequence}
              className="block w-full border-b p-2 text-start font-mono hover:bg-muted aria-[current=step]:bg-primary/10"
              data-arm={path.arm} data-time={event.time} data-sequence={event.sequence}
              aria-current={cursor.side === path.arm && cursor.sequence === event.sequence ? "step" : undefined}
              onClick={() => select({ time: event.time, side: path.arm, sequence: event.sequence })}>
              <strong className="block">{path.arm} #{event.sequence} · {utc(event.time)} · {event.kind}</strong>
              <Label event={event} />
            </button>)}
          </div>
        </section>;
      })}
    </div>
  </>;
}

export function ValidationReplay({ url, revision, row, target, close, freeze, run }: Props) {
  const { t } = useTranslation("experiments");
  const panel = useRef<HTMLDivElement>(null);
  useDialogFocus(true, panel, close, { restore: true });
  const [replay, setReplay] = useState<Replay | null>();
  useEffect(() => {
    const abort = new AbortController();
    const query = new URLSearchParams({ revision: String(revision), window: row.window, scenario: row.scenario, base: row.base });
    request<Replay>(url + "/replay?" + query, { signal: abort.signal, cache: "no-store" })
      .then(result => { if (!abort.signal.aborted) setReplay(matches(result, row, freeze, run) ? result : null); })
      .catch(() => { if (!abort.signal.aborted) setReplay(null); });
    return () => abort.abort();
  }, [url, revision, row, freeze, run]);

  return <div className="fixed inset-0 z-[100] grid grid-cols-1 grid-rows-1 place-items-center bg-scrim/40 p-2 sm:p-6">
    <div role="dialog" ref={panel} aria-modal="true" aria-label={"Vela · " + row.base}
      className="max-h-full w-full max-w-5xl space-y-3 overflow-y-auto overscroll-contain rounded-xl border bg-background p-4 text-sm text-foreground shadow-xl">
      <header className="flex items-center justify-between gap-2">
        <h3 className="min-w-0 break-all font-semibold">Vela · {row.base} · {row.window} · {row.scenario} · UTC</h3>
        <button className={button + " shrink-0"} onClick={close}>{t("back")}</button>
      </header>
      {replay === null ? <p role="alert" className="text-warning">{t("gap")}</p> :
        replay ? <Timeline target={target} replay={replay} row={row} /> : <progress />}
    </div>
  </div>;
}
