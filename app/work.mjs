import { api, clamp, displayNotice, duration } from "./common.mjs";
import { nativePreview } from "./native-preview.mjs";
import { ActivitySummary } from "./work-activity.mjs";

const get = id => document.getElementById(id);
const stateNames = { stopped: "未监测", starting: "正在启动", tracking: "后台监测中", stopping: "正在停止", error: "监测异常" };
const cameraNames = { closed: "相机已关闭", opening: "正在打开相机", open: "相机已开启", error: "相机异常" };
const headDescriptions = { stopped: "监测已停止", waiting: "正在等待头部检测结果", stale: "检测结果已过期",
  no_head: "当前帧未检测到头部，暂停累计", locked: "桌面已锁定或暂时不可访问", error: "暂时无法检测头部" };

export function headReading(s) {
  const box = s.headBox;
  const validBox = box && [box.x, box.y, box.width, box.height].every(Number.isFinite)
    && box.width > 0 && box.height > 0;
  const ratio = Number.isFinite(s.presenceRatio) && s.presenceRatio > 0 ? clamp(s.presenceRatio)
    : validBox ? clamp(box.width * box.height) : null;
  let state = s.headState;
  if (!state) {
    if (s.running === false) state = "stopped";
    else if (s.state === "error" || s.cameraState === "error") state = "error";
    else state = ratio === null ? "waiting" : "detected";
  }
  if (state === "detected" && ratio !== null) return { state, ratio, box: validBox ? box : null };
  if (!Object.hasOwn(headDescriptions, state)) state = "waiting";
  return { state, ratio: state === "no_head" ? 0 : null, box: null };
}

const percent = ratio => ratio > 0 && ratio < .001 ? "<0.1%" : (ratio * 100).toFixed(1) + "%";
const points = fraction => Number((fraction * 100).toFixed(1));

export function timingAssessment(sample, head) {
  if (!head) return { status: "", detail: "" };
  const { eyeCount, bonus, score, threshold, qualifying } = sample;
  const hasThreshold = Number.isFinite(threshold) && threshold > 0 && threshold <= 1;
  if (head.state !== "detected") {
    return { status: headDescriptions[head.state],
      detail: hasThreshold ? `头框占比加上眼睛加分，达到 ${points(threshold)}% 时计时。` : "" };
  }
  const hasScore = hasThreshold && Number.isFinite(score) && score >= 0 && score <= 1;
  const eligible = typeof qualifying === "boolean" ? qualifying : hasScore ? score >= threshold : null;
  const status = eligible === null ? "等待计时判定" : eligible ? "已达标，正在累计" : "未达标，暂停累计";
  const details = [];
  if (Number.isInteger(eyeCount) && eyeCount >= 0 && eyeCount <= 2 && Number.isFinite(bonus)) {
    const eyes = ["未检出眼睛", "检测到一只眼睛", "检测到双眼"][eyeCount];
    details.push(`${eyes}，加 ${points(bonus)} 个百分点。`);
  }
  if (hasScore) {
    const value = score < threshold && percent(score) === percent(threshold) ? `<${points(threshold)}%` : percent(score);
    details.push(`计时得分 ${value}，门槛 ${points(threshold)}%。`);
  }
  return { status, detail: details.join("") };
}

function clockTime(iso) {
  return new Date(iso).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false });
}

export function daySpan(interval, day) {
  const start = new Date(day + "T00:00:00"), end = new Date(start);
  end.setDate(end.getDate() + 1);
  const left = clamp((new Date(interval.start) - start) / (end - start));
  const right = clamp((new Date(interval.end) - start) / (end - start));
  return Number.isFinite(left + right) && right > left ? [left, right] : null;
}

