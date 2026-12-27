import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Link } from "react-router";
import { useTranslation } from "react-i18next";
import { FlaskConical, X } from "lucide-react";
import { useDialogFocus } from "@/components/command/useDialogFocus";
import { ExperimentReport } from "./ExperimentReport";
import { ApiError, request } from "@/lib/api";
import { downloadBlob } from "@/lib/download";
import { span, utc } from "@/lib/evidence";
import { instruments, type Citation, type Experiment, type Run, type Snapshot, type Source, type Summary } from "@/lib/experiments";
import { errorText } from "@/lib/projects";
import "@/i18n/experiments";

const button = "inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-sm hover:bg-muted disabled:opacity-50";
const primary = "rounded-md bg-primary px-3 py-1.5 text-sm font-medium text-primary-foreground disabled:opacity-50";
const field = "block w-full rounded-md border bg-background p-2";
const replayTimeout = 4 * 900_000;
type Props = { project: string; source?: Source; initial?: Run };
type Index = { choices: Snapshot[]; experiments: Summary[] };

function keyOf(item: Run) {
  return [item.experiment_id, item.revision, item.run_id].join("/");
}

// Only publish diagnostics with a known-safe path or snapshot reference.
const diagnostics = [
  /^(?:BTC|ETH)-[AB] · run_[a-f0-9]{32} 原始账本或结束凭据损坏$/,
  /^(?:BTC|ETH)-USDT-SWAP\.OKX A\/B · (?:trade|mark|book|funding|warmup) · [a-f0-9]{64} 缺失、损坏或已撤权$/,
  /^A\/B · 原版 (?:template|strategy|runner) [a-f0-9]{64} 缺失或损坏$/,
  /^(?:A\/B · 原版策略参数变化或缺失|引擎、依赖、模板或分析版本变更，需新修订|方案已变更，请重新核对|请仅提交脱敏的研究文本)$/,
];

function message(error: unknown, fallback: string) {
  if (error instanceof ApiError && error.status === 409 && diagnostics.some(rule => rule.test(error.message))) return error.message;
  return errorText(error, fallback);
}

function read(url: string, item: Run, signal: AbortSignal) {
  const query = new URLSearchParams({ revision: String(item.revision) });
  if (item.run_id) query.set("run_id", item.run_id);
  return request<Experiment>(url + "/" + encodeURIComponent(item.experiment_id) + "?" + query, { signal, cache: "no-store" })
    .then(result => {
      if (result.experiment_id !== item.experiment_id || result.revision !== item.revision ||
        (item.run_id && result.run_id !== item.run_id)) throw new Error("Wrong revision");
      return result;
    });
}

function Parameters({ plan, edit = false }: { plan: Experiment["plan"]; edit?: boolean }) {
  const { t } = useTranslation("experiments");
  return <dl className="grid grid-cols-2 gap-3 md:grid-cols-4">
    {Object.entries(plan.parameters).map(([key, value]) => <div key={key} className="space-y-1">
      <dt className="text-xs text-muted-foreground">{t(key, { defaultValue: key })}</dt>
      <dd className="font-mono">
        {edit ? <input className={field} name={key} aria-label={t(key, { defaultValue: key })} required
          inputMode="decimal" defaultValue={value} /> : value}
        <small className="ms-2 text-muted-foreground">{t("defaults")} {plan.defaults[key]}</small>
      </dd>
    </div>)}
  </dl>;
}

