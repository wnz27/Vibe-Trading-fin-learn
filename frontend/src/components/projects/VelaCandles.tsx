import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { OHLCV, Vela } from "@luxalgo/vela";
import { compareBars, fields, utc, type LinkedEvidence, type Reading } from "@/lib/evidence";

const decimal = new Intl.NumberFormat("en-US", { useGrouping: false, maximumSignificantDigits: 21 });

function reading(bar: OHLCV): Reading {
  return {
    time: bar.time, open: decimal.format(bar.open), high: decimal.format(bar.high),
    low: decimal.format(bar.low), close: decimal.format(bar.close),
    volume: bar.volume == null ? null : decimal.format(bar.volume),
  };
}

type Props = {
  view: LinkedEvidence;
  page: LinkedEvidence["bars"];
  first: number;
  compareCursor: (index: number, candle: Reading) => void;
  selection: { index: number; missing: boolean };
  choose: (index: number) => void;
};

function numericCandles({ view, page, first, compareCursor }: Props) {
  const data = page.map(bar => ({
    time: bar.time, open: Number(bar.open), high: Number(bar.high),
    low: Number(bar.low), close: Number(bar.close),
    volume: bar.volume == null ? undefined : Number(bar.volume),
  }));
  // Refuse values that cannot round-trip before rendering.
  const numeric = data.map(reading);
  const loss = compareBars(view.snapshot_id, page, page, page, numeric);
  if (loss) {
    const index = page.findIndex(bar => bar.time === loss.time);
    compareCursor(first + index, numeric[index]);
    throw new Error("Vela precision loss");
  }
  return data;
}

function bindChart(chart: Vela, { view, first, page, choose }: Props, show: (bar: OHLCV | null) => void) {
  if (!chart.market.offline || chart.market.timeframe !== view.series.interval ||
      chart.market.symbol !== view.instrument.id) throw new Error("Unexpected Vela market");
  chart.renderer.set({ timezone: view.instrument.timezone, indicatorValues: false });
  chart.renderer.onClick(({ time }) => {
    const index = page.findIndex(bar => bar.time === time);
    if (index >= 0) choose(first + index);
  });
  chart.renderer.onCrosshairMove(({ ohlc }) => show(ohlc));
}

function useReadout({ page, first, compareCursor }: Props) {
  const { t } = useTranslation("evidence");
  const output = useRef<HTMLOutputElement>(null);
  const show = useCallback((bar: OHLCV | null, empty = t("hover")) => {
    if (!output.current) return;
    const index = page.findIndex(item => item.time === bar?.time);
    if (!bar || index < 0) {
      output.current.value = empty;
      return;
    }
    const candle = reading(bar);
    output.current.value = [utc(candle.time), ...fields.map(key => candle[key] ?? t("none"))].join(" · ");
    compareCursor(first + index, candle);
  }, [page, compareCursor, first, t]);
  return { output, show };
}

function useChart(props: Props, show: (bar: OHLCV | null) => void) {
  const { view, page, first, compareCursor, choose } = props;
  const host = useRef<HTMLDivElement>(null);
  const [chart, setChart] = useState<Vela>();
  const [frame, setFrame] = useState<readonly OHLCV[]>();
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let active = true;
    let instance: Vela | undefined;
    async function load() {
      const { evidenceChart } = await import("./evidenceChart");
      if (!active || !host.current) return;
      instance = evidenceChart(host.current, view, numericCandles(props), setFrame);
      await instance.ready();
      if (!active) return;
      bindChart(instance, props, show);
      setChart(instance);
    }
    load().catch(() => { if (active) setFailed(true); });
    return () => {
      active = false;
      instance?.destroy();
    };
  }, [view, page, first, compareCursor, choose, show]);
  return { host, chart, frame, failed };
}

export function VelaCandles(props: Props) {
  const { view, selection } = props;
  const { t } = useTranslation("evidence");
  const { output, show } = useReadout(props);
  const { host, chart, frame, failed } = useChart(props, show);

  useLayoutEffect(() => {
    if (!chart || !frame) return;
    const time = selection.missing ? null : view.bars[selection.index].time;
    const bar = frame.find(item => item.time === time) ?? null;
    if (bar) chart.renderer.setExternalCrosshair(bar.time, bar.close);
    else chart.renderer.setExternalCrosshair(null);
    show(bar, t("missing"));
  }, [chart, frame, selection, view, show, t]);

  return <div dir="ltr">
    <p className="mb-1 break-all">Vela · {view.instrument.venue} · {view.series.interval} · {view.instrument.timezone}
      {" · "}{view.series.adjustment} · {view.instrument.quote} / {view.instrument.unit} · {view.snapshot_id}</p>
    <div ref={host} className="h-[280px]" />
    {chart && frame && <output ref={output} aria-label="Vela" className="block p-1 font-mono">{t("hover")}</output>}
    {failed && <p role="alert" className="text-warning">Vela · {t("failure")}</p>}
  </div>;
}
