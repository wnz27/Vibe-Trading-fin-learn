import { useEffect, useRef, useState } from "react";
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
  page: Reading[];
  first: number;
  compareCursor: (index: number, candle: Reading) => void;
  selected: number;
  choose: (index: number) => void;
};

export function VelaCandles({ view, first, page, compareCursor, selected, choose }: Props) {
  const { t } = useTranslation("evidence");
  const host = useRef<HTMLDivElement>(null);
  const output = useRef<HTMLOutputElement>(null);
  const [chart, setChart] = useState<Vela>();
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let active = true;
    let instance: Vela | undefined;
    async function load() {
      const data = page.map(bar => ({
        time: bar.time, open: Number(bar.open), high: Number(bar.high),
        low: Number(bar.low), close: Number(bar.close),
        volume: bar.volume == null ? undefined : Number(bar.volume),
      }));
      // Vela takes numeric candles. Refuse values that cannot round-trip before rendering.
      const numeric = data.map(reading);
      const loss = compareBars(view.snapshot_id, page, page, page, numeric);
      if (loss) {
        const index = page.findIndex(bar => bar.time === loss.time);
        compareCursor(first + index, numeric[index]);
        setFailed(true);
        return;
      }
      const { Vela } = await import("@luxalgo/vela");
      if (!active) return;
      instance = new Vela(host.current!, {
        data, symbol: view.instrument.id, timeframe: view.series.interval, live: false, volume: view.series.price_type !== "mark",
        drawings: false, animations: false, priceStyle: "candles", visibleRange: "ALL", height: 280,
        theme: document.documentElement.classList.contains("dark") ? "dark" : "light",
      });
      await instance.ready();
      if (!active) return;
      if (!instance.market.offline || instance.market.timeframe !== view.series.interval ||
          instance.market.symbol !== view.instrument.id) throw new Error("Unexpected Vela market");
      instance.renderer.set("timezone", view.instrument.timezone);
      instance.renderer.onClick(({ time }) => {
        const index = page.findIndex(bar => bar.time === time);
        if (index >= 0) choose(first + index);
      });
      instance.renderer.onCrosshairMove(({ ohlc }) => {
        if (!ohlc || !output.current) return;
        // Update at pointer speed directly from the renderer, including missing mark volume.
        const bar = reading(ohlc);
        output.current.value = [utc(bar.time), ...fields.map(key => bar[key] ?? t("none"))].join(" · ");
        const index = page.findIndex(item => item.time === bar.time);
        if (index >= 0) compareCursor(first + index, bar);
      });
      setChart(instance);
    }
    load().catch(() => { if (active) setFailed(true); });
    return () => {
      active = false;
      instance?.destroy();
    };
  }, [view, page, first, compareCursor, choose, t]);

  useEffect(() => {
    const bar = view.bars[selected];
    chart?.renderer.setExternalCrosshair(bar.time, Number(bar.close));
  }, [chart, selected, view]);

  return <div dir="ltr">
    <p className="mb-1 break-all">Vela · {view.instrument.venue} · {view.series.interval} · {view.instrument.timezone}
      {" · "}{view.series.adjustment} · {view.instrument.quote} / {view.instrument.unit} · {view.snapshot_id}</p>
    <div ref={host} className="h-[280px]" />
    {chart && <output ref={output} aria-label="Vela" className="block p-1 font-mono">{t("hover")}</output>}
    {failed && <p role="alert" className="text-warning">Vela · {t("failure")}</p>}
  </div>;
}