function Draft({ source, choices, edit, cancel, save }: Pick<Props, "source"> & {
  choices: Snapshot[]; edit?: Experiment["plan"]; cancel: () => void; save: (body: object) => void;
}) {
  const { t } = useTranslation("experiments");
  return <form className="space-y-4" onSubmit={event => {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const snapshots = data.getAll("snapshot").filter(Boolean);
    const question = String(data.get("question")).trim();
    if (edit) {
      const parameters = Object.fromEntries(Object.entries(edit.parameters).map(([key, previous]) =>
        [key, typeof previous === "number" ? Number(data.get(key)) : String(data.get(key)).trim()]));
      save({ question, parameters, reason: String(data.get("reason")).trim(), snapshots });
    } else {
      const { origin: _, ...selection } = source ?? {};
      save({ question, ...selection, snapshots });
    }
  }}>
    <label className="block space-y-1">
      <span className="font-medium">{t("question")}</span>
      <textarea name="question" required rows={2} maxLength={1000} className={field} placeholder={t("example")}
        defaultValue={edit?.question ?? (source && t("example"))} />
    </label>
    {source && <p className="break-all text-xs text-muted-foreground">
      {t("source")} · {source.filed_reference} · {source.snapshot_id} · {span(source)} · {utc(source.cutoff)}
      {source.origin !== source.snapshot_id && <> · {t("original")} · {source.origin}</>}
    </p>}
    <fieldset className="grid gap-2 sm:grid-cols-2">
      <legend className="mb-1 font-medium">{t("contract")}</legend>
      {instruments.map(id => {
        const available = choices.filter(item => item.instrument === id);
        const current = edit?.markets.find(item => item.instrument === id)?.inputs.find(input => input.purpose === "trade");
        const selected = edit ? current?.snapshot_id : source ? available.find(item =>
          item.snapshot_id === source.snapshot_id)?.snapshot_id : available[0]?.snapshot_id;
        return <label key={id} className="min-w-0 space-y-1 text-xs">
          <span>{id}</span>
          <select name="snapshot" aria-label={id} className={field} defaultValue={selected ?? ""}>
            <option value="">{t("omit")}</option>
            {available.map(item => <option key={item.snapshot_id} value={item.snapshot_id}>{span(item)} · {item.snapshot_id}</option>)}
          </select>
        </label>;
      })}
    </fieldset>
    {edit && <>
      <Parameters plan={edit} edit />
      <label className="block space-y-1">{t("reason")}<input className={field} name="reason" maxLength={200} required /></label>
      <button type="button" className={button + " me-2"} onClick={cancel}>{t("cancel")}</button>
    </>}
    <button className={primary}>{t(edit ? "save" : "draft")}</button>
  </form>;
}

function CitationSource({ item, project }: { item: Citation; project: string }) {
  const { t } = useTranslation("experiments");
  const [expanded, show] = useState(false);
  const [note, setNote] = useState<{ subject: string; content: string } | null>();
  const link = "text-xs text-primary underline";
  const pid = encodeURIComponent(project);
  if (item.filed_reference) return <Link className={link} target="_blank" rel="noopener noreferrer"
    to={"/projects/" + pid + "?note=" + encodeURIComponent(item.filed_reference)}>{t("viewSource")}</Link>;
  if (!item.note_id) return item.url && /^https?:\/\//i.test(item.url) ?
    <a className={link + " break-all"} href={item.url} target="_blank" rel="noopener noreferrer">{item.url}</a> : null;

  async function toggle() {
    show(!expanded);
    if (expanded || note) return;
    const url = "/api/projects/" + pid + "/experiments/sources/" + encodeURIComponent(item.revision_id);
    try {
      const result = await request<{ revision_id: string; identity_hash: string; subject: string; content: string }>(url, { cache: "no-store" });
      setNote(result.revision_id === item.revision_id && result.identity_hash === item.identity_hash ? result : null);
    } catch {
      setNote(null);
    }
  }
  return <>
    <button className={link} aria-expanded={expanded} onClick={toggle}>{t("viewSource")}</button>
    {expanded && (note === null ? <p className="text-warning" role="alert">{t("gap")} · {item.revision_id}</p> : !note ? <progress /> :
      <div className="max-h-60 overflow-auto break-words rounded-md border p-2 text-xs">
        <strong>{note.subject} · {item.revision_id}</strong>
        <p className="whitespace-pre-wrap">{note.content}</p>
      </div>)}
  </>;
}

