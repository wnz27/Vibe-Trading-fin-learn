import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";
import { request } from "@/lib/api";

const PAGE_SIZE = 25;

interface Task {
  id: string;
  revision: string;
  kind: "paper" | "shadow" | "thesis";
  label: string;
  enabled: number;
  ai: number;
  host: "api" | "worker" | null;
  running: boolean;
  queued: number;
  due: number | null;
  details: {
    last_success?: string;
    checked?: string;
    status?: string;
    reason?: string;
    horizons?: Record<string, string>;
    reviews?: string[];
  };
  history: {
    seq: number;
    ended: number;
    outcome: string;
    reason?: string;
    calls: number;
    tokens: number | null;
  }[];
}
type State = {
  total: number;
  tasks: Task[];
  research?: { enabled?: boolean; running?: boolean; paused?: boolean; executable?: boolean } | null;
  allowed: boolean;
  paper_allowed: boolean;
};
const button =
  "rounded-md border border-border px-3 py-1.5 text-xs font-medium hover:bg-muted disabled:opacity-50";
const when = (s: number) =>
  new Date(s * 1000).toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });

function active(item: Task) {
  return Boolean(item.running || item.queued);
}

function watchTasks(url: string, receive: (data?: State) => void) {
  let disposed = false;
  let timer: ReturnType<typeof setTimeout>;
  let pending = false;
  async function load(first: boolean) {
    let delay = 30000;
    try {
      if (!first && document.hidden && !pending) return;
      const data = await request<State>(url);
      if (disposed) return;
      receive(data);
      pending = data.tasks.some(active);
      if (pending) delay = 1500;
    } catch {
      if (!disposed) receive();
    } finally {
      if (!disposed) timer = setTimeout(load, delay, false);
    }
  }
  void load(true);
  return () => {
    disposed = true;
    clearTimeout(timer);
  };
}

function useAccountUpdates(account?: string, updated?: () => void) {
  const latest = useRef<number | undefined>(undefined);
  const callback = useRef(updated);
  callback.current = updated;
  const notify = useCallback(() => callback.current?.(), []);
  const observe = useCallback((data: State) => {
    const seq = data.tasks[0]?.history[0]?.seq ?? 0;
    if (account && latest.current !== undefined && latest.current !== seq) notify();
    latest.current = seq;
  }, [account, notify]);
  return { notify, observe };
}

function useTaskFeed(account?: string, updated?: () => void) {
  const [offset, setOffset] = useState(0);
  const [state, setState] = useState<State>();
  const [loading, setLoading] = useState(true);
  const [revision, setRevision] = useState(0);
  const { notify, observe } = useAccountUpdates(account, updated);
  const refresh = useCallback(() => setRevision(n => n + 1), []);
  useEffect(() => {
    const focus = () => {
      if (!document.hidden) refresh();
    };
    document.addEventListener("visibilitychange", focus);
    return () => document.removeEventListener("visibilitychange", focus);
  }, [refresh]);
  useEffect(() => {
    const query = account ? "?key=" + encodeURIComponent("paper:" + account) : "?offset=" + offset;
    return watchTasks("/api/automations" + query, data => {
      setLoading(false);
      if (data && !account && offset > 0 && offset >= data.total) {
        setOffset(Math.max(0, Math.ceil(data.total / PAGE_SIZE) - 1) * PAGE_SIZE);
        return;
      }
      setState(data);
      if (data) observe(data);
    });
  }, [account, revision, offset, observe]);
  const updateResearch = (research: State["research"]) => setState(current => current && { ...current, research });
  return { state, loading, offset, setOffset, refresh, notify, updateResearch };
}

function useActions(account: string | undefined, offset: number, refresh: () => void) {
  const [error, setError] = useState(false);
  const [busy, setBusy] = useState(false);
  const actionScope = useRef(0);
  useEffect(() => {
    actionScope.current += 1;
    setError(false);
  }, [account, offset]);

  async function run(action: () => Promise<void>) {
    const scope = actionScope.current;
    setBusy(true);
    try {
      await action();
      setError(false);
      refresh();
    } catch {
      if (actionScope.current === scope) setError(true);
    } finally {
      setBusy(false);
    }
  }
  return { busy, error, run };
}

