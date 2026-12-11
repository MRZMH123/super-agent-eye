import { createHandPointer, matchTargets } from "../sdk/index.mjs";
import { api, clamp, displayNotice, dragRegion, encodeCrop, suggestedRegion } from "./common.mjs";
import { nativePreview } from "./native-preview.mjs";
import { drawGesture, POINTING_HOLD_SECONDS, StablePointing } from "./gesture.mjs";

const get = id => document.getElementById(id);

export class Capture {
  constructor(edition = "desktop") {
    this.edition = edition;
    this.canvas = get("photo");
    this.wrap = get("canvas-wrap");
    this.generation = 0;
    get("camera-open").onclick = () => this.open();
    get("snap").onclick = () => {
      if (!this.automatic) this.freeze();
      else if (this.scan) this.cancelScan();
      else this.startScan();
    };
    get("discard").onclick = () => this.automatic && this.state === "frozen" ? this.open() : this.reset();
    get("full-frame").onclick = () => { if (this.scene === "solve") this.chooseRegion(null, "已选整张图。"); };
    this.wrap.onpointerdown = event => {
      if (this.state !== "frozen" || event.button !== 0) return;
      this.wrap.setPointerCapture(event.pointerId);
      this.drag = { id: event.pointerId, start: this.position(event) };
    };
    this.wrap.onpointermove = event => {
      if (this.drag?.id === event.pointerId) this.showRegion(dragRegion(this.drag.start, this.position(event)));
    };
    this.wrap.onpointerup = event => {
      if (this.drag?.id !== event.pointerId) return;
      const rect = dragRegion(this.drag.start, this.position(event));
      this.drag = null;
      if (rect) this.chooseRegion(rect, "已框选区域。可重新拖动调整。");
      else this.showRegion(this.region);
    };
    this.wrap.onpointercancel = () => { this.drag = null; this.showRegion(this.region); };
  }

  get automatic() { return this.edition === "desktop" && this.scene === "encyclopedia" && this.source === "camera"; }

  configure(scene, source) {
    this.scene = scene;
    this.source = source;
    this.reset();
    get("capture").hidden = source === "text";
  }

  closeSource() {
    ++this.generation;
    this.releaseScan();
    this.abortPreview?.abort();
    this.abortRegions?.abort();
    this.abortRegions = null;
    this.abortPreview = null;
    cancelAnimationFrame(this.animation);
    if (this.screenStream) {
      for (const track of this.screenStream.getTracks()) track.stop();
      this.screenStream = null;
    }
  }

  reset() {
    this.onSelectionChange?.();
    this.closeSource();
    this.drag = null;
    this.selected = false;
    this.selectionKind = null;
    this.region = null;
    this.targets = [];
    this.pointer = null;
    get("target-list").replaceChildren();
    get("target-list").hidden = true;
    get("regions").disabled = false;
    this.hasFrame = false;
    this.lastFrameAt = -Infinity;
    this.state = "idle";
    this.canvas.width = 1;
    this.canvas.height = 1;
    this.showRegion(null);
    this.hint(this.automatic ? `打开摄像头后点击“开始识别”，用食指稳定指向实物 ${POINTING_HOLD_SECONDS} 秒。`
      : this.source === "screen" ? "选择要共享的窗口，截帧后在图上拖动框选题目。"
      : "把材料和食指放入同一画面，拍摄后可以调整选区。");
    displayNotice(get("capture-error"));
    this.render();
  }

  hint(text) { if (get("capture-hint").textContent !== text) get("capture-hint").textContent = text; }

