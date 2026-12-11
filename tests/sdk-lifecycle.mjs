import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { createHandPointer } from "../sdk/index.mjs";

test("public factory serializes loader initialization, isolates streams and recovers from failure", async (t) => {
  const dir = await mkdtemp(join(tmpdir(), "hand-sdk-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const assetBaseUrl = pathToFileURL(dir);
  const fakeModule = join(dir, "vision_bundle.mjs");
  await writeFile(fakeModule, `
    export const state = { active: false, closed: 0, attempts: 0 };
    export const FilesetResolver = { forVisionTasks: async path => path };
    export const HandLandmarker = {
      async createFromOptions(path, options) {
        if (state.active) throw Error("Concurrent loader");
        state.active = true;
        await new Promise(resolve => setTimeout(resolve, 1));
        state.active = false;
        if (++state.attempts === 1) throw Error("Initialization failure");
        state.path = path;
        state.options = options;
        return {
          detectForVideo() { return { landmarks: [] }; },
          close() { state.closed++; }
        };
      }
    };
  `);
  const first = createHandPointer({ assetBaseUrl });
  const next = Promise.all([createHandPointer({ assetBaseUrl }), createHandPointer({ assetBaseUrl })]);
  await assert.rejects(first, /Initialization failure/);
  const [a, b] = await next;
  const { state } = await import(pathToFileURL(fakeModule).href);
  assert.equal(state.path, pathToFileURL(join(dir, "wasm")).href);
  assert.equal(state.options.baseOptions.modelAssetPath, pathToFileURL(join(dir, "hand_landmarker.task")).href);
  assert.equal(state.options.baseOptions.delegate, "CPU");
  assert.equal(state.options.numHands, 2);

  const source = { width: 64, height: 48 };
  assert.deepEqual(a.detect(source, 900), { timestampMs: 900, hands: [], pointer: null });
  assert.throws(() => a.detect(source, 900), /timestampMs/);
  assert.throws(() => a.detect(source, NaN), /timestampMs/);
  assert.throws(() => a.detect({ videoWidth: 0, videoHeight: 0 }, 901), /decoded frame/);
  assert.equal(a.detect(source, 901).timestampMs, 901);
  a.close();
  a.close();
  assert.equal(state.closed, 1);
  assert.throws(() => a.detect(source, 902), /closed/);
  assert.equal(b.detect(source, 1).timestampMs, 1);
  b.close();
  assert.equal(state.closed, 2);
});