type TaskAction = "check" | "pause" | "resume" | "ai_off" | "ai_on";
type TaskControls = { busy: boolean; act: (item: Task, action: TaskAction) => void };

async function applyAction(task: Task, action: TaskAction, notify: () => void) {
  if (!task.host && task.kind !== "thesis" && action === "check") {
    const reply = await request<{ status: string }>("/api/paper-accounts", {
      method: "POST",
      body: JSON.stringify({ action: "settle", account_id: task.id.slice(6) }),
    }, 35000);
    notify();
    if (reply.status !== "settled") throw new Error(reply.status);
    return;
  }
  await request(
    "/api/automations?" + new URLSearchParams({ key: task.id, action, revision: task.revision }),
    { method: "POST" },
  );
}

function schedulerStatus(service: State["research"]) {
  if (!service) return "schedulerUnknown";
  if (service.enabled === false) return "schedulerOff";
  if (service.enabled && service.running === false) return "schedulerStopped";
  if (service.running && service.paused) return "schedulerPaused";
  return service.executable === true ? "schedulerRunning" : "schedulerUnknown";
}

function Scheduler({ state, busy, pauseResearch }: {
  state: State;
  busy: boolean;
  pauseResearch: (paused: boolean) => void;
}) {
  const { t } = useTranslation();
  const service = state.research;
  return (
    <header className="flex flex-wrap items-center justify-between gap-2 border-b px-5 py-3">
      <h2 className="font-semibold">
        {t("automation.tracking")} · {state.total}
      </h2>
      <span role="status" className="text-xs text-muted-foreground">{t(`scheduled.${schedulerStatus(service)}`)}</span>
      {service?.enabled && service.running && typeof service.paused === "boolean" && (
        <>
          <button type="button" className={button} disabled={busy}
            onClick={() => pauseResearch(!service.paused)}>
            {t(service.paused ? "scheduled.resumeResearch" : "scheduled.pauseResearch")}
          </button>
          {!service.paused && <p className="w-full text-xs text-muted-foreground">{t("scheduled.pauseHint")}</p>}
        </>
      )}
    </header>
  );
}

const attention = (item: Task) =>
  Boolean(
    item.enabled &&
    (!item.host ||
      item.details.reason ||
      ["failed", "partial", "pending"].includes(item.history[0]?.outcome)),
  );

function taskStatus(item: Task) {
  if (!item.host) return "offline";
  if (item.running) return "running";
  if (item.queued) return "queued";
  if (!item.enabled) return "paused";
  if (item.due == null) return "done";
  return item.due * 1000 < Date.now() - 60000 ? "late" : "on";
}

function TaskTitle({ item, account }: { item: Task; account?: string }) {
  const { t } = useTranslation();
  const status = taskStatus(item);
  return (
    <div className="flex flex-wrap items-baseline justify-between gap-2">
      <strong className="break-all">
        {account ? (
          t("paper.daily")
        ) : item.kind !== "thesis" ? (
          <Link
            className="hover:underline"
            to={"/paper-trading?account=" + item.id.slice(6)}
          >
            {item.label}
          </Link>
        ) : (
          item.label
        )}
      </strong>
      <span
        className={
          attention(item) || status === "late"
            ? "text-danger"
            : "text-muted-foreground"
        }
      >
        {!item.host && !item.enabled
          ? t("automation.paused") + " · "
          : ""}
        {t(`automation.${status}`)}
        {item.host ? " · " + t(`automation.${item.host}`) : ""}
      </span>
    </div>
  );
}

function outcomeKey(code: string) {
  switch (code) {
    case "waiting":
    case "pending":
    case "settled":
    case "incident":
    case "catching_up":
      return `paper.daily_${code}` as const;
    case "partial":
    case "no_change":
      return `automation.${code}` as const;
    default:
      return "scheduled.statusFailed";
  }
}