export class WorkDashboard {
  constructor() {
    this.active = false;
    this.activity = new ActivitySummary();
    this.permission = get("activity-permission");
    get("monitor-action").onclick = () => {
      if (!this.last) return this.request("status");
      if (this.last.running) return this.request("stop");
      if (!this.last.activity?.supported) return this.request("start", false);
      this.permission.showModal();
    };
    const start = consent => {
      if (!this.permission.open) return;
      this.permission.close();
      this.request("start", consent);
    };
    get("activity-allow").onclick = () => start(true);
    get("activity-decline").onclick = () => start(false);
    get("head-preview").onclick = () => this.preview ? this.stopPreview() : this.openPreview();
  }
  open() {
    this.active = true;
    this.noStatus(true);
    this.request("status");
  }
  close() {
    this.active = false;
    clearTimeout(this.timer);
    this.controller?.abort();
    if (this.permission.open) this.permission.close();
    this.stopPreview();
  }

  stopPreview() {
    this.preview?.abort();
    this.preview = null;
    this.frameObservation = null;
    this.renderHead();
    get("head-photo").width = 1;
    get("head-photo").hidden = true;
    get("head-stage").hidden = true;
    get("head-preview").textContent = "查看头框";
    get("head-preview").setAttribute("aria-expanded", "false");
    get("head-hint").textContent = "";
  }

  async openPreview() {
    const controller = new AbortController();
    this.preview = controller;
    this.frameObservation = { headState: "waiting" };
    this.renderHead();
    get("head-stage").hidden = false;
    get("head-preview").setAttribute("aria-expanded", "true");
    get("head-preview").textContent = "关闭预览";
    get("head-hint").textContent = "正在等待后台相机画面…";
    try {
      await nativePreview(controller.signal, (bitmap, observation) => {
        const canvas = get("head-photo");
        if (canvas.width !== bitmap.width || canvas.height !== bitmap.height) {
          canvas.width = bitmap.width; canvas.height = bitmap.height;
        }
        canvas.hidden = false;
        const ctx = canvas.getContext("2d");
        ctx.drawImage(bitmap, 0, 0);
        const hint = get("head-hint");
        this.frameObservation = observation?.headState ? observation : null;
        const head = this.renderHead();
        if (!this.frameObservation) {
          hint.textContent = "实时相机预览。头框占比请查看上方最近的检测结果。";
          return;
        }
        const { state, ratio, box } = head;
        if (box) {
          ctx.strokeStyle = "#ddfa8b";
          ctx.lineWidth = Math.max(2, canvas.width / 220);
          ctx.strokeRect(box.x * canvas.width, box.y * canvas.height, box.width * canvas.width, box.height * canvas.height);
        }
        hint.textContent = state === "detected" ? "本帧头框占画面 " + percent(ratio) + "。"
          : headDescriptions[state] + "。";
      }, { head: true, onUnavailable: () => {
        if (controller.signal.aborted) return;
        this.frameObservation = { headState: "waiting" };
        this.renderHead();
        get("head-photo").hidden = true;
        get("head-hint").textContent = "暂未收到新的相机画面。";
      } });
    } catch (error) {
      if (controller.signal.aborted) return;
      this.stopPreview();
      get("head-stage").hidden = false;
      get("head-hint").textContent = error.message;
    }
  }

  noStatus(loading, message = "") {
    this.last = null;
    this.stopPreview();
    this.activity.render(null);
    if (this.permission.open) this.permission.close();
    get("work-panel").setAttribute("aria-busy", String(loading));
    get("work-state").hidden = loading;
    get("work-state").textContent = loading ? "" : "状态未知";
    get("work-state").dataset.state = loading ? "loading" : "error";
    for (const id of ["session-label", "camera-state", "reminder-state"]) get(id).textContent = "";
    for (const id of ["day-total", "session-total", "reminder-count"]) get(id).textContent = "—";
    this.intervals([], "", "");
    get("monitor-action").disabled = loading;
    get("monitor-action").textContent = loading ? "开始监测" : "重新读取状态";
    displayNotice(get("work-error"), message);
  }

