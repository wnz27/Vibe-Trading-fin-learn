import { useState } from "react";
import { useTranslation } from "react-i18next";
import { request, type NautilusOutcome } from "@/lib/api";

type Refresh = { refresh: () => Promise<void> };
type Plan = {
  project_id: string;
  binding: { source_task: string; path_id: string; mode: string; strategy_version: string; currency: string; series_id: string };
  next_run: string | null;
  research_date: string | null;
  model: string;
};
const button = "rounded-md border px-2.5 py-1.5 text-xs hover:bg-muted disabled:opacity-50";
const input = "rounded-md border bg-background px-2.5 py-1.5 text-sm";

function BindingPreview({ plan }: { plan: Plan }) {
  const { t } = useTranslation();
  return (
    <div className="space-y-1 break-words rounded-md bg-muted/50 p-3 text-xs">
      <p>{plan.binding.source_task} · {plan.binding.path_id} {plan.binding.currency} · UTC · {plan.project_id}</p>
      <p>{t("scheduled.nautilus.strategy")} <code>{plan.binding.strategy_version}</code></p>
      <p>{plan.next_run ? t("scheduled.nautilus.next", { day: plan.research_date, at: plan.next_run })
        : t("scheduled.nautilus.diagnostic")}</p>
      <p>{plan.model || t("scheduled.nautilus.facts")}</p>
    </div>
  );
}

export function NautilusSetup({ projectId, refresh }: Refresh & { projectId: string }) {
  const { t } = useTranslation();
  const [series, setSeries] = useState("");
  const [explain, setExplain] = useState(false);
  const [plan, setPlan] = useState<Plan>();
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  async function submit() {
    setBusy(true);
    setMessage("");
    try {
      if (!plan) {
        setPlan(await request<Plan>("/scheduled-runs/nautilus/preview", {
          method: "POST", body: JSON.stringify({ series, project_id: projectId, explain }),
        }));
      } else {
        await request("/scheduled-runs/nautilus/confirm", { method: "POST", body: JSON.stringify(plan) });
        setPlan(undefined);
        setMessage(t("scheduled.nautilus.saved"));
        await refresh();
      }
    } catch (error) {
      setPlan(undefined);
      setMessage(String(error));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="space-y-2 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <label>{t("scheduled.nautilus.series")}{" "}
          <input className={input} value={series} disabled={busy}
            onKeyDown={e => { if (e.key === "Enter") e.preventDefault(); }} onChange={e => {
            setSeries(e.target.value); setPlan(undefined); setMessage("");
          }} />
        </label>
        <label className="flex items-center gap-1">
          <input type="checkbox" checked={explain} disabled={busy} onChange={e => {
            setExplain(e.target.checked); setPlan(undefined); setMessage("");
          }} />{t("scheduled.nautilus.explain")}
        </label>
      </div>
      {plan && <BindingPreview plan={plan} />}
      <button className={button} type="button" disabled={!series || busy} onClick={() => void submit()}>
        {t(plan ? "scheduled.nautilus.confirm" : "scheduled.nautilus.preview")}
      </button>
      {message && <p role="status">{message}</p>}
    </div>
  );
}

export function NautilusRecovery({ id, refresh }: Refresh & { id: string }) {
  const { t } = useTranslation();
  const [day, setDay] = useState("");
  const [missing, setMissing] = useState<string[]>();
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const path = "/scheduled-runs/" + encodeURIComponent(id) + "/nautilus";
  async function run(action: "missing" | "backfill" | "supplement") {
    setBusy(true);
    setMessage("");
    try {
      if (action === "missing") {
        setMissing(await request<string[]>(path));
      } else {
        const result = await request<{ outcome: NautilusOutcome; error?: string }>(path, {
          method: "POST", body: JSON.stringify({ research_date: day, supplement: action === "supplement" }),
        });
        setMessage([t(`scheduled.nautilus.${result.outcome}`), result.error].filter(Boolean).join(" · "));
        setMissing(undefined);
        await refresh();
      }
    } catch (error) {
      setMessage(String(error));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="flex flex-wrap items-center gap-2 py-1 text-xs">
      <input type="date" className={input} aria-label={t("scheduled.nautilus.day")} value={day}
        disabled={busy} onChange={e => { setDay(e.target.value); setMessage(""); }} />
      {(["backfill", "supplement", "missing"] as const).map(action => (
        <button key={action} className={button} type="button" disabled={busy || (!day && action !== "missing")}
          onClick={() => void run(action)}>{t(`scheduled.nautilus.${action}`)}</button>
      ))}
      {missing?.map(d => <button key={d} className="text-primary underline" disabled={busy}
        onClick={() => setDay(d)}>{d}</button>)}
      {missing?.length === 0 && t("scheduled.nautilus.none")}
      {message && <span role="status">{message}</span>}
    </div>
  );
}