function TaskSchedule({ item }: { item: Task }) {
  const { t } = useTranslation();
  const last = item.history[0];
  return (
    <div className="grid gap-3 tabular-nums sm:grid-cols-2">
      <div>
        <div className="text-xs text-muted-foreground">
          {t("paper.checked")}
        </div>
        {last ? (
          <>
            {when(last.ended)} · {t(outcomeKey(last.outcome))}
          </>
        ) : item.details.checked ? (
          new Date(item.details.checked).toLocaleString() +
          " · " +
          t(outcomeKey(item.details.status || ""))
        ) : (
          t("automation.never")
        )}
      </div>
      <div>
        <div className="text-xs text-muted-foreground">
          {t("automation.next")} ·{" "}
          {Intl.DateTimeFormat().resolvedOptions().timeZone}
        </div>
        {item.enabled && item.host && item.due
          ? when(item.due)
          : "—"}
      </div>
    </div>
  );
}

const reviewColumns = [
  "alphaZoo.period", "projects.col_date", "projects.col_return", "paper.benchmark", "projects.col_excess",
] as const;

function ThesisReviews({ details }: { details: Task["details"] }) {
  const { t } = useTranslation();
  return (
    <>
      {details.horizons && (
        <div className="flex flex-wrap gap-4">
          {Object.entries(details.horizons).map(
            ([label, date]) => (
              <span key={label}>
                {details.reviews?.some(
                  (r) => r.split("|")[1]?.trim() === label,
                )
                  ? "✓ "
                  : ""}
                {label} · {date}
              </span>
            ),
          )}
        </div>
      )}
      {!!details.reviews?.length && (
        <div className="overflow-x-auto">
          <table className="w-full whitespace-nowrap text-end text-xs tabular-nums">
            <thead className="text-muted-foreground">
              <tr>
                {reviewColumns.map((key) => (
                  <th key={key} scope="col" className="px-2 py-1 text-end font-medium first:text-start">
                    {t(key)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {details.reviews.map((row) => {
                const fields = row.split("|").slice(1, -1);
                return (
                  <tr key={row} className="border-t">
                    {reviewColumns.map((key, i) => (
                      <td key={key} className="px-2 py-1.5 first:text-start">
                        {fields[i]?.trim() || "—"}
                      </td>
                    ))}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}

function TaskDetails({ item, state }: { item: Task; state: State }) {
  const { t } = useTranslation();
  return (
    <>
      {item.details.last_success && (
        <p>
          {t("paper.settledThrough")} {item.details.last_success}
        </p>
      )}
      <ThesisReviews details={item.details} />
      {Boolean(item.details.reason) && (
        <p className="text-danger">
          {item.details.reason === "journal_outdated"
            ? t("automation.journal")
            : item.details.reason}
        </p>
      )}
      {!item.host && (
        <p className="text-xs text-muted-foreground">
          {!state.allowed
            ? "VIBE_TRADING_ENABLE_SCHEDULER=0"
            : item.kind !== "thesis" && !state.paper_allowed
              ? "VIBE_TRADING_PAPER_AUTO_SETTLE=0"
              : t("automation.unknown")}
        </p>
      )}
    </>
  );
}

function TaskButtons({ item, busy, act }: TaskControls & { item: Task }) {
  const { t } = useTranslation();
  const paper = item.kind !== "thesis";
  const action = item.enabled ? "pause" : "resume";
  return (
    <div className="flex flex-wrap items-center gap-2">
      <button
        className={button}
        disabled={busy || active(item) || (!item.host && !paper)}
        onClick={() => act(item, "check")}
      >
        {t(!item.host && paper ? "paper.advance" : "automation.check")}
      </button>
      <button className={button} disabled={busy} onClick={() => act(item, action)}>
        {t(`automation.${action}`)}
      </button>
      {paper && (
        <label className="flex items-center gap-2 text-xs text-muted-foreground">
          <input
            type="checkbox"
            checked={!!item.ai}
            disabled={busy}
            onChange={() => act(item, item.ai ? "ai_off" : "ai_on")}
          />
          {t("automation.ai")}
        </label>
      )}
    </div>
  );
}

function TaskHistory({ history }: { history: Task["history"] }) {
  const { t } = useTranslation();
  if (!history.length) return null;
  return (
    <details className="text-xs text-muted-foreground">
      <summary className="cursor-pointer">
        {t("automation.history")}
      </summary>
      {history.map((r) => (
        <div
          key={r.seq}
          className="mt-2 flex flex-wrap justify-between gap-2"
        >
          <span>{when(r.ended)}</span>
          <span>
            {t(outcomeKey(r.outcome))} {r.reason}
          </span>
          {!!r.calls && (
            <span>
              AI × {r.calls} · {r.tokens ?? "—"}{" "}
              {t("agent.tokenUsage.live")}
            </span>
          )}
        </div>
      ))}
    </details>
  );
}

function TaskList({ state, account, busy, act }: TaskControls & { state: State; account?: string }) {
  return (
    <div className="divide-y">
      {[...state.tasks]
        .sort((a, b) => Number(attention(b)) - Number(attention(a)))
        .map(item => (
          <article key={item.id} className="space-y-3 px-5 py-4">
            <TaskTitle item={item} account={account} />
            <TaskSchedule item={item} />
            <TaskDetails item={item} state={state} />
            <TaskButtons item={item} busy={busy} act={act} />
            <TaskHistory history={item.history} />
          </article>
        ))}
    </div>
  );
}

export function AutomationPanel({
  account,
  updated,
}: {
  account?: string;
  updated?: () => void;
}) {
  const { t } = useTranslation();
  const { state, loading, offset, setOffset, refresh, notify, updateResearch } = useTaskFeed(account, updated);
  const { busy, error, run } = useActions(account, offset, refresh);
  function pauseResearch(paused: boolean) {
    void run(async () => {
      const research = await request<State["research"]>("/scheduled-runs/status", {
        method: "PUT", body: JSON.stringify({ paused }),
      });
      updateResearch(research);
    });
  }
  function act(task: Task, action: TaskAction) {
    void run(() => applyAction(task, action, notify));
  }

  if (loading)
    return (
      <p className="text-sm text-muted-foreground">{t("scheduled.loading")}</p>
    );
  if (!state) return (
    <div role="status" className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
      {t("connection.requestFailed")}
      <button type="button" className={button} onClick={refresh}>{t("scheduled.retry")}</button>
    </div>
  );
  const empty = <p className="px-5 py-3 text-sm text-muted-foreground">{t("automation.empty")}</p>;
  if (account && !state.tasks.length) return empty;
  return (
    <section className="rounded-xl border border-border bg-card text-sm">
      {!account && <Scheduler state={state} busy={busy} pauseResearch={pauseResearch} />}
      {error && (
        <p role="alert" className="p-3 text-danger">
          {t("scheduled.statusFailed")}
        </p>
      )}
      {state.total === 0 && empty}
      <TaskList state={state} account={account} busy={busy} act={act} />
      {state.total > PAGE_SIZE && (
        <div className="flex items-center justify-end gap-3 px-5 py-2">
          <button
            className={button}
            aria-label={t("reports.previous")}
            disabled={!offset}
            onClick={() => setOffset(offset - PAGE_SIZE)}
          >
            ‹
          </button>
          {offset + 1}–{offset + state.tasks.length} / {state.total}
          <button
            className={button}
            aria-label={t("reports.next")}
            disabled={offset + PAGE_SIZE >= state.total}
            onClick={() => setOffset(offset + PAGE_SIZE)}
          >
            ›
          </button>
        </div>
      )}
      <p className="border-t px-5 py-3 text-xs leading-relaxed text-muted-foreground">
        {t("automation.host")}
      </p>
    </section>
  );
}

export function ResearchControls({
  id,
  revision,
  paused,
  failed,
  refresh,
}: {
  id: string;
  revision: string;
  paused?: boolean;
  failed: boolean;
  refresh: () => Promise<void>;
}) {
  const { t } = useTranslation();
  const [error, setError] = useState(false);
  const [busy, setBusy] = useState(false);
  async function run() {
    setBusy(true);
    try {
      await request(
        "/scheduled-runs/" +
          encodeURIComponent(id) +
          "/automation?" +
          new URLSearchParams({ action: paused ? "resume" : failed ? "retry" : "pause", revision }),
        { method: "POST" },
      );
      setError(false);
      await refresh();
    } catch {
      setError(true);
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      {error && <span role="alert">{t("scheduled.statusFailed")}</span>}
      <button disabled={busy} className={button} onClick={() => void run()}>
        {t(
          paused
            ? "automation.resume"
            : failed
              ? "scheduled.retry"
              : "automation.pause",
        )}
      </button>
    </>
  );
}
