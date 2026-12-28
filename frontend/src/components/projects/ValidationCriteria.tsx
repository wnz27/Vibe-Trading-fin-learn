import { useState } from "react";
import { useTranslation } from "react-i18next";
import { span, utc } from "@/lib/evidence";
import type { Choice, Criteria, Detail } from "@/lib/validations";

const field = "mt-1 block w-full rounded-md border bg-background p-2 text-sm disabled:bg-muted";
const group = "grid gap-3 sm:grid-cols-2 lg:grid-cols-3";
const counts = ["min_pairs", "min_closed", "final_min_pairs", "final_min_closed", "min_common_days", "observation_days",
  "cutoff_minutes", "passing_windows", "scenario_windows", "recovery_minutes"];
const regimes = ["up", "down", "flat"] as const;

function revision(data: FormData) {
  const criteria: Record<string, unknown> = Object.fromEntries(Array.from(data).filter(([key]) =>
    !["reason", "windows", "holdout", ...regimes].includes(key)).map(([key, value]) =>
    [key, counts.includes(key) ? Number(value) : String(value).trim()]));
  criteria.regimes = Object.fromEntries(regimes.map(key => [key, Number(data.get(key))]));
  criteria.recovery_required = data.has("recovery_required");
  return { criteria, windows: data.getAll("windows"), holdout: data.get("holdout"), reason: data.get("reason") };
}

function WindowTimes({ start, criteria }: { start: number; criteria: Partial<Criteria> }) {
  const { t } = useTranslation("validations");
  if (!criteria.observation_days || !criteria.cutoff_minutes) return null;
  return <>
    <br />{t("period")} {span({ start: start - criteria.observation_days * 86_400_000, end: start })}
    {" · "}{t("warmup")} {span({ start: start - 90 * 86_400_000, end: start })}
    {" · "}{t("preflight")} {utc(start + criteria.cutoff_minutes * 60_000)}
  </>;
}

function Windows({ choices, detail, editing }: { choices: Choice[]; detail: Detail; editing: boolean }) {
  const { t } = useTranslation("validations");
  const { holdout } = detail;
  const periods = editing ? [...choices].sort((a, b) => a.start - b.start) : detail.windows;
  return <>
    <section className="space-y-2">
      <h4 className="font-medium">{t(editing ? "windows" : "rolling")} · BTC + ETH</h4>
      {!periods.length && <p>{t("empty")}</p>}
      <div className="max-h-44 overflow-auto">
        {periods.map(choice => <label className="flex items-center gap-2 border-t py-1 text-xs" key={choice.id}>
          {editing && <input type="checkbox" name="windows" value={choice.id}
            defaultChecked={detail.windows.some(item => item.id === choice.id)} />}
          <span className="break-all">{span(choice)} · {choice.id}<br />
            <span className="text-muted-foreground">SHA-256 {choice.fingerprint}</span>
            {!editing && <WindowTimes start={choice.start} criteria={detail.criteria} />}
          </span>
        </label>)}
      </div>
    </section>
    {editing ? <label className="block font-medium">{t("holdout")}
      <select className={field} name="holdout" required defaultValue={holdout?.id}>
        <option value="">—</option>
        {periods.map(choice => <option key={choice.id} value={choice.id}>{span(choice)} · {choice.id} · {choice.fingerprint}</option>)}
      </select>
    </label> : holdout && <p className="break-all text-xs"><strong>{t("holdout")}</strong> · {span(holdout)}
      {" · "}{holdout.id} · SHA-256 {holdout.fingerprint}</p>}
  </>;
}

type Props = { detail: Detail; choices: Choice[]; save?: (body: object) => void; cancel?: () => void };

export function ValidationCriteria({ detail, choices, save, cancel }: Props) {
  const { t } = useTranslation("validations");
  const { criteria: values, exposure_end: earliest = detail.source.development_end } = detail;
  const [parameter, setParameter] = useState(values.parameter ?? "");
  const input = (key: keyof Criteria) => {
    const count = counts.includes(key);
    return <label key={key} className="min-w-0 text-xs">{t(key)}
      <input name={key} className={field} required inputMode={count ? "numeric" : "decimal"}
        pattern={count ? "[0-9]+" : undefined} defaultValue={String(values[key] ?? "")} />
    </label>;
  };
  return <form className="space-y-3" onSubmit={event => {
    event.preventDefault();
    save?.(revision(new FormData(event.currentTarget)));
  }}>
    <p className="text-xs text-muted-foreground">{t("units")}</p>
    <Windows choices={choices} detail={detail} editing={!!save} />
    <fieldset disabled={!save} className="min-w-0 space-y-3 disabled:opacity-100">
      <h4 className="border-t pt-3 font-medium">{t("market")}</h4>
      <div className={group}>
        <label className="text-xs">{t("development_end")}
          <input className={field} required name="development_end" type="date" min={earliest} defaultValue={values.development_end} />
        </label>
        <label className="text-xs sm:col-span-2">{t("basis")}
          <input className={field} required name="basis" defaultValue={values.basis} />
        </label>
        {input("observation_days")}{input("regime_pct")}{input("cutoff_minutes")}
      </div>
      <fieldset className={group}>
        <legend className="mb-1 text-xs">{t("regimes")}</legend>
        {regimes.map(key => <label key={key} className="text-xs">{t(key)}
          <input name={key} className={field} required inputMode="numeric" pattern="[0-9]+" defaultValue={values.regimes?.[key]} />
        </label>)}
      </fieldset>
      <h4 className="border-t pt-3 font-medium">{t("risk")}</h4>
      <div className={group}>
        {input("min_pairs")}{input("min_closed")}{input("min_common_days")}
        {input("final_min_pairs")}{input("final_min_closed")}{input("passing_windows")}
        {input("min_return_pct")}{input("min_excess_pp")}{input("max_drawdown_pct")}
        {input("recovery_minutes")}
        <label className="self-center sm:col-span-2">
          <input type="checkbox" name="recovery_required" defaultChecked={values.recovery_required} /> {t("recovery_required")}
        </label>
      </div>
      <p className="text-xs text-muted-foreground">{t("recovery")}</p>
      <h4 className="border-t pt-3 font-medium">{t("robustness")}</h4>
      <div className={group}>
        <label className="text-xs">{t("parameter")}
          <select name="parameter" className={field} required value={parameter} onChange={event => setParameter(event.target.value)}>
            <option value="">—</option>
            {["volume", "body", "take"].map(key => <option key={key} value={key}>
              {t(key, { defaultValue: key })} · {t("original")} {detail.source.parameters[key]}
            </option>)}
          </select>
        </label>
        {input("low")}{input("high")}{input("maker_bps")}{input("taker_bps")}{input("slippage_bps")}
        {input("max_drop_pp")}{input("max_drawdown_increase_pp")}{input("scenario_windows")}
      </div>
    </fieldset>
    {save && <>
      <label className="block text-xs">{t("reason")}<input required name="reason" maxLength={200} className={field} /></label>
      {cancel && <button type="button" className="me-2 rounded-md border px-3 py-1.5" onClick={cancel}>{t("cancel")}</button>}
      <button className="rounded-md bg-primary px-3 py-1.5 text-primary-foreground">{t("save")}</button>
    </>}
  </form>;
}
