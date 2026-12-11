import { matchTargets } from "../sdk/pointing.mjs";
import { drawGesture, StablePointing, POINTING_HOLD_SECONDS } from "./gesture.mjs";
import { nativePreview } from "./native-preview.mjs";
import { projectPlaces } from "./navigation-bearing.mjs";

const get = id => document.getElementById(id);

export class NavigationCamera {
  constructor(onSelect) {
    this.onSelect = onSelect;
    this.hold = new StablePointing();
    this.photo = get("nav-photo");
    this.labels = get("nav-labels");
    this.places = [];
    this.revision = 0;
    get("nav-camera").onclick = () => this.session ? this.close() : this.open();
    get("nav-heading").onchange = () => this.renderPlaces();
  }

  hint(text) {
    const hint = get("nav-scene-hint");
    if (hint.textContent !== text) hint.textContent = text;
  }

  setPlaces(origin, places) {
    this.origin = origin;
    this.places = places;
    this.renderPlaces();
  }

  setSelection(place) {
    this.selected = place;
    for (const button of this.labels.children) button.setAttribute("aria-pressed", String(button.place === place));
  }

  renderPlaces() {
    this.revision++;
    this.hold.reset();
    this.hover = null;
    this.labels.replaceChildren();
    get("nav-hand").hidden = true;
    const heading = get("nav-heading").value;
    if (!this.session) return;
    if (!this.session.hasFrame) { this.hint("正在打开本机摄像头…"); return; }
    if (!this.origin) { this.hint("请先定位或选择实际起点，再查找附近地点。"); return; }
    if (!this.places.length) { this.hint("点击“查起点附近”获取地点，可先输入要寻找的名称或设施。"); return; }
    if (!heading) { this.hint("请选择镜头朝向以显示地点标签。"); return; }
    for (const { place, x, y } of projectPlaces(this.origin, this.places, Number(heading))) {
      const button = document.createElement("button");
      button.type = "button";
      button.place = place;
      button.title = button.textContent = place.name;
      button.setAttribute("aria-pressed", String(this.selected === place));
      button.style.left = Math.max(12, Math.min(88, x * 100)) + "%";
      button.style.top = y * 100 + "%";
      button.onclick = () => this.onSelect(place);
      this.labels.append(button);
    }
    this.hint(this.labels.childElementCount
      ? this.session.gestureFailed ? "手势识别暂不可用，请点击地点标签选择终点。"
        : `用食指指向地点标签并保持 ${POINTING_HOLD_SECONDS} 秒，也可以直接点击。`
      : "该朝向没有可显示的附近地点。请转动镜头并更新朝向，或从地点列表选择。");
  }

  async open() {
    const session = { controller: new AbortController(), ready: false, hasFrame: false, pending: false };
    this.session = session;
    get("nav-camera").textContent = "关闭实景指向";
    get("nav-camera").setAttribute("aria-expanded", "true");
    get("nav-scene").hidden = false;
    this.renderPlaces();
    const failGesture = () => {
      if (this.session !== session) return;
      session.worker?.terminate();
      session.worker = null;
      clearTimeout(session.watchdog);
      session.gestureFailed = true;
      get("nav-hand").hidden = true;
      this.renderPlaces();
    };
    try {
      session.worker = new Worker(new URL("./gesture-worker.mjs", import.meta.url));
      session.watchdog = setTimeout(failGesture, 25000);
      session.worker.onerror = session.worker.onmessageerror = failGesture;
      session.worker.onmessage = ({ data }) => {
        if (this.session !== session) return;
        if (data.kind === "error") { failGesture(); return; }
        if (data.kind === "ready") {
          session.ready = true;
          clearTimeout(session.watchdog);
        } else if (data.kind === "result" && session.pending && data.id === session.frameId) {
          clearTimeout(session.watchdog);
          session.pending = false;
          if (session.frameRevision === this.revision && performance.now() - data.frame.timestampMs <= 1200) {
            this.observe(data.frame);
          } else this.hold.reset();
        }
      };
    } catch { failGesture(); }
    try {
      await nativePreview(session.controller.signal, bitmap => {
        const changed = this.photo.width !== bitmap.width || this.photo.height !== bitmap.height;
        if (changed) { this.photo.width = bitmap.width; this.photo.height = bitmap.height; }
        this.photo.getContext("2d").drawImage(bitmap, 0, 0);
        if (!session.hasFrame || changed) { session.hasFrame = true; this.renderPlaces(); }
        if (session.ready && session.worker && !session.pending && this.labels.childElementCount) {
          session.pending = true;
          session.frameRevision = this.revision;
          const timestamp = performance.now();
          session.frameId = timestamp;
          createImageBitmap(this.photo).then(copy => {
            if (this.session !== session || !session.worker) { copy.close(); return; }
            try {
              session.worker.postMessage({ bitmap: copy, id: session.frameId, timestamp }, [copy]);
              session.watchdog = setTimeout(failGesture, 12000);
            } catch { copy.close(); failGesture(); }
          }, failGesture);
        }
      }, { onUnavailable: () => {
        if (this.session !== session || !session.hasFrame) return;
        session.hasFrame = false;
        this.photo.getContext("2d").clearRect(0, 0, this.photo.width, this.photo.height);
        this.renderPlaces();
        this.hint("相机画面暂时中断，正在等待新画面。");
      } });
    } catch (error) {
      if (this.session !== session) return;
      this.close();
      const notice = get("nav-error");
      notice.hidden = false;
      notice.textContent = error.message;
    }
  }

  observe(frame) {
    const { width, height } = this.photo;
    drawGesture(get("nav-hand"), frame, width, height);
    const bounds = this.labels.getBoundingClientRect();
    if (!bounds.width || !bounds.height) return;
    const targets = Array.from(this.labels.children, button => {
      const rect = button.getBoundingClientRect();
      return { id: button.place.id, button, x: (rect.left - bounds.left) / bounds.width,
        y: (rect.top - bounds.top) / bounds.height, width: rect.width / bounds.width, height: rect.height / bounds.height };
    });
    const match = matchTargets(frame.pointer, targets);
    const next = match?.target.button;
    if (this.hover !== next) {
      if (this.hover) delete this.hover.dataset.pointed;
      if (next) next.dataset.pointed = "true";
      this.hover = next;
      this.hold.reset();
    }
    if (next && this.hold.observe(frame.pointer, frame.timestampMs, width, height).locked && this.selected !== next.place) {
      this.onSelect(next.place);
    }
  }

  close() {
    const session = this.session;
    this.session = null;
    session?.controller.abort();
    session?.worker?.terminate();
    clearTimeout(session?.watchdog);
    this.labels.replaceChildren();
    this.hold.reset();
    this.hover = null;
    this.photo.getContext("2d").clearRect(0, 0, this.photo.width, this.photo.height);
    get("nav-heading").value = "";
    get("nav-hand").hidden = true;
    get("nav-scene").hidden = true;
    get("nav-camera").textContent = "打开实景指向";
    get("nav-camera").setAttribute("aria-expanded", "false");
  }
}
