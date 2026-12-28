// Local P3 acceptance. Prices and quantities are from the worked example, never the response.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { chromium } from "playwright-core";

const [url, file] = process.argv.slice(2);
const { origin, hostname, searchParams, pathname } = new URL(url);
assert(["localhost", "127.0.0.1"].includes(hostname) && pathname.startsWith("/projects/") && searchParams.has("note"));
const snapshots = JSON.parse(readFileSync(file, "utf8"));
const browser = await chromium.launch({ channel: "chrome" });
const page = await browser.newPage({ locale: "en-US", viewport: { width: 1440, height: 1080 }, serviceWorkers: "block" });
const errors = [], actions = [];
page.on("pageerror", error => errors.push(error.message));
page.setDefaultTimeout(45000);
await page.route("**/*", route => {
  const req = route.request();
  const target = new URL(req.url());
  if (target.origin !== origin) return route.abort();
  if (req.method() === "POST" && target.pathname.includes("/experiments")) actions.push(target.pathname.split("/").at(-1));
  return route.continue();
});

const review = page.getByRole("dialog", { name: "View data evidence" });
const panel = page.getByRole("dialog", { name: "Offline experiments" });
const history = panel.getByLabel("Plans and runs");
const question = "对同一组短线信号，三档挂单能否在不降低目标数量完成率的前提下降低每万元入场手续费？";
const button = (host, name) => host.getByRole("button", { name, exact: true });
const pick = base => panel.getByLabel(base + "-USDT-SWAP.OKX", { exact: true });
const result = base => panel.locator('[data-comparison="' + base + '"]');

async function exportReport() {
  const download = page.waitForEvent("download");
  await button(panel, "Export report").click();
  return readFileSync(await (await download).path());
}

async function checkTable(base) {
  const report = result(base);
  await report.getByText("本批样本不支持", { exact: true }).waitFor({ timeout: 120000 });
  const paired = report.getByRole("table", { name: base + " · Matched entries" });
  const whole = report.getByRole("table", { name: base + " · Full period" });
  const cells = (table, key) => table.locator('tr[data-metric="' + key + '"] td').allTextContents();
  assert.deepEqual(await cells(paired, "quantity"), ["16", "30", "-14"]);
  assert.deepEqual(await cells(paired, "planned"), ["30", "30", "0"]);
  assert.deepEqual(await cells(paired, "fee_per_10000"), ["1.4", "4", "-2.6"]);
  assert.deepEqual(await cells(whole, "funding"), ["-0.16", "-0.3", "0.14"]);
  assert.deepEqual(await cells(whole, "difference"), ["0", "0", "0"]);
}

async function checkReplay() {
  await result("BTC").locator("[data-anomaly]").filter({ hasText: "部分成交后撤余" }).first().click();
  const chart = page.getByRole("dialog", { name: "Vela · BTC" });
  const step = chart.locator('[aria-current="step"]');
  const current = () => step.evaluate(node => ({ ...node.dataset }));
  await step.waitFor();
  const first = await current();
  await button(chart, "Signal").click();
  assert.equal((await current()).kind, "signal");
  const signal = Date.parse("2026-01-02T05:00:00Z");
  assert.equal(Number((await current()).time), signal);
  const fills = {};
  for (let i = 0; i < 80; i++) {
    const event = await current();
    if (event.kind === "fill" && !fills[event.arm]) {
      const active = event.arm === "B";
      assert.equal(Number(event.time), signal + (active ? 2 : 3) * 60000);
      const wanted = active ? "2026-01-02 05:01:00Z" : "2026-01-02 05:02:00Z";
      const output = chart.locator('output[aria-label="Vela"]').filter({ hasText: wanted });
      await output.waitFor();
      assert.equal(await chart.locator("[data-snapshot]").getAttribute("data-snapshot"), snapshots.BTC);
      const [time, ...values] = (await output.textContent()).split(" · ");
      assert.equal(time, wanted);
      assert.deepEqual(values.map(Number), active ? [101, 101, 101, 101, 600] : [101, 101, 99.5, 101, 80]);
      fills[event.arm] = { ...event, candle: wanted };
    }
    if (fills.A && fills.B) break;
    await button(chart, "Next event").click();
  }
  assert(fills.A && fills.B);
  await button(chart, "First difference").click();
  assert.deepEqual(await current(), first);
  await button(chart, "Jump to anomaly").click();
  const anomaly = await current();
  assert.equal(anomaly.kind, "cancel");
  assert.equal(anomaly.arm, "A");
  assert.equal(await step.getByText("quantity 4", { exact: true }).count(), 1);
  await chart.getByLabel("Review note").fill("第二档只成交 6，撤余 4。核对同信号市价委托。");
  await button(chart, "Save note").click();
  await chart.getByText("Note saved", { exact: true }).waitFor();
  await button(chart, "Back to report").click();
  return { first, fills, anomaly };
}

try {
  await page.goto(url);
  await button(page, "View data evidence").click();
  await review.getByLabel("Instrument and snapshot").selectOption(snapshots.ETH);
  await review.locator('[data-snapshot="' + snapshots.ETH + '"]').waitFor();
  await button(review, "Draft offline experiment").click();
  assert.equal(await pick("ETH").inputValue(), snapshots.ETH);
  assert.equal(await pick("BTC").inputValue(), "");
  await panel.getByLabel("Research question").fill(question);
  await button(panel, "Draft plan").click();
  await panel.getByText("Counterevidence", { exact: true }).waitFor();
  assert(await button(panel, "Confirm and backtest offline").isDisabled());
  await button(panel, "Edit plan").click();
  const cancel = await button(panel, "Cancel").boundingBox();
  const save = await button(panel, "Save revision").boundingBox();
  assert(cancel && save && cancel.x + cancel.width < save.x, "Revision actions must be separated");
  for (const base of ["BTC", "ETH"]) await pick(base).selectOption(snapshots[base]);
  await panel.getByLabel("Reason for revision").fill("补选相同开发区间的 BTC 合约，保持共同条件。");
  await button(panel, "Save revision").click();
  await button(panel, "Confirm and backtest offline").click();
  for (const base of ["BTC", "ETH"]) await checkTable(base);
  const original = await history.inputValue();
  const [experiment_id, revision, run_id] = original.split("/");
  assert.equal(revision, "2");
  const before = await exportReport();
  assert(before.toString().includes(run_id));
  const evidence = await checkReplay();
  await button(panel, "Reproduce this version").click();
  await panel.getByText("Business results match", { exact: true }).waitFor({ timeout: 120000 });
  const replay_id = (await history.inputValue()).split("/")[2];
  assert(replay_id && replay_id !== run_id);
  for (const base of ["BTC", "ETH"]) await checkTable(base);
  await history.selectOption(original);
  assert.deepEqual(await exportReport(), before);
  assert.deepEqual(actions, ["experiments", "revise", "confirm", "notes", "reproduce"]);
  assert.deepEqual(errors, []);
  await button(panel, "Close").click();
  assert.equal(await review.getByLabel("Instrument and snapshot").inputValue(), snapshots.ETH);
  console.log(JSON.stringify({ experiment_id, revision, run_id, replay_id, evidence, differences: 0, export: "unchanged" }));
} catch (error) {
  console.error(errors, actions, (await page.locator('[role="alert"], [role="status"]').allTextContents()).slice(-6));
  throw error;
} finally {
  await browser.close();
}
