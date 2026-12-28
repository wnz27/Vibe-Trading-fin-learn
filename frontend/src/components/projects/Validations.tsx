import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import { ClipboardCheck, X } from "lucide-react";
import { useDialogFocus } from "@/components/command/useDialogFocus";
import { ApiError, request } from "@/lib/api";
import { errorText } from "@/lib/projects";
import { experimentDiagnostics } from "@/lib/experiments";
import { span, utc } from "@/lib/evidence";
import type { Detail, Origin, Summary, ValidationIndex } from "@/lib/validations";
import { ValidationDecision } from "./ValidationDecision";
import { ValidationResults } from "./ValidationResults";
import { ValidationCriteria } from "./ValidationCriteria";
import "@/i18n/validations";

const button = "inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-sm hover:bg-muted disabled:opacity-50";
const keyOf = (item: Summary) => item.validation_id + "/" + item.revision;

const diagnostics = [
  ...experimentDiagnostics,
  /^区间已暴露 · [0-9]+–[0-9]+$/,
  /^(?:原|评审|登记|旧版|计分|已|预热|验证|标准|名单|封存|合约|缺少|不允许|请|无|该|引擎|资格|尚无)[\u4e00-\u9fff，、]{1,80}$/,
];

function diagnostic(error: unknown, fallback: string) {
  if (error instanceof ApiError && error.status === 409 && diagnostics.some(rule => rule.test(error.message))) return error.message;
  return errorText(error, fallback);
}

export function Validations({ project, source }: { project: string; source?: Origin }) {
  const { t } = useTranslation("validations");
  const [dialog, open] = useState<{ start?: Promise<Detail> }>();
  const url = "/api/projects/" + encodeURIComponent(project) + "/validations";
  return <>
    <button type="button" className={button} onClick={() => open({
      start: source && request<Detail>(url, { method: "POST", body: JSON.stringify(source) }),
    })}>
      <ClipboardCheck className="size-4" aria-hidden />{t(source ? "start" : "title")}
    </button>
    {dialog && createPortal(<ReviewDialog url={url} start={dialog.start} close={() => open(undefined)} />, document.body)}
  </>;
}

function OriginSummary({ detail }: { detail: Detail }) {
  const { t } = useTranslation("validations");
  const { source } = detail;
  return <section className="space-y-1 break-words">
    <h3 className="text-base font-semibold">{detail.question}</h3>
    <p>{source.hypothesis} · {source.criteria}</p>
    <p className="break-all text-xs text-muted-foreground">
      P3 · {source.experiment_id} · r{source.revision} · {source.run_id} · {source.report_revision} · {source.freeze_id}
    </p>
    <p>{t("cutoff")} · {source.development_end}
      {detail.exposure_end && <> · {t("exposed")} {detail.exposure_end}</>} {source.reproduced && <> · {t("matched")}</>}</p>
    {Object.entries(source.results).map(([base, item]) =>
      <p key={base}>{base} · {t("samples")} {item.pairs} · {item.conclusion}</p>)}
    <p className="text-xs">{t("scope")}</p>
    <details>
      <summary className="cursor-pointer text-sm font-medium">{t("versions")}</summary>
      <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-all text-xs">
        {JSON.stringify({ source, paths: detail.identities, validator: detail.validator }, null, 2)}
      </pre>
    </details>
  </section>;
}

type DialogProps = { url: string; start?: Promise<Detail>; close: () => void };
type Write = (action: string, body?: object) => void;

function withDetail(index: ValidationIndex, value: Detail) {
  const { validation_id, revision, fingerprint, created_at, reason, question, report_revision, status } = value;
  const item = { validation_id, revision, fingerprint, created_at, reason, question, report_revision, status, verdicts: value.verdicts,
    experiment_id: value.source.experiment_id };
  return { ...index, validations: [item, ...index.validations.filter(row => keyOf(row) !== keyOf(value))] };
}