function Plan({ detail, project }: { detail: Experiment; project: string }) {
  const { t } = useTranslation("experiments");
  const { plan } = detail;
  const { evidence } = plan;
  return <section className="space-y-3">
    <h3 className="text-base font-semibold">{plan.question} · r{detail.revision}</h3>
    <div className="break-all text-xs text-muted-foreground">
      <p>{t("revision")} · {detail.plan_revision} · {t("template")} · {plan.template} · SHA-256 {detail.fingerprint}</p>
      <p>{t("definition")} · {detail.idea_id} · SHA-256 {plan.definition}</p>
    </div>
    {plan.source.filed_reference && <p className="break-all text-xs">
      {t("source")} · {plan.source.filed_reference} · {plan.source.snapshot_id}
      {plan.source.origin !== plan.source.snapshot_id && <> · {t("original")} · {plan.source.origin}</>}
      {plan.source.start != null && plan.source.end != null && <> · {span({ start: plan.source.start, end: plan.source.end })}</>}
      {plan.source.cutoff != null && <> · {utc(plan.source.cutoff)}</>}
    </p>}
    {plan.reason && <p>{t("reason")} · {plan.reason}</p>}
    {plan.changes.map((change, i) => <p key={i} className="break-all text-primary">{change}</p>)}
    <p><strong>{t("hypothesis")}</strong> · {plan.hypothesis}</p>
    <p><strong>{t("criteria")}</strong> · {plan.criteria}</p>
    <p className="text-xs text-muted-foreground">{t("scope")} · {evidence.scope}</p>
    <div className="grid gap-3 sm:grid-cols-2">
      {(["support", "against"] as const).map(key => <div key={key} className="space-y-2 border-t pt-2">
        <h4 className="font-medium">{t(key)}</h4>
        {!evidence[key].length && <p>{t("none")}</p>}
        {evidence[key].map((item, i) => <div key={i}>
          <p>{item.text}</p>
          <p className="break-all text-xs text-muted-foreground">
            {[item.source, item.instrument, item.note_id || item.snapshot_id, item.run_id, item.event_id,
              "r" + item.revision, item.available_at, item.line && "L" + item.line].filter(Boolean).join(" · ")}
            {item.after_cutoff && <strong className="text-warning"> · {t("late")}</strong>}
            {evidence.selected?.some(c => c.revision_id === item.revision_id && c.line === item.line && c.text === item.text)
              && <span> · {t("cited")}</span>}
          </p>
          <CitationSource key={item.revision_id + item.identity_hash} item={item} project={project} />
        </div>)}
      </div>)}
    </div>
    {!!evidence.unknown.length && <p>{t("unknown")} · {evidence.unknown.join(" · ")}</p>}
    <h4 className="border-t pt-3 font-medium">{t("conditions")}</h4>
    <details className="break-all text-xs">
      <summary className="cursor-pointer">{t("versions")}</summary>
      <pre className="whitespace-pre-wrap">{JSON.stringify(plan.versions, null, 2)}</pre>
    </details>
    <Parameters plan={plan} />
    <div className="grid gap-3 sm:grid-cols-2">
      {(["A", "B"] as const).map(side => <div className="space-y-1 bg-muted p-2" key={side}>
        <strong>{side} · {t(side === "A" ? "left" : "right")}</strong>
        <p>{plan.rules[side]}</p>
      </div>)}
    </div>
    {Object.entries(plan.rules).map(([key, value]) => key !== "A" && key !== "B" && <p key={key}>{key} · {value}</p>)}
    <h4 className="border-t pt-3 font-medium">{t("inputs")}</h4>
    <div className="grid gap-4 sm:grid-cols-2">
      {plan.markets.map(market => <section key={market.instrument} className="min-w-0 space-y-2 text-xs">
        <strong>{market.instrument}</strong>
        <p className="break-all">{Object.entries(market.rules).map(([k, v]) =>
          k + " " + (typeof v === "object" ? JSON.stringify(v) : v)).join(" · ")}</p>
        {market.inputs.map(input => <p className="break-all" key={input.purpose}>
          {input.purpose} · {span(input)}<br />{input.snapshot_id}<br />
          <span className="text-muted-foreground">SHA-256 {input.checksum}</span>
        </p>)}
        {market.gaps.map((gap, i) => <p className="text-warning" key={i}>{t("gap")} · {gap}</p>)}
      </section>)}
    </div>
    {plan.issues.map((issue, i) => <p key={i} className="text-warning">{issue}</p>)}
    <p className="text-xs text-muted-foreground">{t("warning")}</p>
  </section>;
}

export function Experiments(props: Props) {
  const { t } = useTranslation("experiments");
  const [open, setOpen] = useState(false);
  return <>
    <button type="button" className={button} onClick={() => setOpen(true)}>
      <FlaskConical className="size-4" aria-hidden />{t(props.initial ? "report" : props.source ? "fromReview" : "title")}
    </button>
    {open && createPortal(<Dialog {...props} close={() => setOpen(false)} />, document.body)}
  </>;
}

