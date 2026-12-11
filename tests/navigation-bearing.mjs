import assert from "node:assert/strict";
import test from "node:test";
import { projectPlaces } from "../app/navigation-bearing.mjs";

const here = { lng: 116.4, lat: 39.9 };
const place = (name, east, north) => ({ name, location: { lng: here.lng + east, lat: here.lat + north } });

test("real-scene labels follow the lens heading, including across true north", () => {
  const north = place("北门", 0, 0.001), east = place("东门", 0.001, 0), back = place("南门", 0, -0.001);
  const places = [north, east, back];
  const [ahead] = projectPlaces(here, places, 0);
  assert.equal(ahead.place, north);
  assert.equal(ahead.y, 0.5);
  assert.ok(Math.abs(ahead.x - 0.5) < 1e-8);
  assert.ok(ahead.distanceMeters > 110 && ahead.distanceMeters < 112);
  const wrapped = projectPlaces(here, places, 350);
  assert.equal(wrapped.length, 1);
  assert.ok(wrapped[0].x > 0.5 && wrapped[0].x < 1);
  assert.equal(projectPlaces(here, places, 90)[0].place, east);
  assert.equal(projectPlaces(here, places, 180)[0].place, back);
});

test("collinear POIs use separate lanes, and missing calibration never yields a target", () => {
  const places = [4, 3, 2, 1, 0].map(i => place(String(i), 0, i / 1000));
  const projected = projectPlaces(here, places, 0);
  assert.deepEqual(projected.map(p => p.place.name), ["1", "2", "3"]);
  assert.equal(new Set(projected.map(p => p.y)).size, 3);
  assert.deepEqual(projectPlaces(here, places, null), []);
  assert.deepEqual(projectPlaces(null, places, 0), []);
  assert.deepEqual(projectPlaces(here, [place("behind", 0, -0.01), { location: {} }], 0), []);
});