  render() {
    const screen = this.source === "screen";
    get("stage-empty").hidden = this.hasFrame;
    get("stage-empty").textContent = this.state === "opening" ? "正在等待第一帧…" :
      screen ? "选择共享窗口后，此处显示屏幕预览。" : "打开相机后，此处显示本机摄像头画面。";
    this.wrap.hidden = !this.hasFrame;
    this.wrap.dataset.frozen = this.state === "frozen";
    get("capture-title").textContent = screen ? "屏幕截取" : this.scene === "solve" ? "纸面取景" : "实物取景";
    get("capture-state").textContent = ({ idle: "待取景", opening: "正在打开", live: "实时预览", frozen: "已定格" })[this.state];
    if (this.automatic && this.state === "frozen") get("capture-state").textContent = "已锁定指向";
    if (this.scan) get("capture-state").textContent = this.scan.ready ? "识别中" : "正在加载手势模型";
    get("camera-open").textContent = screen ? "选择共享窗口" : "打开摄像头";
    get("camera-open").hidden = this.state !== "idle";
    get("snap").hidden = this.state !== "live";
    get("snap").textContent = this.automatic ? this.scan ? "取消识别" : "开始识别" : "拍下这一帧";
    get("discard").hidden = this.state === "idle";
    get("discard").textContent = this.state === "frozen" ? this.automatic ? "重新取景" : "清除画面" : "关闭取景";
    get("full-frame").hidden = this.state !== "frozen" || this.scene !== "solve";
    get("regions").hidden = this.state !== "frozen" || this.scene !== "solve";
    get("regions").textContent = "识别题号（发送整图）";
  }

  draw(source, width, height) {
    // Keep the original canvas on the one outstanding inference frame. Drawing
    // a newer image here would pair an old pointing result with new pixels.
    if (this.scan?.inFlight) return;
    if (this.scan?.ready) get("hand-overlay").hidden = true;
    // Limit preview resolution without changing its aspect ratio or coordinate system.
    const scale = Math.min(1, 1920 / Math.max(width, height));
    const w = Math.max(1, Math.round(width * scale)), h = Math.max(1, Math.round(height * scale));
    if (this.canvas.width !== w || this.canvas.height !== h) {
      this.canvas.width = w;
      this.canvas.height = h;
    }
    this.canvas.getContext("2d").drawImage(source, 0, 0, w, h);
    this.hasFrame = true;
    this.lastFrameAt = performance.now();
    if (this.state !== "live") { this.state = "live"; this.render(); }
    if (this.scan?.ready) this.scanFrame(this.scan);
  }

  releaseScan() {
    const scan = this.scan;
    if (scan) {
      this.scan = null;
      clearTimeout(scan.timeout);
      scan.worker?.terminate();
    }
    get("hand-overlay").hidden = true;
  }

  cancelScan(message = "识别已取消。可以调整取景后重新开始。") {
    this.releaseScan();
    this.hint(message);
    this.render();
  }

  startScan() {
    if (!this.automatic || this.state !== "live" || this.scan) return;
    const scan = { ready: false, inFlight: false, id: 0, hold: new StablePointing() };
    this.scan = scan;
    const fail = () => {
      if (this.scan !== scan) return;
      this.cancelScan("请检查浏览器的图形加速后重试。");
      displayNotice(get("capture-error"), "本地手势模型未能完成识别，请重新开始。");
    };
    try {
      displayNotice(get("capture-error"));
      scan.worker = new Worker(new URL("./gesture-worker.mjs", import.meta.url));
      scan.worker.onerror = fail;
      scan.worker.onmessageerror = fail;
      scan.timeout = setTimeout(fail, 20000);
      scan.worker.onmessage = ({ data }) => {
        if (this.scan !== scan) return;
        if (data.kind === "error") { fail(); return; }
        if (data.kind === "ready") {
          clearTimeout(scan.timeout);
          scan.ready = true;
          this.render();
          this.hint(`请用食指指向实物，保持 ${POINTING_HOLD_SECONDS} 秒。`);
          return;
        }
        if (data.kind !== "result" || !scan.inFlight || data.id !== scan.id) return;
        clearTimeout(scan.timeout);
        scan.inFlight = false;
        // A suspended tab or a stalled worker can finish with old pixels.
        if (performance.now() - data.frame.timestampMs > 1200) {
          scan.hold.reset();
          get("hand-overlay").hidden = true;
          this.hint("正在等待新的相机画面。");
          return;
        }
        const frame = data.frame;
        drawGesture(get("hand-overlay"), frame, this.canvas.width, this.canvas.height);
        const hold = scan.hold.observe(frame.pointer, frame.timestampMs, this.canvas.width, this.canvas.height);
        if (hold.locked) { this.freeze(false, frame.pointer); return; }
        this.hint(frame.pointer ? `已检测到指向，持续稳定 ${POINTING_HOLD_SECONDS} 秒后自动锁定。` : frame.hands.length ?
          "已检测到手。请伸直食指，收拢其余手指，指向实物。" : "等待手进入画面，请用食指指向实物。");
      };
      this.render();
      this.hint("正在加载本机手势模型，可随时取消。");
    } catch { fail(); }
  }

