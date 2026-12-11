import { api, clamp } from "./common.mjs";

const get = id => document.getElementById(id);

export class CropReview {
  constructor() {
    this.canvas = get("review-image");
    this.clear();
    this.canvas.onpointerdown = event => {
      if (!this.preview || this.drag || event.button !== 0 || this.masks.length >= 32) return;
      this.canvas.setPointerCapture(event.pointerId);
      this.drag = { id: event.pointerId, start: this.position(event) };
    };
    this.canvas.onpointermove = event => {
      if (this.drag?.id === event.pointerId) this.draw(this.rectangle(event));
    };
    this.canvas.onpointerup = event => {
      if (this.drag?.id !== event.pointerId) return;
      const box = this.rectangle(event);
      this.drag = null;
      if (box.right > box.left && box.bottom > box.top) this.masks.push(box);
      this.changed();
    };
    this.canvas.onpointercancel = () => { this.drag = null; this.draw(); };
    get("undo-mask").onclick = () => { this.masks.pop(); this.changed(); };
    get("image-consent").onchange = () => { get("send-crop").disabled = !get("image-consent").checked; };
  }

  clear() {
    this.miss = this.preview = this.drag = null;
    this.useLocalModel = false;
    this.question = "";
    get("review-question").textContent = "";
    this.masks = [];
    this.canvas.width = this.canvas.height = 1;
    get("fallback").hidden = get("review").hidden = true;
    get("image-consent").checked = false;
    get("send-crop").disabled = get("undo-mask").disabled = true;
  }

  offer(image, ticket, question, useLocalModel) {
    this.clear();
    this.miss = { image, ticket };
    this.question = question;
    this.useLocalModel = useLocalModel;
    get("review-question").textContent = "本次问题：" + (question || "这是什么？");
    get("consent-scope").textContent = useLocalModel && question ? "这张裁剪图和上述问题" : "这张裁剪图";
    get("consent-destination").textContent = useLocalModel ? "DeepSeek Flash" : "已配置的独立百科服务及其视觉模型";
    get("fallback").hidden = get("review-crop").hidden = false;
  }

  async prepare(signal) {
    const miss = this.miss;
    if (!miss) return;
    const preview = await api("/api/encyclopedia/preview", { method: "POST", data: miss, signal });
    const bitmap = new Image();
    bitmap.src = preview.image;
    await bitmap.decode();
    if (signal.aborted || this.miss !== miss) return;
    this.miss = null;
    this.preview = { ...preview, bitmap };
    this.canvas.width = bitmap.naturalWidth;
    this.canvas.height = bitmap.naturalHeight;
    get("review-crop").hidden = true;
    get("review").hidden = false;
    this.changed();
  }

  position(event) {
    const rect = this.canvas.getBoundingClientRect();
    return { x: Math.round(this.canvas.width * clamp((event.clientX - rect.left) / rect.width)),
      y: Math.round(this.canvas.height * clamp((event.clientY - rect.top) / rect.height)) };
  }

  rectangle(event) {
    const a = this.drag.start, b = this.position(event);
    return { left: Math.min(a.x, b.x), top: Math.min(a.y, b.y), right: Math.max(a.x, b.x), bottom: Math.max(a.y, b.y) };
  }

  draw(extra) {
    if (!this.preview) return;
    const ctx = this.canvas.getContext("2d");
    ctx.drawImage(this.preview.bitmap, 0, 0);
    ctx.fillStyle = "black";
    for (const b of extra ? [...this.masks, extra] : this.masks) {
      ctx.fillRect(b.left, b.top, b.right - b.left, b.bottom - b.top);
    }
  }

  changed() {
    this.draw();
    get("undo-mask").disabled = !this.masks.length;
    get("image-consent").checked = false;
    get("send-crop").disabled = true;
  }

  async send(signal) {
    if (!this.preview || !get("image-consent").checked) throw new Error("请先核对预览并同意发送。");
    const { image, ticket } = this.preview;
    return api("/api/encyclopedia/identify", { method: "POST", signal, data: {
      image, ticket, masks: this.masks, consent: true, useLocalModel: this.useLocalModel,
      question: this.useLocalModel ? this.question : "",
    } });
  }
}
