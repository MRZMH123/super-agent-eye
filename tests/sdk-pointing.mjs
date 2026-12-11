import { test } from "node:test";
import assert from "node:assert/strict";
import { matchTargets } from "../sdk/index.mjs";
import { interpretFrame } from "../sdk/pointing.mjs";

// A synthetic hand in width-relative units. Stretch y only when projecting it
// to normalized image coordinates to exercise real portrait/landscape geometry.
function pose({ aspect = 1, extended = [5], offset = 0 } = {}) {
  const points = Array.from({ length: 21 }, () => ({ x: 0.5 + offset, y: 0.5, z: 0 }));
  for (const [finger, start] of [5, 9, 13, 17].entries()) {
    const x = 0.43 + offset + 0.035 * finger;
    const ys = extended.includes(start) ? [0.4, 0.35, 0.31, 0.28] : [0.4, 0.36, 0.39, 0.42];
    ys.forEach((y, j) => { points[start + j] = { x, y, z: 0 }; });
  }
  return points.map(p => ({ ...p, y: p.y * aspect }));
}

function result(...hands) {
  return {
    landmarks: hands.map(h => h.points),
    handedness: hands.map(h => [{ categoryName: h.side ?? "Right", score: 0.99 }]),
  };
}

const box = (id, x, y, width, height) => ({ id, x, y, width, height });
const upward = { tip: { x: 0.5, y: 0.5 }, direction: { x: 0, y: -1 } };

test("camera-frame contract, 21 raw points and no stale pointer after a miss", () => {
  const points = pose();
  const frame = interpretFrame(result({ points }), 10, 640, 640);
  assert.deepEqual(frame.hands[0].landmarks, points);
  assert.deepEqual(frame.pointer.tip, { x: points[8].x, y: points[8].y });
  assert.deepEqual(frame.pointer.direction, { x: 0, y: -1 });
  assert.equal(frame.pointer.handedness, "Right");
  assert.equal(frame.pointer.score, 1);
  assert.deepEqual(interpretFrame(result(), 11, 640, 640, frame.pointer),
    { timestampMs: 11, hands: [], pointer: null });
});

test("open palm, victory and fist have landmarks but no active pointer", () => {
  for (const extended of [[5, 9, 13, 17], [5, 9], []]) {
    const frame = interpretFrame(result({ points: pose({ extended }) }), 1, 640, 640);
    assert.equal(frame.hands.length, 1);
    assert.equal(frame.pointer, null);
  }
});

test("classifies both hands equally, stable when the detector reorders the pair", () => {
  const left = { points: pose({ offset: -0.15 }), side: "Left" };
  const right = { points: pose({ offset: 0.15 }), side: "Right" };
  const width = 640, height = 640;
  const previous = interpretFrame(result(right), 1, width, height).pointer;
  assert.equal(interpretFrame(result(right, left), 2, width, height).pointer.handedness, "Left");
  for (const pair of [[left, right], [right, left]]) {
    const frame = interpretFrame(result(...pair), 2, width, height, previous);
    assert.equal(frame.hands.filter(h => h.pointer).length, 2);
    assert.equal(frame.pointer.handedness, "Right");
  }
});

test("portrait and landscape images preserve physical extension and source pixels", () => {
  for (const aspect of [9 / 16, 16 / 9]) {
    const points = pose({ aspect });
    const frame = interpretFrame(result({ points }), 10, 900 * aspect, 900);
    assert.equal(frame.pointer.score, 1);
    assert.equal(frame.pointer.tip.y, points[8].y);
  }
});

test("ambiguous front-facing finger and off-screen fingertip do not select", () => {
  for (const tip of [{ x: 0.43, y: 0.35, z: -0.1 }, { x: 1.1, y: 0.35, z: 0 }]) {
    const detected = result({ points: pose() });
    detected.worldLandmarks = [pose()];
    detected.landmarks[0][8] = tip;
    assert.equal(interpretFrame(detected, 3, 640, 640).pointer, null);
  }
});

test("fingertip and smaller overlapping region take priority over forward hits", () => {
  const targets = [
    box("ahead", 0.48, 0.4, 0.04, 0.02), box("page", 0, 0, 1, 1),
    box("line", 0.45, 0.48, 0.1, 0.04),
  ];
  const hit = matchTargets(upward, targets);
  assert.equal(hit.id, "line");
  assert.equal(hit.target, targets[2]);
  assert.equal(hit.method, "tip");
});

test("ray selects the nearest forward intersection, obeys bounds, tolerates parallel axes", () => {
  const near = box("near", 0.49, 0.38, 0.02, 0.06);
  const later = box("later", 0.48, 0.3, 0.02, 0.05);
  const behind = box("behind", 0.49, 0.6, 0.02, 0.1);
  const far = box("far", 0.49, 0.01, 0.02, 0.02);
  const beside = box("beside", 0.501, 0.4, 0.05, 0.1);
  assert.equal(matchTargets(upward, [later, near]).method, "ray");
  assert.equal(matchTargets(upward, [later, near]).id, "near");
  assert.equal(matchTargets(upward, [far, behind, beside]), null);
  assert.equal(matchTargets(upward, [near], { maxRayDistance: 0 }), null);
  assert.equal(matchTargets(null, [near]), null);
});