  async scanFrame(scan) {
    scan.inFlight = true;
    const timestamp = this.lastFrameAt;
    try {
      const bitmap = await createImageBitmap(this.canvas);
      if (this.scan !== scan) { bitmap.close(); return; }
      try {
        scan.worker.postMessage({ bitmap, timestamp, id: ++scan.id }, [bitmap]);
      } catch (error) { bitmap.close(); throw error; }
      scan.timeout = setTimeout(() => {
        if (this.scan === scan) this.cancelScan("本地手势识别超时，请重新开始。");
      }, 12000);
    } catch {
      if (this.scan === scan) this.cancelScan("无法分析当前画面，请重新开始识别。");
    }
  }

  async open() {
    this.reset();
    this.state = "opening";
    this.render();
    const generation = this.generation;
    try {
      if (this.source === "screen") await this.openScreen(generation);
      else await this.openCamera(generation);
    } catch (error) {
      if (this.generation !== generation) return;
      this.reset();
      const msg = error.name === "NotAllowedError" ? "未获得屏幕共享权限。可重新选择窗口，或改用文字题目。" : error.message;
      displayNotice(get("capture-error"), msg);
    }
  }

  async openCamera(generation) {
    this.abortPreview = new AbortController();
    await nativePreview(this.abortPreview.signal, bitmap => {
      if (this.generation === generation) this.draw(bitmap, bitmap.width, bitmap.height);
    });
  }

  async openScreen(generation) {
    if (!navigator.mediaDevices?.getDisplayMedia) throw new Error("此浏览器无法共享屏幕。可改用拍摄纸面或输入文字。");
    const stream = await navigator.mediaDevices.getDisplayMedia({ video: true, audio: false });
    if (generation !== this.generation) { stream.getTracks().forEach(t => t.stop()); return; }
    this.screenStream = stream;
    const video = document.createElement("video");
    video.muted = true;
    video.playsInline = true;
    video.srcObject = stream;
    stream.getVideoTracks()[0].addEventListener("ended", () => {
      if (generation !== this.generation) return;
      if (this.hasFrame) this.freeze(true);
      else this.reset();
    }, { once: true });
    await video.play();
    const refresh = () => {
      if (generation !== this.generation) return;
      if (video.readyState >= 2 && video.videoWidth) this.draw(video, video.videoWidth, video.videoHeight);
      this.animation = requestAnimationFrame(refresh);
    };
    refresh();
  }

  freeze(allowLastScreenFrame = false, stablePointer = null) {
    if (this.state !== "live" || !this.hasFrame) return false;
    if (this.automatic && !stablePointer) return false;
    if (!allowLastScreenFrame && performance.now() - this.lastFrameAt > 2000) {
      displayNotice(get("capture-error"), "画面暂未更新，请稍候再拍。");
      return false;
    }
    this.closeSource();
    this.state = "frozen";
    this.render();
    displayNotice(get("capture-error"));
    this.hint(this.scene === "solve" ? "拖动框选需要发送的区域，或选择使用整张图。" : "请紧贴实物拖动框选。");
    if (stablePointer) {
      this.pointer = stablePointer;
      this.chooseRegion(suggestedRegion(stablePointer, this.scene), "已锁定食指所指区域。可直接提问，或拖动调整选区。", "suggestion");
    } else if (this.source === "camera") this.detectPointer(this.generation);
    return true;
  }

  async detectPointer(generation) {
    this.hint("正在此帧识别食指。也可以直接拖动框选。");
    let tracker;
    try {
      tracker = await createHandPointer();
      if (this.generation !== generation) return;
      const pointer = tracker.detect(this.canvas).pointer;
      this.pointer = pointer;
      if (this.selected || this.drag) return;
      if (this.targets.length) { this.selectByPointer(); return; }
      if (pointer) this.chooseRegion(suggestedRegion(pointer, this.scene), "已按食指方向预选取景区域。请检查高亮范围，拖动可调整。", "suggestion");
      else this.hint("未识别到明确指向。请拖动框选目标。");
    } catch {
      if (this.generation === generation && !this.selected) this.hint("手势识别暂不可用。请拖动框选目标。");
    } finally { tracker?.close(); }
  }

