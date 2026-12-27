import { useState } from "react";
import { useTranslation } from "react-i18next";
import { request, type NautilusOutcome } from "@/lib/api";

type Refresh = { refresh: () => Promise<void> };
type ReviewMode = "facts" | "explain" | "wait" | "rules" | "daily";
type Plan = {
  project_id: string;
  binding:
    | { pending: true; mode: "simulation"; series_id: string }
    | { pending?: false; source_task: string; path_id: string; mode: string; strategy_version: string; currency: string; series_id: string };
  next_run: string | null;
  research_date: string | null;
  model: string;
  local_rules?: boolean;
  daily_model?: boolean;
};
const button = "rounded-md border px-2.5 py-1.5 text-xs hover:bg-muted disabled:opacity-50";
const input = "rounded-md border bg-background px-2.5 py-1.5 text-sm";

function BindingPreview({ plan }: { plan: Plan }) {
  const { t } = useTranslation();
  return (
    <div className="space-y-1 break-words rounded-md bg-muted/50 p-3 text-xs">
      {plan.binding.pending ? (
        <>
          <p>{plan.binding.series_id} · UTC · {plan.project_id}</p>
          <p>{t("scheduled.nautilus.pending")}</p>
        </>
      ) : (
        <>
          <p>{plan.binding.source_task} · {plan.binding.path_id} {plan.binding.currency} · UTC · {plan.project_id}</p>
          <p>{t("scheduled.nautilus.strategy")} <code>{plan.binding.strategy_version}</code></p>
        </>
      )}
      <p>{plan.next_run ? t("scheduled.nautilus.next", { day: plan.research_date, at: plan.next_run })
        : t(plan.binding.mode === "diagnostic" ? "scheduled.nautilus.diagnostic" : "automation.paused")}</p>
      {!plan.binding.pending && <p>{plan.daily_model ? t("scheduled.nautilus.dailyModel")
        : plan.local_rules ? t("scheduled.nautilus.rules") : plan.model || t("scheduled.nautilus.facts")}</p>}
    </div>
  );
}

function ReviewOptions({ mode, busy, onChange }: {
  mode: ReviewMode;
  busy: boolean;
  onChange: (mode: ReviewMode) => void;
}) {
  const { t } = useTranslation();
  return (
    <>
      <label className="flex items-center gap-1">
        <input type="checkbox" checked={mode === "wait"} disabled={busy}
          onChange={e => onChange(e.target.checked ? "wait" : "facts")} />
        {t("scheduled.nautilus.waitForSource")}
      </label>
      <label className="flex items-center gap-1">
        <input type="checkbox" checked={mode === "rules"} disabled={busy || mode === "wait"}
          onChange={e => onChange(e.target.checked ? "rules" : "facts")} />
        {t("scheduled.nautilus.rules")}
      </label>
      <label className="flex items-center gap-1">
        <input type="checkbox" checked={mode === "daily"} disabled={busy || mode === "wait"}
          onChange={e => onChange(e.target.checked ? "daily" : "facts")} />
        {t("scheduled.nautilus.dailyModel")}
      </label>
      <label className="flex items-center gap-1">
        <input type="checkbox" checked={mode === "explain"} disabled={busy || mode === "wait"}
          onChange={e => onChange(e.target.checked ? "explain" : "facts")} />
        {t("scheduled.nautilus.explain")}
      </label>
    </>
  );
}

function setupActionLabel(plan: Plan | undefined) {
  if (!plan) return "scheduled.nautilus.preview";
  return plan.binding.pending ? "scheduled.nautilus.confirmGaps" : "scheduled.nautilus.confirm";
}

function reviewOptions(mode: ReviewMode) {
  return {
    explain: mode === "explain",
    local_rules: mode === "rules" ? true : undefined,
    daily_model: mode === "daily" ? true : undefined,
    wait_for_source: mode === "wait" ? true : undefined,
  };
}

export function NautilusSetup({ projectId, refresh }: Refresh & { projectId: string }) {
  const { t } = useTranslation();
  const [series, setSeries] = useState("");
  const [mode, setMode] = useState<ReviewMode>("facts");
  const [plan, setPlan] = useState<Plan>();
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  async function submit() {
    setBusy(true);
    setMessage("");
    try {
      if (!plan) {
        setPlan(await request<Plan>("/scheduled-runs/nautilus/preview", {
          method: "POST", body: JSON.stringify({ series, project_id: projectId, ...reviewOptions(mode) }),
        }));
      } else {
        await request("/scheduled-runs/nautilus/confirm", { method: "POST", body: JSON.stringify(plan) });
        setPlan(undefined);
        setMessage(t(plan.binding.pending ? "scheduled.nautilus.gapsEnabled" : "scheduled.nautilus.saved"));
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
        <ReviewOptions mode={mode} busy={busy} onChange={next => {
          setMode(next); setPlan(undefined); setMessage("");
        }} />
      </div>
      {plan && <BindingPreview plan={plan} />}
      <button className={button} type="button" disabled={!series || busy} onClick={() => void submit()}>
        {t(setupActionLabel(plan))}
      </button>
      {message && <p role="status">{message}</p>}
    </div>
  );
}

function recoveryActions(canExplain: boolean) {
  return canExplain ? ["backfill", "supplement", "missing"] as const : ["backfill", "missing"] as const;
}

export function NautilusRecovery({ id, refresh, canExplain = false }: Refresh & { id: string; canExplain?: boolean }) {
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
      {recoveryActions(canExplain).map(action => (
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
