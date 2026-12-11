// Keep one request in flight and replace its successor with the newest frame.
export function createPublisher(report) {
  let next = null;
  let draining = null;
  async function drain() {
    while (next) {
      const payload = next;
      next = null;
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 1200);
      let ok = false;
      try {
        const response = await fetch("/api/v1/frame", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
          signal: controller.signal,
          keepalive: payload.status === "stopped",
        });
        ok = response.ok;
      } catch {
        // The SDK continues to run when used without the local service.
      } finally {
        clearTimeout(timeout);
      }
      report(payload.status, ok);
    }
    draining = null;
  }
  return (status, frame) => {
    next = { status, frame };
    if (!draining) draining = drain();
    return draining;
  };
}
