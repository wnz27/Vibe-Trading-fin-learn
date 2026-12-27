// Run only after the independent native audit. These UI fault cases never post any data.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { chromium } from "playwright-core";

const [url, file] = process.argv.slice(2);
const local = new URL(url);
assert.equal(local.hostname, "127.0.0.1");
const { experiment_id, run_id } = JSON.parse(readFileSync(file, "utf8"));
const browser = await chromium.launch({ channel: "chrome" });
try {
  const page = await browser.newPage({ locale: "en-US", serviceWorkers: "block" });
  await page.route("**/*", route => {
    const request = route.request();
    if (request.method() !== "GET" || new URL(request.url()).origin !== local.origin) return route.abort();
    return route.continue();
  });
  await page.goto(url);
  await page.getByRole("button", { name: "View data evidence" }).waitFor();
  for (const scenario of ["unexpected", "empty"]) {
    await page.evaluate(async args => {
      const { openReplay } = await import("/test/experiment-replay.fixture.tsx");
      await openReplay(...args);
    }, ["/api" + local.pathname + "/experiments/" + experiment_id, run_id, scenario]);
    const chart = page.getByRole("dialog", { name: "Vela · BTC" });
    const step = chart.locator('[aria-current="step"]');
    await step.waitFor();
    const click = name => chart.getByRole("button", { name, exact: true }).click();
    assert.equal(await chart.locator('[data-kind="fill"]').count(), 0);
    if (scenario === "unexpected") {
      await click("Jump to anomaly");
      assert.match(await step.textContent(), /A #14.*role taker/);
      await chart.locator('output[aria-label="Vela"]').filter({ hasText: "2026-01-02 05:02:00Z" }).waitFor();
      await click("First difference");
      assert.equal(await step.getAttribute("data-sequence"), "4");
    } else {
      assert.equal(await step.getAttribute("data-kind"), "signal");
      await click("Next event");
      await click("Next event");
      assert.match(await step.textContent(), /A #3.*busy/);
      await click("Next event");
      assert.match(await step.textContent(), /B #3.*insufficient_margin/);
      assert.equal(await chart.locator('[data-kind="fill"]').count(), 0);
      await chart.locator('output[aria-label="Vela"]').filter({ hasText: "2026-01-02 04:59:00Z" }).waitFor();
    }
    await click("Back to report");
    console.log(scenario, "passed");
  }
} finally {
  await browser.close();
}