function Archive({ detail }: { detail: Experiment }) {
  const { t } = useTranslation("experiments");
  const { strategy, report, run_id, original_run_id, difference } = detail;
  return <section className="space-y-3 break-all">
    {original_run_id && <div className="space-y-1 rounded-md border p-3">
      <p>{original_run_id} → {run_id}</p>
      {difference ? <>
        <strong className="text-warning">{t("difference")}</strong>
        <pre className="whitespace-pre-wrap">{JSON.stringify(difference, null, 2)}</pre>
      </> : difference === null && detail.status === "complete" && <strong>{t("matched")}</strong>}
    </div>}
    {strategy && <details>
      <summary className="cursor-pointer font-medium">{t("strategy")}</summary>
      <pre className="max-h-80 overflow-auto whitespace-pre-wrap p-2 text-xs">{JSON.stringify(detail.approval, null, 2)}{"\n"}
        {JSON.stringify(strategy.versions, null, 2)}{"\n"}{JSON.stringify(strategy.parameters, null, 2)}{"\n"}
        SHA-256 {strategy.checksum}{"\n"}{strategy.source}</pre>
    </details>}
    {report && <div className="flex flex-wrap items-start gap-3">
      <details className="min-w-0 flex-1">
        <summary className="cursor-pointer text-xs">{t("report")} · unverified · {detail.report_revision}</summary>
        <pre className="max-h-80 overflow-auto whitespace-pre-wrap p-2">{report}</pre>
      </details>
      <button className={button} onClick={() =>
        downloadBlob(new Blob([report], { type: "text/markdown" }), run_id + ".md")}>{t("download")}</button>
    </div>}
    {!!detail.notes.length && <details>
      <summary className="cursor-pointer">{t("notes")} · {detail.notes.length}</summary>
      <pre className="whitespace-pre-wrap">{JSON.stringify(detail.notes, null, 2)}</pre>
    </details>}
  </section>;
}