  async request(action, activityConsent = false) {
    if (action === "stop") this.stopPreview();
    clearTimeout(this.timer);
    this.controller?.abort();
    const controller = new AbortController();
    this.controller = controller;
    const timeout = setTimeout(() => controller.abort("timeout"), action === "status" ? 10000 : 30000);
    const button = get("monitor-action");
    if (action !== "status") {
      button.disabled = true;
      button.textContent = action === "start" ? "正在启动…" : "正在停止…";
    }
    try {
      const options = action === "status" ? {} : { method: "POST", data: action === "start" ? { activityConsent } : {} };
      const value = await api("/api/work/" + action, { ...options, signal: controller.signal });
      if (controller.signal.aborted) return;
      this.render(value);
    } catch (error) {
      if (controller.signal.aborted && controller.signal.reason !== "timeout") return;
      this.noStatus(false, controller.signal.reason === "timeout" ? "本机服务响应超时，可以重新读取状态。" : error.message);
    } finally {
      clearTimeout(timeout);
      if (this.active && this.controller === controller) {
        this.timer = setTimeout(() => this.request("status"), this.last?.running ? 1500 : 4000);
      }
    }
  }

  renderHead() {
    const sample = this.frameObservation ?? this.last;
    const head = sample ? headReading(sample) : null;
    const label = get("head-ratio-label") ?? get("head-ratio").previousElementSibling;
    label.textContent = this.frameObservation ? "预览帧头框占比" : "最近采样头框占比";
    get("head-ratio").textContent = head?.state === "detected" ? percent(head.ratio)
      : head?.state === "no_head" ? "未检出" : "—";
    const { status, detail } = timingAssessment(sample, head);
    const assessment = get("head-assessment");
    if (assessment) {
      assessment.textContent = detail;
      assessment.hidden = !detail;
    }
    get("qualifying").textContent = !assessment && detail ? status + "。" + detail : status;
    return head;
  }

  render(s) {
    this.last = s;
    if (s.running && this.permission.open) this.permission.close();
    this.activity.render(s);
    const status = get("work-state");
    get("work-panel").setAttribute("aria-busy", "false");
    status.hidden = false;
    status.textContent = stateNames[s.state] ?? s.state;
    status.dataset.state = s.state;
    get("day-total").textContent = duration(s.todaySeconds);
    get("session-total").textContent = duration(s.workedSeconds);
    this.renderHead();
    get("reminder-count").textContent = (s.reminderCount ?? 0) + " 次";
    get("reminder-state").textContent = s.reminderPending ? "请点击桌面休息提醒" : "有效工作累计超过 4 小时提醒";
    get("camera-state").textContent = cameraNames[s.cameraState] ?? "相机状态未知";
    get("session-label").textContent = s.running ? "切换场景或关闭此页，后台仍会监测。" : "启动后，由本机摄像头判断有效工作时段。";
    const button = get("monitor-action");
    button.textContent = s.running ? "停止监测" : s.state === "error" ? "重试监测" : "开始监测";
    button.disabled = s.state === "stopping";
    this.intervals(s.todayIntervals ?? [], s.todayDate, "今天尚无有效工作区间。");
    displayNotice(get("work-error"), s.lastError ?? "");
  }

  intervals(intervals, day, emptyText) {
    get("interval-day").textContent = day || "";
    const list = document.createDocumentFragment(), strip = document.createDocumentFragment();
    for (const item of intervals) {
      const span = daySpan(item, day);
      if (!span) continue;
      const tick = document.createElement("i");
      tick.style.left = span[0] * 100 + "%";
      tick.style.width = (span[1] - span[0]) * 100 + "%";
      tick.title = clockTime(item.start) + " – " + clockTime(item.end);
      strip.append(tick);
    }
    for (const item of [...intervals].sort((a, b) => new Date(b.start) - new Date(a.start)).slice(0, 8)) {
      const row = document.createElement("li"), times = document.createElement("span"), len = document.createElement("small");
      times.className = "interval-time";
      times.textContent = clockTime(item.start) + " – " + clockTime(item.end);
      len.textContent = duration(item.seconds);
      row.append(times, len);
      list.append(row);
    }
    if (!intervals.length && emptyText) {
      const empty = document.createElement("li");
      empty.className = "empty";
      empty.textContent = emptyText;
      list.append(empty);
    }
    get("interval-list").replaceChildren(list);
    get("timeline").replaceChildren(strip);
    get("timeline").setAttribute("aria-label", `今日有效工作分布，共 ${intervals.length} 段`);
  }
}
