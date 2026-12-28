import { useState } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import { span, utc } from "@/lib/evidence";
import type { Arm, Base, Check, Detail, Row, Stage } from "@/lib/validations";
import { ValidationReplay, type Target } from "./ValidationReplay";
import "@/i18n/experiments";

const table = "w-full text-start text-xs tabular-nums [&_td]:p-1.5 [&_th]:p-1.5 [&_th]:text-start [&_td]:break-all";
const link = "text-primary underline";
function Checks({ items }: { items: Check[] }) {
  const { t } = useTranslation("validations");
  if (!items.length) return null;
  return <div className="overflow-x-auto">
    <table className={table}>
      <thead className="bg-muted"><tr>
        <th>{t("metric")}</th><th>{t("threshold")}</th><th>{t("actual")}</th><th>{t("delta")}</th><th>{t("decision")}</th>
      </tr></thead>
      <tbody>{items.map((item, i) => <tr className="border-t" key={i}>
        <th className="font-normal">{item.metric} · {item.unit} · {t(item.required ? "required" : "observation")}</th>
        <td>{item.operator} {item.threshold}</td><td>{item.value ?? "—"}{item.total != null && " / " + item.total}</td>
        <td>{item.delta ?? "—"}</td>
        <td className={item.status === "pass" ? "" : "text-warning"}>
          {t(item.status)} {item.reason}
          {item.total != null && <> · {t("unknown")} {item.unknown} · {t("worst")} {item.worst_window ?? "—"}</>}
        </td>
      </tr>)}</tbody>
    </table>
  </div>;
}

const entries = ["submitted", "filled_orders", "unfilled", "fill_rate", "planned", "quantity", "completion", "notional",
  "fees", "fee_per_10000"] as const;
const whole = ["opening", "closing", "return_pct", "max_drawdown_pct", "closed", "open", "mark", "position", "floating",
  "pending", "exit_pending", "candidates", ...entries] as const;

function Metrics({ a, b, paired }: { a: Arm; b: Arm; paired?: boolean }) {
  const { t } = useTranslation("validations");
  const { t: exp } = useTranslation("experiments");
  return <table className={table}>
    <caption className="py-1 text-start font-medium">{t(paired ? "paired" : "whole")}</caption>
    <thead className="bg-muted"><tr><th>{t("metric")}</th><th>A</th><th>B</th></tr></thead>
    <tbody>{(paired ? entries : whole).map(key => <tr className="border-t" key={key}>
      <th className="font-normal">{key === "max_drawdown_pct" ? t("drawdown") : exp(key, { defaultValue: t(key, { defaultValue: key }) })}</th>
      {[a, b].map(arm => {
        const value = paired ? arm.paired[key as typeof entries[number]] : arm[key];
        const suffix = key === "fill_rate" || key === "completion" ? "%" : "";
        return <td key={arm.path_id}>{value == null ? exp(value === null ? "noSample" : "gap") : value + suffix}</td>;
      })}
    </tr>)}</tbody>
  </table>;
}

type Inspect = (target: Target) => void;

function Excursions({ side, arm, open, end }: { side: "A" | "B"; arm: Arm; open: Inspect; end: number }) {
  const { t } = useTranslation("validations");
  const [selected, select] = useState(arm.deepest?.trough_time);
  const drawdown = arm.drawdowns.find(item => item.trough_time === selected);
  return <section className="min-w-0 space-y-2 break-all">
    <h5 className="font-semibold">{side} · {arm.path_id}</h5>
    <button className={link} onClick={() => open({ side, time: end })}>Vela · {side} · {t("events")}</button>
    {drawdown && <>
      <label className="block">{t("drawdowns")} · {arm.drawdowns.length}
        <select className="mt-1 block w-full rounded-md border bg-background p-1" value={selected}
          onChange={event => select(Number(event.target.value))}>
          {arm.drawdowns.map(item => <option key={item.trough_time} value={item.trough_time}>
            {item.trough_time === arm.deepest?.trough_time && t("deepest") + " · "}
            {item.trough_time === arm.slowest?.trough_time && t("slowest") + " · "}
            {utc(item.trough_time)} · {item.depth_pct}%
          </option>)}
        </select>
      </label>
      <p>{t("peak")} {drawdown.peak} → {t("trough")} {drawdown.trough} USDT</p>
      {([["peak", drawdown.peak_time], ["trough", drawdown.trough_time], ["recovered", drawdown.recovery_time]] as const)
        .map(([key, time]) => time == null ? <p key={key}>{t("unresolved")}</p> :
          <button key={key} className={link + " block"} aria-label={"Vela · " + side + " · " + t(key)}
            data-point={key} data-arm={side} data-time={time} onClick={() => open({ side, time, drawdown })}>
            Vela · {t(key)} · {utc(time)}
          </button>)}
      <p>{t("fromPeak")} {drawdown.minutes} {t("minutes")} · {t("fromTrough")} {drawdown.from_trough_minutes} {t("minutes")}</p>
    </>}
  </section>;
}