  position(event) {
    const bounds = this.canvas.getBoundingClientRect();
    return { x: clamp((event.clientX - bounds.left) / bounds.width),
      y: clamp((event.clientY - bounds.top) / bounds.height) };
  }

  showRegion(region) {
    const roi = get("roi");
    roi.hidden = !region;
    if (region) Object.assign(roi.style, { left: region.x * 100 + "%", top: region.y * 100 + "%",
      width: region.width * 100 + "%", height: region.height * 100 + "%" });
  }

  chooseRegion(region, text, kind = "manual") {
    this.onSelectionChange?.();
    this.region = region;
    this.selected = true;
    this.selectionKind = kind;
    for (const button of get("target-list").querySelectorAll("button")) {
      button.setAttribute("aria-pressed", String(kind === "target" && button.dataset.target === String(region?.id)));
    }
    this.showRegion(region);
    this.hint(text);
  }

  selectByPointer() {
    if (this.selectionKind === "manual" || this.selectionKind === "target" || this.drag) return;
    const match = this.source === "camera" && this.pointer ? matchTargets(this.pointer, this.targets) : null;
    if (match) {
      this.chooseRegion(match.target, "食指命中「" + match.target.label + "」。可点击其他候选或重新框选。", "target");
    } else {
      this.selected = false;
      this.selectionKind = null;
      this.region = null;
      this.showRegion(null);
      this.hint("请选择下方候选，或在图上拖动框选需要的区域。");
    }
  }

  async identify() {
    if (this.scene !== "solve" || this.state !== "frozen" || this.abortRegions) return;
    const generation = this.generation;
    const controller = new AbortController();
    this.abortRegions = controller;
    get("regions").disabled = true;
    get("regions").textContent = "正在识别整图…";
    displayNotice(get("capture-error"));
    try {
      const result = await api("/api/regions", { method: "POST", signal: controller.signal,
        data: { scene: this.scene, image: encodeCrop(this.canvas, null) } });
      if (generation !== this.generation) return;
      const targets = Array.isArray(result.targets) ? result.targets : [];
      this.targets = targets.filter(t => typeof t.label === "string" && Number.isFinite(t.x) && Number.isFinite(t.y)
        && Number.isFinite(t.width) && t.width > 0 && Number.isFinite(t.height) && t.height > 0);
      const list = get("target-list");
      list.replaceChildren();
      for (const target of this.targets) {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = target.label;
        button.dataset.target = target.id;
        button.setAttribute("aria-pressed", "false");
        button.onclick = () => this.chooseRegion(target, "已选择「" + target.label + "」。", "target");
        list.append(button);
      }
      list.hidden = !this.targets.length;
      if (this.targets.length) {
        if (this.selectionKind === "target") this.selectionKind = "suggestion";
        this.selectByPointer();
        if (this.selectionKind === "manual") this.hint("已保留手动选区。也可点击候选名称切换目标。");
      } else this.hint("未发现可选目标。可使用当前选区，或在图上重新框选。");
    } catch (error) {
      if (generation === this.generation) displayNotice(get("capture-error"), error.message + " 可继续手动框选。");
    } finally {
      if (generation === this.generation) {
        this.abortRegions = null;
        get("regions").disabled = false;
        this.render();
      }
    }
  }

  image() {
    if (this.source === "text") return undefined;
    if (this.state !== "frozen") throw new Error(this.automatic ? "请先打开摄像头，点击“开始识别”，再用食指指向实物并保持。" : "请先打开取景并拍下要提问的画面。");
    if (this.scene === "encyclopedia" && (!this.region || this.region.width * this.region.height >= .99)) {
      throw new Error("请紧贴实物框选，排除周围环境后再检索。");
    }
    if (!this.selected) throw new Error("请在图上拖动框选区域，或点击“使用整张图”。");
    return encodeCrop(this.canvas, this.region);
  }
}
