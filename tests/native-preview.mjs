import assert from "node:assert/strict";
import test from "node:test";
import { nativePreview } from "../app/native-preview.mjs";

test("repolling one capture delivers it once; older servers can omit the header", async (t) => {
  const ids = ["71", "71", "71", "72", null, null];
  const delivered = [], closed = [];
  let fetches = 0, releases = 0;
  t.mock.method(globalThis, "fetch", async (path, options) => {
    if (options.method === "POST") return Response.json({ lease: "test-lease" });
    if (options.method === "DELETE") { releases++; return new Response(null, { status: 204 }); }
    assert.equal(path, "/api/camera/frame.jpg?lease=test-lease");
    const id = ids[fetches++];
    assert.ok(fetches <= ids.length);
    const headers = id === null ? {} : { "X-Camera-Frame-Id": id };
    return new Response(String(fetches), { headers });
  });
  const prior = globalThis.createImageBitmap;
  t.after(() => {
    if (prior === undefined) delete globalThis.createImageBitmap;
    else globalThis.createImageBitmap = prior;
  });
  globalThis.createImageBitmap = async blob => {
    const sample = Number(await blob.text());
    return { sample, close() { closed.push(sample); } };
  };
  const controller = new AbortController();
  await nativePreview(controller.signal, bitmap => {
    delivered.push(bitmap.sample);
    if (bitmap.sample === ids.length) controller.abort();
  });
  assert.deepEqual(delivered, [1, 4, 5, 6]);
  assert.deepEqual(closed, delivered);
  assert.equal(releases, 1);
});
