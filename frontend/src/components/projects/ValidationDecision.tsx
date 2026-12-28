import { useState } from "react";
import { useTranslation } from "react-i18next";
import { request } from "@/lib/api";
import { downloadBlob } from "@/lib/download";
import type { Admission, Base, Detail, Qualification } from "@/lib/validations";

type Props = { detail: Detail; url: string; write: (action: string, body: object) => void };
const button = "rounded-md border px-3 py-1.5 hover:bg-muted disabled:opacity-50";
const field = "min-w-0 flex-1 rounded-md border bg-background p-2";

function QualificationActions({ base, status, submit }: {
  base: Base; status: Qualification["status"]; submit: (next: string, reason: string) => void;
}) {
  const { t } = useTranslation("validations");
  const [reason, setReason] = useState("");
  const [withdrawing, withdraw] = useState(false);
  if (status !== "active" && status !== "suspended") return null;
  const action = status === "active" ? "suspend" : "resume";
  const change = (next: string) => submit(next, reason.trim());
  return <div className="flex flex-wrap gap-2">
    <input className={field} required maxLength={200} aria-label={base + " · " + t("decisionReason")}
      placeholder={t("decisionReason")} value={reason} onChange={event => setReason(event.target.value)} />
    {withdrawing ? <>
      <button className={button} onClick={() => withdraw(false)}>{t("cancel")}</button>
      <button className={button + " text-warning"} disabled={!reason.trim()} onClick={() => change("revoke")}>{t("permanent")}</button>
    </> : <>
      <button className={button} disabled={!reason.trim()} onClick={() => change(action)}>{t(action)}</button>
      <button className={button} disabled={!reason.trim()} onClick={() => withdraw(true)}>{t("revoke")}</button>
    </>}
  </div>;
}

function checkedAdmission(value: Admission, review: Detail) {
  if (typeof value.allowed !== "boolean" || typeof value.reason !== "string" || typeof value.status !== "string") {
    throw new Error("Invalid admission");
  }
  if (value.allowed && (value.status !== "active" || !value.report_revision || value.report_revision !== review.report_revision)) {
    throw new Error("Mismatched admission");
  }
  return value;
}

function AdmissionResult({ result }: { result: Admission }) {
  const { t } = useTranslation("validations");
  return <p role="status" className={result.allowed ? "text-primary" : "text-warning"}>
    {t(result.allowed ? "allow" : "deny")} · {result.reason} · {result.status} · {result.report_revision}
  </p>;
}

function Eligibility({ detail, url, write, base }: Props & { base: Base }) {
  const { t } = useTranslation("validations");
  const qualification = detail.qualifications[base];
  const [verifying, verify] = useState(false);
  const [answer, setAnswer] = useState<{ review: Detail; value: Admission }>();
  const result = answer?.review === detail && answer.value;

  async function check() {
    setAnswer(undefined);
    verify(true);
    const { revision, receipt, identities } = detail;
    try {
      const value = await request<Admission>(url + "/check", {
        method: "POST", cache: "no-store", body: JSON.stringify({ revision, receipt, ...identities[base] }),
      });
      setAnswer({ review: detail, value: checkedAdmission(value, detail) });
    } catch {
      setAnswer({ review: detail, value: { allowed: false, status: "", reason: t("failure") } });
    } finally {
      verify(false);
    }
  }

  function change(next: string, reason: string) {
    setAnswer(undefined);
    write("qualification", { base, action: next, reason });
  }

  return <fieldset disabled={verifying} className="min-w-0 space-y-2 rounded-md border p-3">
    <p className="break-all font-medium">{detail.identities[base].instrument} · {detail.identities[base].path_id}
      {" · "}{t(qualification?.status ?? "none")}</p>
    <button className={button} onClick={check}>{base} · {t("check")}</button>
    {verifying && <progress className="block" />}
    {result && <AdmissionResult result={result} />}
    {qualification && <>
      <QualificationActions base={base} status={qualification.status} submit={change} />
      {qualification.history.map((item, i) => <p className="break-all text-xs" key={i}>
        {item.time} · {item.owner} · {item.before} → {item.after} · {item.reason}
      </p>)}
    </>}
  </fieldset>;
}

function exportReport({ qualifications: _, notes: __, ...review }: Detail) {
  downloadBlob(new Blob([JSON.stringify(review, null, 2)], { type: "application/json" }),
    review.validation_id + "-r" + review.revision + ".json");
}

export function ValidationDecision(props: Props) {
  const { t } = useTranslation("validations");
  const { detail, write } = props;
  return <section className="space-y-3 border-t pt-3">
    <h3 className="font-semibold">{t("eligibility")}</h3>
    <p className="text-xs">{t("eligibilityScope")}</p>
    <p className="break-all font-mono text-xs">{detail.report_revision} · {detail.receipt}</p>
    <div className="grid gap-2 lg:grid-cols-2">
      {(Object.keys(detail.identities) as Base[]).map(base =>
        <Eligibility {...props} key={base + detail.qualifications[base]?.status} base={base} />)}
    </div>
    <button className={button} onClick={() => exportReport(detail)}>{t("export")}</button>
    <h4 className="font-medium">{t("notes")} · {detail.notes.length}</h4>
    {detail.notes.map((note, i) => <p className="break-all text-xs" key={i}>{note.time} · {note.text}</p>)}
    <form key={detail.notes.length} className="flex gap-2" onSubmit={event => {
      event.preventDefault();
      const text = String(new FormData(event.currentTarget).get("text")).trim();
      if (text) write("notes", { text });
    }}>
      <input required className={field} maxLength={500} aria-label={t("note")} name="text" />
      <button className={button}>{t("append")}</button>
    </form>
  </section>;
}
