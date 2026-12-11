// Classic worker: MediaPipe's WASM loader calls importScripts(). The browser
// SDK itself is an ES module and can be dynamically imported in this worker.
let tracker;
const ready = import("../sdk/index.mjs").then(sdk => sdk.createHandPointer());
ready.then(value => { tracker = value; self.postMessage({ kind: "ready" }); },
  () => self.postMessage({ kind: "error" }));

self.onmessage = ({ data }) => {
  const { bitmap, timestamp, id } = data;
  try {
    const frame = tracker.detect(bitmap, timestamp);
    self.postMessage({ kind: "result", id, frame });
  } catch {
    self.postMessage({ kind: "error" });
  } finally { bitmap.close(); }
};
