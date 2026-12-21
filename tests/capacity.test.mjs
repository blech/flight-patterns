import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { capacity, REF_WLU, WEIGHT_STEPS, weights } from "../web/capacity.js";

const table = JSON.parse(readFileSync(new URL("../web/capacity.json", import.meta.url)));
const cap = (type, airline = "XXX") => capacity(table, type, airline);

test("bigger aircraft carry more", () => {
  const order = ["E75L", "A320", "B752", "B763", "B77W", "A388"].map((t) => cap(t));
  assert.deepEqual(order, order.slice().sort((a, b) => a - b));
  assert.ok(cap("A388") > 3 * cap("A320"));
});

test("a freighter by its airline, or by its type unless the airline flies it with passengers", () => {
  assert.ok(cap("B763", "UPS") > cap("B763", "DAL"));
  assert.ok(cap("B77L", "QTR") > cap("B77L", "ACA"));
  assert.ok(cap("B748", "UPS") > cap("B748", "DLH"));
});

test("an unknown type is average, one not in the table small", () => {
  assert.equal(cap(null), REF_WLU);
  assert.ok(cap("GLF5") < cap("E145"));
});

test("weights: a byte a flight, unknown types and airlines included", () => {
  const fl = { n: 3, dicts: { types: ["B748", "GLF5"], airlines: ["UPS"] }, columns: { type: [0, -1, 1], airline: [0, -1, -1] } };
  const w = weights(table, fl);
  assert.equal(w[1], WEIGHT_STEPS);
  assert.ok(w[0] > 5 * WEIGHT_STEPS && w[0] < 255);
  assert.ok(w[2] >= 1 && w[2] < WEIGHT_STEPS / 4);
});
