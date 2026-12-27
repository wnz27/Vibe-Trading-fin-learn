// Run against an isolated local project. Never derive expectations from a server response.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { chromium } from "playwright-core";
import { compareBars, utc } from "../src/lib/evidence.ts";

const [url, fixture] = process.argv.slice(2);
const expected = JSON.parse(readFileSync(fixture, "utf8"));
const { origin, hostname, searchParams, pathname } = new URL(url);
assert(["localhost", "127.0.0.1"].includes(hostname), "Local fixture server required");
const reference = searchParams.get("note");
const project = pathname.split("/").at(-1);
const [note, version] = reference.split("@");
assert(expected.length > 0);
const browser = await chromium.launch({ channel: "chrome" });
const page = await browser.newPage({ locale: "en-US", viewport: { width: 1440, height: 1080 }, serviceWorkers: "block" });
const errors = [];
page.on("pageerror", error => errors.push(error.message));
page.setDefaultTimeout(30000);
await page.route("**/*", route => new URL(route.request().url()).origin === origin ? route.continue() : route.abort());
const dialog = page.getByRole("dialog", { name: "View data evidence" });

async function markdown() {
  const result = await page.request.get(`${origin}/api/reports/review/${project}_${note}/export?part=markdown&variant=&version=${version}`);
  assert(result.ok(), `Reports export failed (${result.status()})`);
  return result.body();
}

function parseCandle([timestamp, open, high, low, close, volume]) {
  return { time: Date.parse(timestamp.replace(" ", "T")), open, high, low, close, volume: volume === "N/A" ? null : volume };
}

function parseTimed([timestamp, closeTime, ...values]) {
  return { ...parseCandle([timestamp, ...values]), close_time: Date.parse(closeTime.replace(" ", "T")) };
}

async function checkSelection(panel, sample, index, rows) {
  const { snapshot_id, fill, bars } = sample;
  const output = panel.locator('output[aria-label="Vela"]');
  async function check(bar) {
    // Read immediately after the click, before any new mouse movement over the plot.
    const vela = parseCandle((await output.textContent()).split(" · "));
    const cells = await panel.locator('tbody tr[aria-selected="true"] td').allTextContents();
    assert.equal(compareBars(snapshot_id, [bar], [parseTimed(cells)], [parseTimed(cells.slice(7))], [vela]), null);
  }
  const previous = bars[index - 1];
  const point = rows.find(row => row.time === previous.time);
  await page.mouse.move(point.x, point.y);
  assert.equal(parseCandle((await output.textContent()).split(" · ")).time, previous.time);
  await panel.getByRole("button", { name: `#${fill.sequence} · ${utc(fill.time)} ·` }).click();
  await check(bars[index]);
  await panel.locator("tbody tr").filter({ has: page.locator("td:first-child", { hasText: utc(previous.time) }) })
    .locator("td").first().click();
  await check(previous);
  console.log(JSON.stringify({ fill, candle: bars[index].time, table: previous.time }));
}

async function inspect(sample) {
  const { snapshot_id, instrument, interval, price_type, adjustment, unit, bars } = sample;
  const panel = dialog.locator(`[data-snapshot="${snapshot_id}"]`);
  await panel.waitFor();
  const actual = await panel.evaluate(element => ({ ...element.dataset }));
  assert.deepEqual({ ...actual }, { snapshot: snapshot_id, instrument, interval, priceType: price_type, adjustment, unit });
  const vibe = [], engine = [], vela = [];
  const index = sample.fill ? bars.findIndex(bar => bar.time < sample.fill.time && sample.fill.time <= bar.close_time) : -1;
  if (sample.run_id) assert(index > 0, "Expected a simulated fill and a previous candle");
  for (;;) {
    await panel.locator('output[aria-label="Vela"]').waitFor();
    await panel.getByRole("application").scrollIntoViewIfNeeded();
    const rows = await panel.evaluate(element => {
      const rows = [...element.querySelectorAll("tbody tr")].map(row => [...row.cells].map(cell => cell.textContent));
      const chart = element.querySelector("canvas");
      const output = element.querySelector('output[aria-label="Vela"]');
      const rect = chart.getBoundingClientRect();
      const y = rect.top + rect.height / 2;
      const readings = [];
      // Sweep actual plot pixels. Collapse repeated hover events within one candle only.
      for (let x = rect.left + 1; x < rect.right; x += 2) {
        const hit = document.elementFromPoint(x, y);
        hit.dispatchEvent(new PointerEvent("pointermove", {
          clientX: x, clientY: y, pointerType: "mouse", bubbles: true, composed: true,
        }));
        const values = output.value.split(" · ");
        if (values.length !== 6) continue;
        if (readings.at(-1)?.values[0] !== values[0]) readings.push({ values, x, y });
        readings.at(-1).right = x;
      }
      return { rows, readings };
    });
    const chart = rows.readings.map(({ values, x, y, right }) => ({ ...parseCandle(values), x: (x + right) / 2, y }));
    if (index >= vibe.length && index < vibe.length + rows.rows.length) await checkSelection(panel, sample, index, chart);
    vibe.push(...rows.rows.map(row => parseTimed(row)));
    engine.push(...rows.rows.map(row => parseTimed(row.slice(7))));
    vela.push(...chart);
    const next = panel.getByRole("button", { name: "Next" });
    if (await next.isDisabled()) break;
    await next.click();
  }
  const difference = compareBars(snapshot_id, bars, vibe, engine, vela);
  assert.equal(difference, null, JSON.stringify(difference, (_, value) => value === undefined ? "missing" : value));
  assert.equal(await panel.getByRole("alert").count(), 0, "v2 receipt, sequence or chart mismatch");
  if (sample.run_id) {
    await dialog.locator("summary").filter({ hasText: "Run and frozen inputs" }).click();
    for (const key of ["run_id", "path_id", "freeze_id", "strategy_version"]) {
      const value = await dialog.getByText(key, { exact: true }).evaluate(dt => dt.nextElementSibling.textContent);
      assert.equal(value, sample[key], key);
    }
  }
  console.log(JSON.stringify({ snapshot_id, instrument, interval, unit, start: bars[0].time, last: bars.at(-1).time,
    vibe: vibe.length, engine: engine.length, vela: vela.length, differences: 0 }));
}

try {
  await page.goto(url);
  const before = await markdown();
  await page.getByRole("button", { name: "View data evidence" }).click();
  const picker = dialog.getByRole("combobox", { name: "Instrument and snapshot" });
  for (const [i, sample] of expected.entries()) {
    if (i) await picker.selectOption(sample.snapshot_id);
    await inspect(sample);
  }
  if (expected.length > 1) await dialog.getByRole("button", { name: "Back to original review" }).click();
  await dialog.locator(`[data-snapshot="${expected[0].snapshot_id}"]`).waitFor();
  const link = dialog.getByRole("link", { name: reference, exact: true }).first();
  assert.equal(await link.getAttribute("href"), `${pathname}?note=${encodeURIComponent(reference)}`);
  await link.click();
  await dialog.waitFor({ state: "hidden" });
  assert.deepEqual(await markdown(), before, "Original Markdown changed");
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({ project, reference, exported: "unchanged", run_id: expected[0].run_id }));
} finally {
  await browser.close();
}
