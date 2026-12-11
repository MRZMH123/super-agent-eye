import { api, fetchLocal } from "./common.mjs";

const pause = ms => new Promise(resolve => setTimeout(resolve, ms));

// Obtain the lease before polling. If the view closes while POST is in flight,
// still receive and release the newly created lease.
export async function nativePreview(signal, onFrame, { head = false, onUnavailable } = {}) {
  const { lease } = await api("/api/camera/preview", { method: "POST", data: {} });
  let released = false;
  function release() {
    if (released) return;
    released = true;
    fetch("/api/camera/preview/" + encodeURIComponent(lease), { method: "DELETE", keepalive: true }).catch(() => {});
  }
  signal.addEventListener("abort", release, { once: true });
  try {
    let lastSuccess = performance.now();
    let previousFrameId = null;
    let previousObservation = null;
    const url = "/api/camera/frame.jpg?lease=" + encodeURIComponent(lease) + (head ? "&head=true" : "");
    while (!signal.aborted) {
      const response = await fetchLocal(url, { cache: "no-store", signal });
      if (response.status === 503) {
        onUnavailable?.();
        previousFrameId = null;
        if (performance.now() - lastSuccess > 22000) {
          const reason = await response.json().catch(() => ({}));
          throw new Error(reason.detail || "未取得相机画面。请检查设备、系统相机权限及占用情况后重试。");
        }
        await pause(250);
        continue;
      }
      if (!response.ok) throw new Error(response.status === 410 ? "预览连接已过期，请重新打开摄像头。" : "无法读取相机画面，请重新取景。");
      const frameId = response.headers.get("X-Camera-Frame-Id");
      const observation = head ? response.headers.get("X-Head-Observation") : null;
      if (frameId !== null && frameId === previousFrameId && observation === previousObservation) {
        await response.body?.cancel();
        if (performance.now() - lastSuccess > 22000) throw new Error("相机画面没有更新，请检查设备后重试。");
        await pause(200);
        continue;
      }
      const bitmap = await createImageBitmap(await response.blob());
      try {
        if (signal.aborted) return;
        let measurement = null;
        if (observation) {
          try { measurement = JSON.parse(observation); } catch { /* An older service may only provide pixels. */ }
        }
        onFrame(bitmap, measurement);
        previousFrameId = frameId;
        previousObservation = observation;
        lastSuccess = performance.now();
      } finally { bitmap.close(); }
      await pause(200);
    }
  } finally { signal.removeEventListener("abort", release); release(); }
}