function Measures({ row, open }: { row: Row; open: Inspect }) {
  const { t } = useTranslation("validations");
  if (!row.A || !row.B) return <p className="text-warning">{row.reason}</p>;
  return <>
    <Checks items={row.checks} />
    <p>{t("pairs")} {row.pairs} · {t("cash")} {row.cash_pct}% · A − B {row.excess_pp} pp</p>
    {row.signals_delta != null && <p className="break-all">{t("change")} · {t("decline")} {row.drop_pp} pp
      {" · "}{t("extra")} {row.drawdown_increase_pp} pp · Δ {t("experiments:candidates", { defaultValue: "Δ" })} {row.signals_delta}
      {" · "}Δ {t("pairs")} {row.pairs_delta} · Δ {t("closed")} {row.closed_delta}</p>}
    <div className="grid gap-4 sm:grid-cols-2">
      <Excursions side="A" arm={row.A} open={open} end={row.end} />
      <Excursions side="B" arm={row.B} open={open} end={row.end} />
    </div>
    <div className="grid items-start gap-3 sm:grid-cols-2">
      <Metrics a={row.A} b={row.B} />
      <div><Metrics a={row.A} b={row.B} paired />
        {row.excluded.map(item => <p key={item.signal_id} className="break-all">{item.signal_id} · {item.reasons.join(" · ")}</p>)}
      </div>
    </div>
  </>;
}

function Portfolio({ item }: { item: Stage["portfolio"] }) {
  const { t } = useTranslation("validations");
  const worst = item.worst_day;
  return <section className="space-y-1 break-all border-t pt-2 text-xs">
    <h4 className="font-medium">{t("portfolio")}</h4>
    <p>Pearson · {item.correlation ?? item.reason} · {t("common")} {item.common_days} · {t("losses")} {item.loss_days}</p>
    {!!item.missing_days.length && <p>{t("missing")} · {item.missing_days.join(", ")}</p>}
    {worst && <p>{t("worstDay")} · {worst.date} · BTC {worst.BTC} / ETH {worst.ETH} USDT</p>}
    {!!item.days.length && <details>
      <summary className="cursor-pointer">{t("weight")} · UTC</summary>
      <div className="max-h-48 overflow-y-auto">
        {item.days.map(day => <div className="grid grid-cols-[auto_1fr_1fr] gap-3 border-t py-1" key={day.date}>
          <p>{day.date}</p>
          {(["BTC", "ETH"] as const).map(base => <p key={base}>
            {base} · {day[base].pnl} USDT · {day[base].return_pct}% · {day[base].weight_pct == null ? t("na") : day[base].weight_pct + "%"}
          </p>)}
        </div>)}
      </div>
    </details>}
  </section>;
}

function ScenarioRow({ row, expanded, toggle, inspect }: {
  row: Row; expanded: boolean; toggle: () => void; inspect: Inspect;
}) {
  const { t } = useTranslation("validations");
  return <div className="space-y-2 border-t text-xs">
    <button className="grid w-full gap-1 break-all py-2 text-start hover:bg-muted sm:grid-cols-[2fr_2fr_1fr]"
      aria-expanded={expanded} onClick={toggle}
      data-window={row.window} data-scenario={row.scenario}>
      <b className={link}>{row.base} · {row.window} · {t(row.scenario, { defaultValue: row.scenario })}</b>
      <span>{span(row)} {row.regime && t(row.regime)}</span>
      <strong className={row.verdict === "pass" ? "" : "text-warning"}>{t(row.verdict)}</strong>
    </button>
    {expanded && <Measures row={row} open={inspect} />}
  </div>;
}

function decision(verdict: Row["verdict"], final: boolean) {
  if (verdict === "fail") return "rejected";
  return final && verdict === "pass" ? "retained" : verdict;
}

export function ValidationResults({ stage, final, url, detail }: { stage: Stage; final?: boolean; url: string; detail: Detail }) {
  const { t } = useTranslation("validations");
  const phase = final ? "final" : "rolling";
  const [active, show] = useState<Row>();
  const [target, inspect] = useState<Target>();
  return <section className="space-y-3 border-t pt-3" data-stage={phase}>
    <h3 className="font-semibold">{t(final ? "holdout" : "rolling")}</h3>
    {(Object.keys(stage.verdicts) as Base[]).map(base => {
      const verdict = stage.verdicts[base];
      const result = decision(verdict, !!final);
      return <section data-base={base} data-verdict={verdict} key={base}>
        <h4 className="mb-1 font-medium">{base} · {t(result)}</h4>
        <Checks items={stage.checks[base]} />
        {stage.rows.filter(row => row.base === base).map(row =>
          <ScenarioRow key={row.window + "/" + row.scenario} row={row} expanded={active === row}
            toggle={() => show(active === row ? undefined : row)} inspect={inspect} />)}
      </section>;
    })}
    <Portfolio item={stage.portfolio} />
    {target && active && createPortal(<ValidationReplay target={target} row={active} revision={detail.revision} url={url}
      freeze={detail.fingerprint} run={detail.stages?.[phase]?.run_id}
      close={() => inspect(undefined)} />, document.body)}
  </section>;
}
