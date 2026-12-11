import { test } from "node:test";
import assert from "node:assert/strict";
import { StablePointing } from "../app/gesture.mjs";

const pose = (x = 0.5, direction = { x: 1, y: 0 }, side = "Right") =>
  ({ handedness: side, tip: { x, y: 0.5 }, direction });

test("continuous pointing stays unlocked at 999 ms and locks at 1000 ms", () => {
  const hold = new StablePointing();
  const check = (x, t) => hold.observe(pose(x), t, 1280, 720).locked;
  assert.equal(check(.500, 0), false);
  assert.equal(check(.501, 250), false);
  assert.equal(check(.499, 500), false);
  assert.equal(check(.500, 999), false);
  assert.equal(check(.502, 1000), true);
});

test("two samples do not lock after one second; a third consistent sample does", () => {
  const hold = new StablePointing();
  const check = t => hold.observe(pose(), t, 1280, 720).locked;
  assert.equal(check(0), false);
  assert.equal(check(1000), false);
  assert.equal(check(1001), true);
});

test("releasing early starts a new full one-second hold", () => {
  const hold = new StablePointing();
  const check = (p, t) => hold.observe(p, t, 1280, 720);
  assert.equal(check(pose(), 0).locked, false);
  assert.equal(check(pose(), 400).locked, false);
  assert.deepEqual(check(null, 450), { locked: false, progress: 0 });
  assert.equal(check(pose(), 600).progress, 0);
  assert.equal(check(pose(), 1000).locked, false);
  assert.equal(check(pose(), 1599).locked, false);
  assert.equal(check(pose(), 1600).locked, true);
});

test("hand switch, movement, change of direction and long frame gaps reset the hold", () => {
  for (const [third, when] of [[pose(.65), 500], [pose(.5, { x: 0, y: 1 }), 500],
    [pose(.5, { x: 1, y: 0 }, "Left"), 500], [pose(), 1600]]) {
    const hold = new StablePointing();
    hold.observe(pose(), 0, 800, 600);
    hold.observe(pose(.502), 250, 800, 600);
    assert.equal(hold.observe(third, when, 800, 600).progress, 0);
  }
});

test("gradual movement relative to the first sample cannot accidentally lock", () => {
  const hold = new StablePointing();
  const results = Array.from({ length: 9 }, (_, i) => hold.observe(pose(.2 + i * .021), i * 180, 1280, 720));
  assert.ok(results.every(frame => !frame.locked));
});