function useReviews(url: string, start?: Promise<Detail>) {
  const { t } = useTranslation("validations");
  const [index, setIndex] = useState<ValidationIndex>();
  const [detail, setDetail] = useState<Detail>();
  const [busy, setBusy] = useState(true);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState("");
  const [filter, setFilter] = useState<string>();

  useEffect(() => {
    const abort = new AbortController();
    const path = filter ? url + "?snapshot_id=" + encodeURIComponent(filter) : url;
    Promise.all([request<ValidationIndex>(path, { signal: abort.signal, cache: "no-store" }), filter === undefined && start])
      .then(([result, selected]) => {
        if (abort.signal.aborted) return;
        setIndex(selected ? withDetail(result, selected) : result);
        setDetail(selected || undefined);
      })
      .catch(err => { if (!abort.signal.aborted) setError(diagnostic(err, t("failure"))); })
      .finally(() => { if (!abort.signal.aborted) setBusy(false); });
    return () => abort.abort();
  }, [url, start, filter, t]);

  async function load(item: Summary, action?: string, body?: object) {
    setBusy(true);
    setError("");
    setRunning(action === "confirm" || action === "final");
    const target = url + "/" + encodeURIComponent(item.validation_id);
    try {
      const timeout = action === "confirm" || action === "final" ? 3_600_000 : undefined;
      const value = action ? await request<Detail>(target + "/" + action, { method: "POST",
        body: JSON.stringify({ revision: item.revision, fingerprint: item.fingerprint, ...body }) }, timeout) :
        await request<Detail>(target + "?revision=" + item.revision, { cache: "no-store" });
      if (value.validation_id !== item.validation_id || (action !== "revise" &&
          (value.revision !== item.revision || value.fingerprint !== item.fingerprint))) {
        throw new Error("Mismatched validation revision");
      }
      setDetail(value);
      setIndex(current => current && withDetail(current, value));
    } catch (err) {
      setError(diagnostic(err, t("failure")));
    } finally {
      setRunning(false);
      setBusy(false);
    }
  }

  function search(snapshot: string) {
    if (snapshot === filter) return;
    setBusy(true);
    setError("");
    setDetail(undefined);
    setIndex(undefined);
    setFilter(snapshot);
  }
  return { busy, running, index, detail, error, load, search };
}

function History({ reviews }: { reviews: ReturnType<typeof useReviews> }) {
  const { t } = useTranslation("validations");
  const { busy, index, load, search } = reviews;
  return <details open={!reviews.detail} className="space-y-2">
    <summary className="cursor-pointer text-sm">{t("trials")} · {index?.validations.length ?? 0}</summary>
    <form className="flex items-center gap-2" onSubmit={event => {
      event.preventDefault();
      search(String(new FormData(event.currentTarget).get("snapshot")).trim());
    }}>
      <input className="min-w-0 flex-1 rounded-md border bg-background p-2 font-mono text-xs" name="snapshot"
        disabled={busy} placeholder={t("search")} aria-label={t("search")} />
      <button className={button} disabled={busy}>{t("find")}</button>
    </form>
    {index && !index.validations.length && <p>{t("unavailable")}</p>}
    <div className="max-h-52 overflow-auto">
      {index?.validations.map(item => <button key={keyOf(item)} disabled={busy}
        className="block w-full break-all border-t p-2 text-start text-xs hover:bg-muted" onClick={() => load(item)}>
        <strong>{item.question}</strong> · {t(item.status)} · {keyOf(item)} · {item.created_at} · {item.reason}
        <br />{item.report_revision} {Object.entries(item.verdicts ?? {}).map(([base, value]) => base + " " + value).join(" · ")}
      </button>)}
    </div>
  </details>;
}

const primary = "rounded-md bg-primary px-3 py-1.5 text-sm font-medium text-primary-foreground disabled:opacity-50";

function Holdout({ detail, write, latest }: { detail: Detail; write: Write; latest: boolean }) {
  const { t } = useTranslation("validations");
  const { roster, lock_id, holdout, status, source, identities } = detail;
  if (!roster.length) return status === "screened" ? <p>{t("noRoster")}</p> : null;
  if (!holdout) return null;
  return <section className="space-y-2 break-all rounded-md border p-3">
    <h4 className="font-medium">{t("roster")} · {t("holdout")}</h4>
    <p className="text-xs">{span(holdout)} · {holdout.id} · SHA-256 {holdout.fingerprint}</p>
    {roster.map(base => <div key={base} className="space-y-1 border-t pt-2 text-xs">
      <strong>{identities[base].instrument} · A {identities[base].path_id} · B {source.results[base].benchmark_path_id}</strong>
      <p>source · {identities[base].source_hash}<br />parameters · {identities[base].parameters_hash}
        <br />assumptions · {identities[base].assumptions_hash}</p>
    </div>)}
    {latest && status === "waiting" && lock_id && <>
      <p className="text-warning">{t("caution")}</p>
      <div className="flex flex-wrap gap-3">
        <button className={primary} onClick={() => write("final", { roster, lock_id, confirm: true })}>{t("lock")}</button>
        <button className={button} onClick={() => write("discard")}>{t("discard")}</button>
      </div>
    </>}
  </section>;
}

