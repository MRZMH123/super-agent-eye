export const reconnectHint = "无法连接本机服务。请双击应用目录中的 Start.cmd，使用它打开的工作台后重试。";

export async function fetchLocal(path, options) {
  try {
    return await fetch(path, options);
  } catch (error) {
    if (options?.signal?.aborted || error.name === "AbortError") throw error;
    throw new Error(reconnectHint, { cause: error });
  }
}

export async function api(path, { method = "GET", data, signal } = {}) {
  const response = await fetchLocal(path, {
    method, signal, cache: "no-store",
    headers: data === undefined ? {} : { "Content-Type": "application/json" },
    body: data === undefined ? undefined : JSON.stringify(data),
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    const detail = typeof body.detail === "string" ? body.detail : "本机服务请求失败";
    const error = new Error(`${detail}（${response.status}）`);
    error.status = response.status;
    throw error;
  }
  return response.status === 204 ? null : response.json();
}

export function duration(seconds) {
  if (!Number.isFinite(seconds)) return "—";
  const value = Math.max(0, Math.floor(seconds));
  return [Math.floor(value / 3600), Math.floor(value / 60) % 60, value % 60]
    .map(n => String(n).padStart(2, "0")).join(":");
}

export const clamp = n => Math.min(1, Math.max(0, n));

export function dragRegion(start, end) {
  const left = Math.min(clamp(start.x), clamp(end.x)), top = Math.min(clamp(start.y), clamp(end.y));
  const width = Math.abs(clamp(start.x) - clamp(end.x)), height = Math.abs(clamp(start.y) - clamp(end.y));
  return width >= 0.015 && height >= 0.015 ? { x: left, y: top, width, height } : null;
}

export function pixelCrop(region, width, height) {
  if (!region) return { x: 0, y: 0, width, height };
  const x = Math.max(0, Math.min(width - 1, Math.floor(region.x * width)));
  const y = Math.max(0, Math.min(height - 1, Math.floor(region.y * height)));
  const right = Math.min(width, Math.ceil((region.x + region.width) * width));
  const bottom = Math.min(height, Math.ceil((region.y + region.height) * height));
  return { x, y, width: Math.max(1, right - x), height: Math.max(1, bottom - y) };
}

export function encodeCrop(canvas, region) {
  const rect = pixelCrop(region, canvas.width, canvas.height);
  const scale = Math.min(1, 1600 / Math.max(rect.width, rect.height));
  const out = document.createElement("canvas");
  out.width = Math.max(1, Math.round(rect.width * scale));
  out.height = Math.max(1, Math.round(rect.height * scale));
  out.getContext("2d").drawImage(canvas, rect.x, rect.y, rect.width, rect.height, 0, 0, out.width, out.height);
  return out.toDataURL("image/jpeg", 0.88);
}

export function suggestedRegion(pointer, scene) {
  if (!pointer) return null;
  const width = scene === "solve" ? 0.64 : 0.38;
  const height = scene === "solve" ? 0.25 : 0.4;
  const centerX = pointer.tip.x + pointer.direction.x * 0.10;
  const centerY = pointer.tip.y + pointer.direction.y * 0.10;
  return { x: Math.min(1 - width, Math.max(0, centerX - width / 2)),
    y: Math.min(1 - height, Math.max(0, centerY - height / 2)), width, height };
}

export function displayNotice(element, message = "") {
  element.textContent = message;
  element.hidden = !message;
}
