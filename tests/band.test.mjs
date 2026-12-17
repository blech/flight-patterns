import test from "node:test";
import assert from "node:assert/strict";
import { ALT_TOP, bandParam, bandText, inBand, parseBand } from "../web/band.js";

test("the address form: a floor and an optional ceiling, in feet", () => {
  assert.deepEqual(parseBand("0-10000"), [0, 10000]);
  assert.deepEqual(parseBand("20000-"), [20000, Infinity]);
  assert.equal(parseBand(""), null);
  assert.equal(parseBand(null), null);
  assert.equal(parseBand("0-"), null);           // the whole range is no band
  assert.equal(parseBand("high"), null);
  assert.deepEqual(parseBand("30000-10000"), [10000, 30000]);
  assert.deepEqual(parseBand("1234-9999999"), [1000, Infinity]);  // to the slider's steps, the top meaning no ceiling
  assert.equal(bandParam([0, 10000]), "0-10000");
  assert.equal(bandParam([20000, Infinity]), "20000-");
  assert.equal(bandParam(null), null);
});

test("the slider's values make a band, or none at its full range", () => {
  assert.equal(bandParam(parseBand(`0-${ALT_TOP}`)), null);
  assert.deepEqual(parseBand(`5000-${ALT_TOP}`), [5000, Infinity]);
});

test("the readout", () => {
  assert.equal(bandText(null), "Any altitude");
  assert.equal(bandText([0, 10000]), "0–10,000 ft");
  assert.equal(bandText([20000, Infinity]), "20,000 ft and up");
  assert.equal(bandText([12500, 24000]), "12,500–24,000 ft");
});

test("the part of a segment inside a band", () => {
  assert.deepEqual(inBand(0, 40000, [0, 10000]), [0, 0.25]);
  assert.deepEqual(inBand(40000, 0, [0, 10000]), [0.75, 1]);
  assert.deepEqual(inBand(0, 40000, [20000, Infinity]), [0.5, 1]);
  assert.deepEqual(inBand(35000, 35000, [20000, Infinity]), [0, 1]);
  const [g0, g1] = inBand(35000, 35000, [0, 10000]);
  assert.ok(g0 > g1);
  const [h0, h1] = inBand(30000, 40000, [0, 10000]);
  assert.ok(h0 > h1);
});
