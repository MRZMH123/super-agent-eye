import { interpretFrame } from "./pointing.mjs";

export { matchTargets } from "./pointing.mjs";
export const SDK_VERSION = "1.0.0";

const defaultAssets = new URL("../vendor/mediapipe/", import.meta.url);
let pendingInitialization = Promise.resolve();

/** Create one tracker per camera stream. The caller owns camera capture and shutdown. */
export function createHandPointer({ assetBaseUrl = defaultAssets } = {}) {
  const base = new URL(assetBaseUrl, import.meta.url);
  if (!base.pathname.endsWith("/")) base.pathname += "/";

  // Emscripten installs a global module factory while its loader script runs.
  // Serialize graph construction, but keep the trackers and their timelines independent.
  const ready = pendingInitialization.then(async () => {
    const { FilesetResolver, HandLandmarker } = await import(new URL("vision_bundle.mjs", base).href);
    const fileset = await FilesetResolver.forVisionTasks(new URL("wasm", base).href);
    const model = await HandLandmarker.createFromOptions(fileset, {
      baseOptions: { modelAssetPath: new URL("hand_landmarker.task", base).href, delegate: "CPU" },
      runningMode: "VIDEO",
      numHands: 2,
    });
    return tracker(model);
  });
  pendingInitialization = ready.then(() => undefined, () => undefined);
  return ready;
}

function tracker(model) {
  let lastTimestamp = -Infinity;
  let previousPointer = null;

  return {
    detect(source, timestampMs = performance.now()) {
      if (!model) throw new Error("Hand pointer is closed.");
      if (!Number.isFinite(timestampMs) || timestampMs < 0 || timestampMs <= lastTimestamp) {
        throw new RangeError("timestampMs must be finite, non-negative and strictly increasing.");
      }
      const width = source?.videoWidth ?? source?.naturalWidth ?? source?.displayWidth ?? source?.width;
      const height = source?.videoHeight ?? source?.naturalHeight ?? source?.displayHeight ?? source?.height;
      if (!(width > 0 && height > 0)) throw new RangeError("The source has no decoded frame.");

      const previous = timestampMs - lastTimestamp <= 300 ? previousPointer : null;
      lastTimestamp = timestampMs;
      previousPointer = null;
      const result = model.detectForVideo(source, timestampMs);
      const frame = interpretFrame(result, timestampMs, width, height, previous);
      // The returned frame is owned by the caller.
      if (frame.pointer) {
        previousPointer = { handedness: frame.pointer.handedness, tip: { ...frame.pointer.tip } };
      }
      return frame;
    },
    close() {
      if (model) model.close();
      model = null;
      previousPointer = null;
    },
  };
}
