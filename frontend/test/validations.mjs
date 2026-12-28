// Synthetic, local P4 acceptance. A fourth argument (validation_id/revision)
// opens an existing review read-only after an interrupted browser session.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { chromium } from "playwright-core";

const [url, source, inputs, resume] = process.argv.slice(2);
const { origin, hostname, pathname } = new URL(url);
assert(["localhost", "127.0.0.1"].includes(hostname) && pathname.startsWith("/projects/"));
const p3 = JSON.parse(readFileSync(source, "utf8"));
const { criteria, windows, holdout } = JSON.parse(readFileSync(inputs, "utf8"));
const browser = await chromium.launch({ channel: "chrome" });
const page = await browser.newPage({ locale: "en-US", viewport: { width: 1440, height: 1080 }, serviceWorkers: "block" });
const errors = [], actions = [];
page.on("pageerror", error => errors.push(error.message));
page.setDefaultTimeout(45000);
await page.route("**/*", route => {
  const request = route.request();
  const target = new URL(request.url());
  if (target.origin !== origin) return route.abort();
  if (target.pathname.includes("/validations") && request.method() === "POST") {
    const action = target.pathname.split("/").at(-1);
    if (resume && action !== "check") return route.abort();
    actions.push(action);
  }
  return route.continue();
});

const button = (host, name) => host.getByRole("button", { name, exact: true });
const panel = page.getByRole("dialog", { name: "Strategy review" });
const history = panel.getByLabel("Validation revisions");
const stage = key => panel.locator('[data-stage="' + key + '"]');
const confirm = "Confirm criteria and validate";
const lock = "Lock roster and activate holdout";

async function draft() {
  await button(page, "Offline experiments").click();
  const archive = page.getByRole("dialog", { name: "Offline experiments" });
  await archive.getByLabel("Plans and runs").selectOption([p3.experiment_id, p3.revision, p3.run_id].join("/"));
  await button(archive, "Start validation").click();
  const { regimes, parameter, recovery_required, ...values } = criteria;
  for (const [key, value] of Object.entries({ ...values, ...regimes })) {
    await panel.locator('input[name="' + key + '"]').fill(String(value));
  }
  await panel.locator('[name="parameter"]').selectOption(parameter);
  await panel.locator('[name="recovery_required"]').setChecked(recovery_required);
  for (const item of windows) await panel.locator('input[name="windows"][value="' + item.id + '"]').check();
  await panel.locator('[name="holdout"]').selectOption(holdout.id);
  await panel.getByLabel("Reason for revision").fill("独立合成验收，预先锁定计分要求。");
  await button(panel, "Save revision").click();
  await button(panel, confirm).waitFor();
  assert.equal(await stage("rolling").count(), 0);
  assert.equal(await stage("final").count(), 0);
  console.error("P4", await history.inputValue());
  await button(panel, confirm).click();
  await button(panel, lock).waitFor({ timeout: 3_600_000 });
  assert.equal(await stage("rolling").locator("[data-scenario]").count(), 36);
  assert.equal(await stage("rolling").locator('[data-verdict="pass"]').count(), 2);
  assert.equal(await stage("final").count(), 0);
  assert.equal(await panel.locator("select[name=holdout]:enabled").count(), 0);
  assert.deepEqual(actions, ["validations", "revise", "confirm"]);
  await button(panel, lock).click();
}

async function replay() {
  const eth = stage("final").locator('[data-base="ETH"]');
  await eth.locator('[data-scenario="original"]').click();
  const trough = button(eth, "Vela · A · Trough");
  const time = Number(await trough.getAttribute("data-time"));
  assert.equal(time, holdout.start + 302 * 60_000);
  await trough.click();
  const chart = page.getByRole("dialog", { name: "Vela · ETH" });
  const candle = new Date(time - 60_000).toISOString().replace("T", " ").replace(".000Z", "Z");
  const output = chart.locator('output[aria-label="Vela"]').filter({ hasText: candle });
  await output.waitFor();
  const values = (await output.textContent()).split(" · ").slice(1).map(Number);
  assert.deepEqual(values, [101, 101, 97.9, 101, 600]);
  const snapshot_id = await chart.locator("[data-snapshot]").getAttribute("data-snapshot");
  assert(snapshot_id);
  await button(chart, "Back to report").click();
  return { time, candle, snapshot_id };
}

async function inspect() {
  const final = stage("final");
  await final.waitFor({ timeout: resume ? 45000 : 3_600_000 });
  assert.equal(await final.locator("[data-scenario]").count(), 2);
  await final.locator('[data-base="BTC"][data-verdict="pass"]').waitFor();
  await final.locator('[data-base="ETH"][data-verdict="fail"]').waitFor();
  const [validation_id, revision] = (await history.inputValue()).split("/");
  const evidence = await replay();
  for (const [base, allowed] of [["BTC", true], ["ETH", false]]) {
    await button(panel, base + " · Check P5 eligibility").click();
    await panel.getByRole("status").filter({ hasText: allowed ? "Allowed" : "Denied" }).waitFor();
  }
  const file = page.waitForEvent("download");
  await button(panel, "Export review").click();
  const review = JSON.parse(readFileSync(await (await file).path(), "utf8"));
  assert.equal(review.validation_id, validation_id);
  assert.equal(review.revision, Number(revision));
  assert.equal(review.source.run_id, p3.run_id);
  assert.deepEqual(review.criteria, criteria);
  assert.deepEqual(review.roster, ["BTC", "ETH"]);
  assert.deepEqual(review.final.verdicts, { BTC: "pass", ETH: "fail" });
  assert(review.receipt && review.report_revision);
  await panel.locator("summary").filter({ hasText: "Revisions" }).click();
  await panel.getByLabel("Find by snapshot ID").fill(evidence.snapshot_id);
  await button(panel, "Search").click();
  await panel.getByText(review.report_revision, { exact: false }).first().waitFor();
  assert.deepEqual(errors, []);
  assert.deepEqual(actions, [...(resume ? [] : ["validations", "revise", "confirm", "final"]), "check", "check"]);
  const { receipt, report_revision, approval, final_approval } = review;
  console.log(JSON.stringify({ validation_id, revision: Number(revision), receipt, report_revision, approval, final_approval,
    verdicts: review.final.verdicts, evidence, actions }));
}

try {
  await page.goto(url);
  if (resume) {
    await button(page, "Strategy review").click();
    await history.selectOption(resume);
  } else await draft();
  await inspect();
} catch (error) {
  console.error(errors, actions, (await page.locator('[role="alert"], [role="status"]').allTextContents()).slice(-6));
  throw error;
} finally {
  await browser.close();
}
