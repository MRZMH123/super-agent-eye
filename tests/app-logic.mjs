import { test } from "node:test";
import assert from "node:assert/strict";
import { dragRegion, duration, pixelCrop, suggestedRegion } from "../app/common.mjs";
import { daySpan, headReading, timingAssessment } from "../app/work.mjs";

test("reverse drags use raw image bounds including the last source pixel", () => {
  const region = dragRegion({ x: 1.1, y: 1 }, { x: 0.5, y: 0.25 });
  assert.deepEqual(region, { x: 0.5, y: 0.25, width: 0.5, height: 0.75 });
  assert.deepEqual(pixelCrop(region, 640, 480), { x: 320, y: 120, width: 320, height: 360 });
  assert.equal(dragRegion({ x: 0, y: 0 }, { x: .005, y: .005 }), null);
});

test("approximate pointing suggestions stay visible at every corner", () => {
  for (const scene of ["solve", "encyclopedia"]) {
    for (const x of [0, 1]) for (const y of [0, 1]) {
      const region = suggestedRegion({ tip: { x, y }, direction: { x: x ? 1 : -1, y: y ? 1 : -1 } }, scene);
      assert.ok(region.x >= 0 && region.x + region.width <= 1);
      assert.ok(region.y >= 0 && region.y + region.height <= 1);
    }
    assert.equal(suggestedRegion(null, scene), null);
  }
});

test("daily chart clips cross-midnight intervals and rejects empty intervals", () => {
  const day = "2026-11-25";
  assert.deepEqual(daySpan({ start: "2026-11-24T23:00:00", end: day + "T06:00:00" }, day), [0, .25]);
  assert.deepEqual(daySpan({ start: day + "T18:00:00", end: "2026-11-26T01:00:00" }, day), [.75, 1]);
  assert.equal(daySpan({ start: day + "T12:00:00", end: day + "T12:00:00" }, day), null);
  assert.equal(duration(3661.9), "01:01:01");
});

test("only a completed head observation can report a measured zero", () => {
  for (const state of ["waiting", "stale", "locked", "error", "stopped"]) {
    assert.deepEqual(headReading({ headState: state, presenceRatio: 0 }), { state, ratio: null, box: null });
  }
  assert.equal(headReading({ headState: "no_head", presenceRatio: 0 }).ratio, 0);
  assert.equal(headReading({ running: true, headBox: null, presenceRatio: 0 }).ratio, null);
  const box = { x: .2, y: .3, width: .5, height: .46 };
  assert.deepEqual(headReading({ running: true, headBox: box }), { state: "detected", box, ratio: .23 });
});

test("the monitoring rule uses the reported score, current threshold and measured eyes", () => {
  const current = { headState: "detected", presenceRatio: .1199, eyeCount: 0, bonus: 0, score: .1199, threshold: .12 };
  const present = sample => timingAssessment(sample, headReading(sample));
  assert.match(present(current).detail, /未检出眼睛，加 0 个百分点。计时得分 <12%，门槛 12%/);
  assert.match(present(current).status, /^未达标/);
  assert.match(present({ ...current, threshold: .1 }).status, /^已达标/);
  const legacy = { headState: "detected", presenceRatio: .1199, qualifying: true };
  assert.deepEqual(present(legacy), { status: "已达标，正在累计", detail: "" });
  const waiting = present({ headState: "waiting", threshold: .12 });
  assert.ok(!waiting.detail.includes("检测到") && !waiting.detail.includes("计时得分"));
});