function RevisionComparison({ detail, index, url }: { detail: Detail; index: ValidationIndex; url: string }) {
  const { t } = useTranslation("validations");
  const [previous, setPrevious] = useState<Detail | null>();
  const prior = index.validations.find(item => item.validation_id === detail.validation_id && item.revision === detail.revision - 1);
  const same = index.validations.filter(item => item.question === detail.question);
  const fields = (item: Detail) => Object.entries({ ...item.criteria, windows: item.windows.map(w => w.id), holdout: item.holdout?.id });
  const now = Object.fromEntries(fields(detail));
  const before = previous && Object.fromEntries(fields(previous));
  const keys = [...new Set([...Object.keys(before ?? {}), ...Object.keys(now)])];
  return <div className="space-y-1 break-all text-xs">
    {t("sameQuestion")} · {same.length}
    {prior && <button className="ms-2 text-primary underline" onClick={async () => {
      try {
        const item = await request<Detail>(url + "?revision=" + prior.revision, { cache: "no-store" });
        setPrevious(keyOf(item) === keyOf(prior) && item.fingerprint === prior.fingerprint ? item : null);
      } catch {
        setPrevious(null);
      }
    }}>{t("compare")} r{prior.revision} → r{detail.revision}</button>}
    {previous === null && <p role="alert">{t("failure")}</p>}
    {previous && before && <>
      <p>r{previous.revision} · {previous.reason} · {previous.approval?.approved_at ?? t("draft")}</p>
      {keys.filter(key => JSON.stringify(before[key]) !== JSON.stringify(now[key])).map(key =>
        <p key={key}>{t(key, { defaultValue: key })} · {JSON.stringify(before[key]) ?? "—"} → {JSON.stringify(now[key]) ?? "—"}</p>)}
    </>}
  </div>;
}

function RunEvidence({ detail }: { detail: Detail }) {
  const { t } = useTranslation("validations");
  const diff = detail.difference;
  const stages = Object.entries(detail.stages ?? {});
  return <>
    {diff && <p role="alert" className="break-all text-warning">
      {t("inspection")} · {diff.window} · {diff.path_id} · {diff.time != null && utc(diff.time)}
      {diff.sequence != null && " #" + diff.sequence} · {diff.event} · {diff.field} · {JSON.stringify(diff.original)} → {JSON.stringify(diff.replay)}
    </p>}
    {!!stages.length && <details className="space-y-2 break-all text-xs">
      <summary className="cursor-pointer text-sm font-medium">{t("access")}</summary>
      {stages.map(([stage, run]) => <section key={stage} className="space-y-1 border-t pt-1">
        <p>{t(stage === "final" ? "holdout" : "rolling")} · {run.run_id} · {run.registered_at}</p>
        <p>{run.report_revision} · {run.receipt}</p>
        {run.access.map(item => <p key={item.window}>
          {item.window} · {t("opened")} {item.opened_at} · {t("warmup")} {span(item.warmup)}
        </p>)}
      </section>)}
    </details>}
  </>;
}

