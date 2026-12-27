import { compareBars, type Reading } from "../evidence";

const one = { time: 0, open: "100", high: "103", low: "98", close: "101", volume: "0.12" };
const two = { time: 60_000, open: "101", high: "102", low: "99", close: "100", volume: "0.05" };
const expected = [one, two];

it.each<[string, Reading[], string]>([
  ["shifted minute", [{ ...one, time: 60000 }, two], "time"],
  ["missing bar", [one], "time"],
  ["extra bar", [one, two, { ...two, time: 120000 }], "time"],
  ["duplicate", [one, one, two], "time"],
  ["tick error", [one, { ...two, close: "100.1" }], "close"],
  ["abbreviated", [one, { ...two, volume: "50m" }], "volume"],
  ["precision loss", [one, { ...two, volume: "0.050000000000000001" }], "volume"],
])("diagnoses %s against independent expectations", (_scenario, broken, field) => {
  const mismatch = compareBars("S1", expected, expected, expected, broken);
  expect(mismatch).toMatchObject({ snapshot: "S1", field });
});

it("rejects a shared error and reports the first field with all observed values", () => {
  const wrong = [one, { ...two, close: "100.1" }];
  expect(compareBars("S1", expected, wrong, wrong, wrong)).toEqual({
    snapshot: "S1", time: 60000, field: "close", expected: "100", vibe: "100.1", engine: "100.1", vela: "100.1",
  });
  expect(compareBars("S1", expected, expected, expected, [one, { ...two, close: "100.00" }])).toBeNull();
});
