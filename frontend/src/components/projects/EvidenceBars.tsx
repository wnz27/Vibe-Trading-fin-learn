import { VelaCandles } from "./VelaCandles";
import { useCallback, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { compareBars, fields, utc, type LinkedEvidence, type Reading } from "@/lib/evidence";

const perPage = 96;
const button = "rounded-md border px-2 py-1 hover:bg-muted disabled:opacity-50";

function Prices({ reading }: { reading?: Reading }) {
  const { t } = useTranslation("evidence");
  return reading ? <>
    <td>{utc(reading.time)}</td>
    {fields.map(key => <td key={key}>{reading[key] ?? t("none")}</td>)}
  </> : <td colSpan={6} className="text-warning">{t("missing")}</td>;
}

export function EvidenceBars({ view }: { view: LinkedEvidence }) {
  const { t } = useTranslation(["evidence", "translation"]);
  const { run, bars, engine, engine_error, instrument, series } = view;
  const [selected, setSelected] = useState(0);
  const selectedRow = useRef<HTMLTableRowElement>(null);
  const [missing, setMissing] = useState(false);
  const first = Math.floor(selected / perPage) * perPage;
  const page = useMemo(() => bars.slice(first, first + perPage), [bars, first]);
  const last = first + page.length;
  const expected = view.original_engine ?? bars;
  const [difference, setDifference] = useState(() => compareBars(view.snapshot_id, expected, bars, engine));
  const compareCursor = useCallback((index: number, candle: Reading) => {
    // Check the received sequence, independent of the table's alignment by time.
    const found = compareBars(view.snapshot_id, expected.slice(index, index + 1), bars.slice(index, index + 1),
      engine.slice(index, index + 1), [candle]);
    if (found) setDifference(prior => prior && prior.time < found.time ? prior : found);
  }, [view.snapshot_id, expected, bars, engine]);
  const mismatchIndex = difference && bars.findIndex(row => row.time === difference.time);
  const byTime = useMemo(() => new Map(engine.map(row => [row.time, row])), [engine]);
  const local = new Intl.DateTimeFormat("sv-SE", {
    timeZone: instrument.timezone, dateStyle: "short", timeStyle: "medium",
  });
  useLayoutEffect(() => {
    const row = selectedRow.current;
    const box = row?.closest("table")?.parentElement;
    if (!row || !box) return;
    const top = row.offsetTop - box.scrollTop;
    if (top < 60 || top + row.offsetHeight > box.clientHeight) box.scrollTop = row.offsetTop - box.clientHeight / 2;
  }, [selected]);

  function locate(time: number) {
    // P1 books events at the close, including the next day's midnight.
    const index = bars.findIndex(bar => bar.time < time && time <= bar.close_time);
    setMissing(index < 0);
    if (index >= 0) setSelected(index);
  }

  return <section className="space-y-2 text-xs" data-snapshot={view.snapshot_id} data-instrument={instrument.id}
    data-unit={instrument.unit} data-interval={series.interval} data-price-type={series.price_type} data-adjustment={series.adjustment}>
    {!!run?.fills.length && <div className="flex flex-wrap items-center gap-2">
      <b>{t("fill")}</b>
      {run.fills.map(fill => <button type="button" className={button} key={fill.sequence} onClick={() => locate(fill.time)}>
        #{fill.sequence} · {utc(fill.time)} · {fill.price} {instrument.quote} · {fill.before} → {fill.after} {instrument.unit}
      </button>)}
    </div>}
    {!!run?.positions.length && <details>
      <summary className="cursor-pointer font-medium">{t("position")} · {run.positions.length}</summary>
      <div className="mt-1 flex max-h-32 flex-wrap gap-1 overflow-auto">
        {run.positions.map(position => <button type="button" key={position.time} className={button} onClick={() => locate(position.time)}>
          {utc(position.time)} · {position.quantity} {instrument.unit}
        </button>)}
      </div>
    </details>}
    {missing && <p className="text-warning">{t("missing")}</p>}
    {engine_error && <p role="alert" className="text-warning">v2 · {engine_error}</p>}
    {difference && <p role="alert" className="break-all text-warning">
      {t("shift")} · {difference.snapshot} · {utc(difference.time)} · {difference.field}
      {view.original_engine && <> · {t("receipt")} {difference.expected ?? "—"}</>}
      {" · "}Vibe {difference.vibe ?? "—"} · v2 {difference.engine ?? "—"} · Vela {difference.vela ?? "—"}
      {mismatchIndex != null && mismatchIndex >= 0 &&
        <button type="button" className="ms-2 underline" onClick={() => setSelected(mismatchIndex)}>{t("locate")}</button>}
    </p>}
    {!bars.length ? <p>{t("noBars")}</p> : <>
      <div className="flex flex-wrap items-center gap-2">
        <strong className="me-auto">{t("page")} · {first + 1}–{last} / {bars.length} · v2 {engine.length}</strong>
        <button className={button} disabled={!first} onClick={() => setSelected(first - perPage)}>{t("translation:reports.previous")}</button>
        <button className={button} disabled={last >= bars.length} onClick={() => setSelected(last)}>{t("translation:reports.next")}</button>
      </div>
      <VelaCandles key={first} view={view} first={first} page={page} compareCursor={compareCursor} selected={selected} choose={setSelected} />
      <div className="relative max-h-64 overflow-auto rounded border" dir="ltr">
        <table className="w-full whitespace-nowrap text-end font-mono tabular-nums [&_td]:p-1.5 [&_th]:p-1.5">
          <thead className="sticky top-0 bg-muted text-muted-foreground">
            <tr>{["Vibe", "v2"].map(label => <th key={label} colSpan={6} className="border-e">
              {label} · {instrument.quote} · {instrument.unit}
            </th>)}<th>{t("raw")} · {instrument.raw_unit}</th><th>{t("date")}</th>
              <th>{instrument.timezone}</th><th>{t("closeTime")}</th><th>{t("published")}</th><th>{t("available")}</th></tr>
            <tr>{["Vibe", "v2"].flatMap(label => [t("openTime"), "O", "H", "L", "C", "V"].map(key =>
              <th key={label + key}>{key}</th>))}</tr>
          </thead>
          <tbody>{page.map((bar, i) => <tr key={i} aria-selected={first + i === selected}
            ref={first + i === selected ? selectedRow : undefined} tabIndex={0}
            className="cursor-pointer border-t hover:bg-muted/60 aria-selected:bg-primary/10" onClick={() => setSelected(first + i)}
            onKeyDown={event => { if (event.key === "Enter") setSelected(first + i); }}>
            <Prices reading={bar} /><Prices reading={byTime.get(bar.time)} />
            <td>{bar.raw_volume ?? t("none")}</td><td>{bar.trade_date}</td>
            <td>{local.format(bar.time)}</td><td>{utc(bar.close_time)}</td><td>{utc(bar.published_at)}</td><td>{utc(bar.available_at)}
              {bar.available_at > bar.close_time && <strong className="text-warning"> · {t("extra")}</strong>}
            </td>
          </tr>)}</tbody>
        </table>
      </div>
    </>}
  </section>;
}