function Review({ detail, index, write, url }: { url: string; detail: Detail; index: ValidationIndex; write: Write }) {
  const { t } = useTranslation("validations");
  const { status, issues, revision, validation_id } = detail;
  const latest = !index.validations.some(item => item.validation_id === validation_id && item.revision > revision);
  const incomplete = latest && status === "draft" && (!!issues.length || !detail.holdout);
  const [editing, edit] = useState(incomplete);
  return <>
    <OriginSummary detail={detail} />
    <p className="break-all text-xs">{t("status")} · <strong>{t(status)}</strong> · {keyOf(detail)} · SHA-256 {detail.fingerprint}</p>
    {detail.reason && <p>{t("reason")} · {detail.reason}</p>}
    {[detail.approval, detail.final_approval].map((approval, i) => approval && <p className="text-xs" key={i}>
      {t("approvals")} · {t(i ? "holdout" : "rolling")} · {approval.owner} · {approval.approved_at}
    </p>)}
    <RevisionComparison detail={detail} index={index} url={url} />
    <RunEvidence detail={detail} />
    {detail.error && <p role="alert" className="text-warning">{detail.error}</p>}
    {!!issues.length && <details open={issues.length <= 3} className="space-y-1 text-warning">
      <summary className="cursor-pointer">{t("issues")} · {issues.length}</summary>
      {issues.map((issue, i) => <p key={i} role="alert">{issue}</p>)}
    </details>}
    {editing ? <ValidationCriteria detail={detail} choices={index.choices} save={body => write("revise", body)}
      cancel={incomplete ? undefined : () => edit(false)} /> : <>
      <details open={status === "draft"} className="space-y-3">
        <summary className="cursor-pointer font-medium">{t("criteria")}</summary>
        <ValidationCriteria detail={detail} choices={index.choices} />
      </details>
      <div className="flex flex-wrap gap-3">
        {latest && status === "draft" && !issues.length &&
          <button className={primary} onClick={() => write("confirm", { confirm: true })}>{t("confirm")}</button>}
        {["publishing", "running"].includes(status) && <button className={button} onClick={() => write("restore")}>{t("restore")}</button>}
        {latest && !["running", "publishing"].includes(status) &&
          <button className={button} onClick={() => edit(true)}>{t("revise")}</button>}
        <button className={button} onClick={() => write("")}>{t("refresh")}</button>
      </div>
      {detail.rolling && <ValidationResults stage={detail.rolling} url={url} detail={detail} />}
      <Holdout detail={detail} write={write} latest={latest} />
      {detail.final && <ValidationResults final stage={detail.final} url={url} detail={detail} />}
      {detail.receipt && <ValidationDecision detail={detail} write={write} url={url} />}
    </>}
  </>;
}

function ReviewDialog({ url, start, close }: DialogProps) {
  const { t } = useTranslation("validations");
  const panel = useRef<HTMLDivElement>(null);
  useDialogFocus(true, panel, close, { restore: true });
  const reviews = useReviews(url, start);
  const { index, detail, error, busy, load } = reviews;
  return <div className="fixed inset-0 z-[95] grid grid-cols-1 grid-rows-1 place-items-center bg-scrim/40 p-2 sm:p-6">
    <div role="dialog" ref={panel} aria-modal="true" aria-label={t("title")}
      className="flex max-h-full w-full max-w-5xl flex-col overflow-hidden rounded-xl border bg-background text-sm text-foreground shadow-xl">
      <header className="flex items-center gap-3 border-b p-3">
        <h2 className="me-auto font-semibold">{t("title")}</h2>
        {index && <select aria-label={t("history")} className="min-w-0 max-w-[55%] rounded-md border bg-background p-2"
          value={detail ? keyOf(detail) : ""} disabled={busy} onChange={e => {
            const item = index.validations.find(row => keyOf(row) === e.target.value);
            if (item) void load(item);
          }}>
          <option value="" disabled>{t("choose")}</option>
          {index.validations.map(item => <option key={keyOf(item)} value={keyOf(item)}>
            r{item.revision} · {t(item.status)} · {item.validation_id} · {item.question}
          </option>)}
        </select>}
        <button type="button" aria-label={t("close")} onClick={close} className={button}><X className="size-4" aria-hidden /></button>
      </header>
      {error && <p className="break-all p-3 text-warning" role="alert">{error}</p>}
      {reviews.running && <p role="status" className="p-3">{t("loadingRun")}</p>}
      {busy && <progress className="w-full" aria-label={t("loading")} />}
      <div className="space-y-3 overflow-y-auto overscroll-contain p-4">
        <History reviews={reviews} />
        {detail && index && <fieldset key={keyOf(detail)} disabled={busy} className="min-w-0 space-y-4">
          <Review url={url + "/" + encodeURIComponent(detail.validation_id)} detail={detail} index={index} write={(action, body) => load(detail, action, body)} />
        </fieldset>}
      </div>
    </div>
  </div>;
}
