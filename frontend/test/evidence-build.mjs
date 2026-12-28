// Run from frontend after npm run build. Serve only the local production modules.
import assert from "node:assert/strict";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { chromium } from "playwright-core";

const version = name => JSON.parse(readFileSync(join("node_modules", name, "package.json"), "utf8")).version;
assert.equal(version("vela-source"), version("@luxalgo/vela"), "Vela runtime and declarations must match");

const assets = join(process.argv[2] ?? "dist", "assets");
const scripts = readdirSync(assets).filter(name => name.endsWith(".js"));
const entry = scripts.find(name => name.startsWith("evidenceChart-"));
assert(entry, "The evidence chart must remain a separate lazy import");
for (const file of scripts) {
  const size = statSync(join(assets, file)).size;
  assert(size <= 500_000, file + " exceeded the 500 kB budget: " + size);
}

const browser = await chromium.launch({ channel: "chrome" });
try {
  const page = await browser.newPage({ serviceWorkers: "block" });
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  const origin = "http://127.0.0.1";
  await page.route("**/*", route => {
    const url = new URL(route.request().url());
    if (url.origin !== origin) return route.abort();
    if (url.pathname === "/") return route.fulfill({ contentType: "text/html", body: '<div id="chart" style="height:280px"></div>' });
    const name = url.pathname.slice(1);
    return scripts.includes(name) ? route.fulfill({ path: join(assets, name) }) : route.abort();
  });
  await page.goto(origin);
  const bars = [100, 102].map((close, i) => ({
    time: 1767312000000 + i * 60000, open: 101, high: 103, low: 99, close, volume: 12 + i,
  }));
  const frame = await page.evaluate(async ({ entry, bars }) => {
    const { evidenceChart } = await import("/" + entry);
    const view = { instrument: { id: "BTC-USDT-SWAP.OKX" }, series: { interval: "1m", price_type: "trade" }, gaps: [] };
    const rendered = Promise.withResolvers();
    const chart = evidenceChart(document.getElementById("chart"), view, bars, frame => {
      if (frame.length) rendered.resolve(frame);
    });
    try {
      const ready = chart.ready().then(() => chart.renderer.set({ timezone: "UTC", indicatorValues: false }));
      const timeout = new Promise((_, reject) => setTimeout(() => reject(new Error("No Vela frame")), 8000));
      const [, frame] = await Promise.race([Promise.all([ready, rendered.promise]), timeout]);
      return frame;
    } finally {
      chart.destroy();
    }
  }, { entry, bars });
  assert.deepEqual(errors, []);
  assert.deepEqual(frame, bars);
  console.log("All production scripts within 500 kB. Vela rendered both candles with exact OHLCV.");
} finally {
  await browser.close();
}