function Dialog({ project, source, initial, close }: Props & { close: () => void }) {
  const { t } = useTranslation("experiments");
  const panel = useRef<HTMLDivElement>(null);
  useDialogFocus(true, panel, close, { restore: true });
  const url = "/api/projects/" + encodeURIComponent(project) + "/experiments";
  const [index, setIndex] = useState<Index>();
  const [detail, setDetail] = useState<Experiment>();
  const [selected, setSelected] = useState<Run | undefined>(initial);
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    const abort = new AbortController();
    request<Index>(url, { signal: abort.signal, cache: "no-store" })
      .then(result => { if (!abort.signal.aborted) setIndex(result); })
      .catch(err => { if (!abort.signal.aborted) setError(message(err, t("failure"))); });
    return () => abort.abort();
  }, [url, t]);

  useEffect(() => {
    if (!selected) return;
    const abort = new AbortController();
    read(url, selected, abort.signal)
      .then(result => { if (!abort.signal.aborted) setDetail(result); })
      .catch(err => { if (!abort.signal.aborted) setError(message(err, t("failure"))); });
    return () => abort.abort();
  }, [url, selected, t]);

  const running = busy === "confirm" || busy === "reproduce";
  useEffect(() => {
    if (!detail || !(running || detail.status === "running")) return;
    const abort = new AbortController();
    const task = { ...detail, run_id: running ? undefined : detail.run_id };
    const timer = window.setTimeout(() => {
      read(url, task, abort.signal).then(result => {
        if (abort.signal.aborted || result.fingerprint !== detail.fingerprint) return;
        setDetail(running ? { ...detail, progress: result.progress } : result);
      }).catch(err => { if (!abort.signal.aborted) setError(message(err, t("failure"))); });
    }, 1500);
    return () => { window.clearTimeout(timer); abort.abort(); };
  }, [url, detail, running, t]);

  async function save(action: string, body: object) {
    setBusy(action || "create");
    setError("");
    const target = detail ? url + "/" + encodeURIComponent(detail.experiment_id) + "/" + action : url;
    try {
      const payload = { revision: detail?.revision, fingerprint: detail?.fingerprint, ...body };
      const timeout = ["confirm", "reproduce"].includes(action) ? replayTimeout : undefined;
      const result = await request<Experiment>(target, { method: "POST", body: JSON.stringify(payload) }, timeout);
      const { experiment_id, revision, run_id, question, status } = result;
      const summary = { experiment_id, revision, run_id, question, status };
      setDetail(result);
      setSelected(undefined);
      setIndex(previous => previous && ({ ...previous, experiments: [summary, ...previous.experiments.filter(item =>
        keyOf(item) !== keyOf(result) && (action !== "confirm" || !detail || keyOf(item) !== keyOf(detail)))] }));
      setEditing(false);
      return true;
    } catch (err) {
      setError(message(err, t("failure")));
      return false;
    } finally {
      setBusy("");
    }
  }

  const current = detail ?? selected;
  const archived = !!detail && index?.experiments.some(item => item.experiment_id === detail.experiment_id && item.revision > detail.revision);
  return <div className="fixed inset-0 z-[90] grid grid-cols-1 grid-rows-1 place-items-center bg-scrim/40 p-2 sm:p-6">
    <div role="dialog" ref={panel} aria-modal="true" aria-label={t("title")}
      className="flex max-h-full w-full max-w-5xl flex-col overflow-hidden rounded-xl border bg-background text-foreground shadow-xl">
      <header className="flex items-center gap-3 border-b p-3">
        <h2 className="me-auto font-semibold">{t("title")}</h2>
        {index && !!index.experiments.length && <select className="min-w-0 max-w-[55%] rounded-md border bg-background p-2 text-sm"
          value={current ? keyOf(current) : ""} disabled={!!busy} aria-label={t("history")} onChange={event => {
            setDetail(undefined);
            setEditing(false);
            setError("");
            setSelected(index.experiments.find(item => keyOf(item) === event.target.value));
          }}>
          <option value="">{t("create")}</option>
          {index.experiments.map(item => <option key={keyOf(item)} value={keyOf(item)}>
            r{item.revision} · {item.status} · {item.run_id ?? item.experiment_id} · {item.question}
          </option>)}
        </select>}
        <button type="button" aria-label={t("close")} onClick={close} className={button}><X className="size-4" aria-hidden /></button>
      </header>
      <div className="space-y-3 overflow-y-auto overscroll-contain p-4 text-sm">
        {error && <p role="alert" className="text-warning">{error}</p>}
        {((!index || selected && !detail) && !error || busy) && <progress />}
        {index && (!selected || detail) && <fieldset disabled={!!busy} className="min-w-0 space-y-4">
          {!detail || editing ? <Draft source={detail ? undefined : source} edit={detail?.plan} cancel={() => setEditing(false)}
            choices={index.choices} save={body => save(detail ? "revise" : "", body)} /> : <>
            <p className="break-all text-xs text-muted-foreground">{detail.experiment_id} · r{detail.revision} · {detail.status} · {detail.run_id}
              {archived && <> · {t("archived")}</>}</p>
            {detail.run_id ? <>
              <Archive detail={detail} />
              <details><summary className="cursor-pointer font-medium">{t("plan")}</summary><Plan detail={detail} project={project} /></details>
            </> : <Plan detail={detail} project={project} />}
            <div className="flex flex-wrap gap-2">
              {detail.status === "draft" && !archived && <>
                <button className={primary} disabled={!!detail.plan.issues.length || detail.plan.markets.length !== 2}
                  onClick={() => save("confirm", { confirm: true })}>{t("confirm")}</button>
                <button className={button} onClick={() => save("discard", {})}>{t("discard")}</button>
              </>}
              {detail.run_id && <>
                {detail.status === "complete" && <button className={primary} onClick={() =>
                  save("reproduce", { run_id: detail.run_id })}>{t("reproduce")}</button>}
                <button className={button} onClick={() => save("restore", { run_id: detail.run_id })}>{t("restore")}</button>
              </>}
              {!archived && !["running", "discarded"].includes(detail.status) &&
                <button className={button} onClick={() => setEditing(true)}>{t("edit")}</button>}
            </div>
            <div role="status" className="flex flex-wrap gap-3" aria-label={t("progress")}>
              {running && <strong>{t("waiting")}</strong>}
              {Object.entries(detail.progress).map(([key, value]) => <p key={key}>{key} · {value}</p>)}
            </div>
            {detail.run_id && <ExperimentReport key={keyOf(detail)} detail={detail}
              url={url + "/" + encodeURIComponent(detail.experiment_id)} saveNote={body => save("notes", body)} />}
          </>}
        </fieldset>}
      </div>
    </div>
  </div>;
}
