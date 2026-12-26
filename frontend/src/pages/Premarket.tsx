import { useState } from "react";
import { useTranslation } from "react-i18next";
import { request } from "@/lib/api";

type Props = { projectId: string; refresh: () => Promise<void> };

export function PremarketSetup({ projectId, refresh }: Props) {
  const { t } = useTranslation();
  const [symbols, setSymbols] = useState("");
  const [portfolio, setPortfolio] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");

  async function schedule() {
    setBusy(true);
    setMessage("");
    try {
      await request("/scheduled-runs/premarket", {
        method: "POST",
        body: JSON.stringify({
          project_id: projectId,
          watchlist: symbols.split(/[\s,，]+/).filter(Boolean),
          include_portfolio: portfolio,
        }),
      });
      setMessage(t("scheduled.premarket.saved"));
      await refresh();
    } catch (error) {
      setMessage(String(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <details className="space-y-2 rounded-md border p-3 text-sm">
      <summary className="cursor-pointer font-medium">{t("scheduled.premarket.title")}</summary>
      <p className="text-xs text-muted-foreground">{t("scheduled.premarket.hint")}</p>
      <label className="block">
        {t("scheduled.premarket.symbols")}
        <input className="mt-1 w-full rounded-md border bg-background px-2.5 py-1.5" disabled={busy}
          value={symbols} placeholder="600519.SH, AAPL.US"
          onKeyDown={e => { if (e.key === "Enter") e.preventDefault(); }}
          onChange={e => { setSymbols(e.target.value); setMessage(""); }} />
      </label>
      <label className="flex items-center gap-1">
        <input type="checkbox" disabled={busy} checked={portfolio}
          onChange={e => { setPortfolio(e.target.checked); setMessage(""); }} />
        {t("scheduled.premarket.portfolio")}
      </label>
      <button type="button" disabled={busy} className="rounded-md border px-2.5 py-1.5 text-xs hover:bg-muted disabled:opacity-50"
        onClick={() => void schedule()}>{t("scheduled.premarket.enable")}</button>
      {message && <p role="status">{message}</p>}
    </details>
  );
}
