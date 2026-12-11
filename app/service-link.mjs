import { api, reconnectHint } from "./common.mjs";

const link = document.querySelector(".demo-link");
const notice = document.getElementById("service-notice");
link.addEventListener("click", async event => {
  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button !== 0) return;
  event.preventDefault();
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 3500);
  try {
    const info = await api("/api/health", { signal: controller.signal });
    if (info.service !== "super-agent-eye-app") throw new Error();
    location.assign(link.href);
  } catch {
    notice.textContent = reconnectHint;
    notice.hidden = false;
    notice.scrollIntoView({ block: "nearest" });
  } finally { clearTimeout(timeout); }
});
