// Browser-only fault cases. Keep synthetic events outside the report and published ledger.
import { createRoot } from "react-dom/client";
import { ExperimentReplay } from "@/components/projects/ExperimentReplay";
import type { Experiment, Path } from "@/lib/experiments";
import { request } from "@/lib/api";

export async function openReplay(url: string, run: string, scenario: "unexpected" | "empty") {
  const detail = await request<Experiment>(url + "?revision=2&run_id=" + run);
  const paths = [detail.paths["BTC-A"], detail.paths["BTC-B"]];
  const instrument = "BTC-USDT-SWAP.OKX";
  const input = detail.plan.markets.find(m => m.instrument === instrument)?.inputs.find(i => i.purpose === "trade");
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  const close = () => { root.unmount(); host.remove(); };
  const signal = paths[0].events.find(e => e.kind === "signal")!;
  const first = paths[0].events.find(e => e.kind === "plan")!;
  const fill = paths[0].events.find(e => e.kind === "fill")!;
  const fault = (path: Path) => {
    if (scenario === "unexpected") return path.arm === "B" ? path :
      { ...path, events: path.events.map(e => e === fill ? { ...e, role: "taker" } : e) };
    return { ...path, events: [signal, { kind: "skip", sequence: 3, signal_id: signal.signal_id,
      time: signal.time, reason: path.arm === "A" ? "busy" : "insufficient_margin" }] };
  };
  const target = scenario === "empty" ? { signal: signal.signal_id } : {
    signal: signal.signal_id, arm: "A", time: first.time, sequence: first.sequence,
    anomaly: { signal_id: signal.signal_id!, arm: "A", time: fill.time, sequence: fill.sequence,
      first_arm: "A", first_time: first.time, first_sequence: first.sequence, reason: "挂单意外吃单" },
  };
  root.render(<ExperimentReplay base="BTC" paths={paths.map(fault)} instrument={instrument} input={input}
    url={url + "/runs/" + run + "/bars?instrument=" + instrument}
    target={target} close={close} saveNote={async () => false} />);
}
