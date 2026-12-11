import { drawFrame, targets } from "./overlay.mjs";
import { createPublisher } from "./publisher.mjs";

const get = (id) => document.getElementById(id);
const video = get("video");
const sharedCamera = Boolean(document.querySelector('meta[name="sae-camera"][content="shared"]'));
const sharedCanvas = get("shared-camera");
if (sharedCamera) {
  get("return-app").hidden = false;
  video.hidden = true;
  sharedCanvas.hidden = false;
}
const canvas = get("overlay");
const button = get("camera-toggle");
const notice = get("notice");
let current = null;
let previousRelease = Promise.resolve();

function write(id, value) {
  const element = get(id);
  if (element.textContent !== value) element.textContent = value;
}

function cameraState(label, state) {
  write("camera-state", label);
  get("camera-state").dataset.state = state;
}

function showStandby(title, help) {
  write("stage-title", title);
  write("stage-help", help);
  get("standby").hidden = false;
}

function resetReadings() {
  for (const id of ["hand-count", "left-hand", "right-hand", "coordinates", "resolution"]) {
    write(id, "—");
  }
  write("selection", "待采集");
  write("selection-note", "摄像头启动后开始匹配。");
}

function render(frame, match, source) {
  const active = frame.pointer;
  const count = frame.hands.length;
  write("hand-count", String(count));
  for (const [side, id] of [["Left", "left-hand"], ["Right", "right-hand"]]) {
    const hand = frame.hands.find((candidate) => candidate.handedness === side);
    write(id, hand ? (hand.pointer ? "正在指向" : "已检测") : "未检测到");
  }
  const side = active?.handedness === "Left" ? "左手" : active?.handedness === "Right" ? "右手" : "";
  const pointLabel = side ? side + " · " : "";
  write("coordinates", active ? pointLabel + active.tip.x.toFixed(3) + " / " + active.tip.y.toFixed(3) : "—");
  write("resolution", (source.videoWidth ?? source.width) + " × " + (source.videoHeight ?? source.height));
  write("selection", match ? "区域 " + match.id : (count ? "未匹配" : "未检测到手"));
  let hint = count ? "伸直食指，并收拢其余手指。" : "请将一只手放进画面。";
  if (active) hint = "将指尖移入目标框，或沿框的方向指向它。";
  if (match) hint = match.method === "tip" ? "食指指尖位于目标框内。" : "食指方向与目标框相交。";
  write("selection-note", hint);
  drawFrame(canvas, source, frame, match);
}

const publish = createPublisher((status, ok) => {
  if (status === "tracking" && current) write("bridge", ok ? "已连接" : "未连接");
});

async function claimCamera(session) {
  if (!navigator.locks) return true;
  const waiting = new AbortController();
  const timeout = setTimeout(() => waiting.abort(), 500);
  let unlock;
  const hold = new Promise((resolve) => { unlock = resolve; });
  session.unlock = unlock;
  session.cancelLockWait = () => waiting.abort();
  // A tab that just stopped may still be sending its last empty frame.
  return new Promise((resolve, reject) => {
    navigator.locks.request("super-agent-eye-camera", { signal: waiting.signal }, async () => {
      clearTimeout(timeout);
      resolve(true);
      await hold;
    }).catch((error) => {
      clearTimeout(timeout);
      if (error.name === "AbortError") resolve(false);
      else reject(error);
    });
  });
}

function stop(session, errorMessage = "") {
  if (current !== session) return;
  current = null;
  session.abortPreview?.abort();
  if (sharedCamera) sharedCanvas.width = 1;
  session.cancelLockWait?.();
  clearTimeout(session.timer);
  session.stream?.getTracks().forEach((track) => track.stop());
  video.pause();
  video.srcObject = null;
  if (session.engine) session.engine.close();
  canvas.width = 0;
  resetReadings();
  cameraState(errorMessage ? "启动或采集中断" : "已停止", errorMessage ? "error" : "idle");
  write("bridge", "待采集");
  write("camera-toggle", "启动摄像头");
  showStandby(errorMessage ? "摄像头采集未就绪" : "摄像头已关闭",
    errorMessage ? "请查看提示，调整后可重新启动。" : "启动后可查看手部关键点和食指方向。");
  notice.hidden = !errorMessage;
  notice.textContent = errorMessage;
  const released = session.ownsCamera ? publish("stopped", null) : Promise.resolve();
  previousRelease = released.finally(() => session.unlock?.());
}

function cameraFailure(error) {
  const reasons = {
    NotAllowedError: "浏览器无法访问摄像头。请允许此站点使用摄像头，并检查系统中的摄像头隐私设置。",
    NotFoundError: "找不到摄像头。请连接摄像头，确认系统可以识别设备后重试。",
    NotReadableError: "摄像头暂时不可用。请关闭可能占用摄像头的应用，再重新启动。",
    AbortError: "系统中断了摄像头请求，重新启动摄像头即可重试。",
    SecurityError: "摄像头访问受到浏览器限制。请使用启动器打开本机地址，并允许摄像头权限。",
  };
  return reasons[error?.name] ?? "无法读取摄像头画面，请检查设备与浏览器权限后重试。";
}

function processFrame(session, source) {
  const now = performance.now();
  const frame = session.engine.detect(source, now);
  render(frame, session.sdk.matchTargets(frame.pointer, targets), source);
  get("standby").hidden = true;
  cameraState("采集中", "live");
  if (now - session.lastSent >= 100) {
    session.lastSent = now;
    publish("tracking", frame);
  }
}

function tick(session) {
  if (current !== session) return;
  if (video.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA && video.currentTime !== session.videoTime) {
    session.videoTime = video.currentTime;
    try {
      processFrame(session, video);
    } catch (error) {
      console.error("手势推理失败", error);
      stop(session, "手部识别中断。请重新启动摄像头，若仍出现问题请查看浏览器控制台中的错误。");
      return;
    }
  }
  session.timer = setTimeout(() => tick(session), 32);
}

async function start() {
  const session = { videoTime: -1, lastSent: -Infinity, ownsCamera: false };
  current = session;
  notice.hidden = true;
  notice.textContent = "";
  write("camera-toggle", "停止摄像头");
  cameraState(sharedCamera ? "打开共享相机" : "等待授权", "working");
  showStandby(sharedCamera ? "连接本机摄像头" : "等待摄像头权限",
    sharedCamera ? "正在连接应用的摄像头服务。" : "如浏览器弹出权限提示，请选择允许。");
  let stage = "camera";
  try {
    await previousRelease;
    if (current !== session) return;
    const ownsCamera = await claimCamera(session);
    if (current !== session) { session.unlock?.(); return; }
    if (!ownsCamera) {
      stop(session, "另一个工作台标签页正在采集。请先在该标签页停止摄像头。");
      return;
    }
    session.ownsCamera = true;
    if (!sharedCamera) {
      const stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: "user", width: { ideal: 960 }, height: { ideal: 540 } },
        audio: false,
      });
      if (current !== session) { stream.getTracks().forEach((track) => track.stop()); return; }
      session.stream = stream;
      stream.getVideoTracks()[0].addEventListener("ended", () => {
        stop(session, "摄像头已断开，或系统撤销了访问权限。请检查设备后重新启动。");
      }, { once: true });
      video.srcObject = stream;
      await video.play();
      if (current !== session) return;
    }
    stage = "model";
    cameraState("加载模型", "working");
    showStandby("正在加载手部模型", "模型由本机服务提供。");
    session.sdk = await import("../sdk/index.mjs");
    if (current !== session) return;
    const engine = await session.sdk.createHandPointer();
    if (current !== session) { engine.close(); return; }
    session.engine = engine;
    cameraState("等待画面", "working");
    write("bridge", "连接中");
    if (sharedCamera) {
      stage = "preview";
      session.abortPreview = new AbortController();
      const { nativePreview } = await import("../app/native-preview.mjs");
      if (current !== session) return;
      await nativePreview(session.abortPreview.signal, bitmap => {
        if (current !== session) return;
        if (sharedCanvas.width !== bitmap.width || sharedCanvas.height !== bitmap.height) {
          sharedCanvas.width = bitmap.width;
          sharedCanvas.height = bitmap.height;
        }
        sharedCanvas.getContext("2d").drawImage(bitmap, 0, 0);
        processFrame(session, sharedCanvas);
      });
    } else {
      tick(session);
    }
  } catch (error) {
    if (current !== session) return;
    console.error("摄像头启动失败", error);
    stop(session, stage === "preview" ? error.message : stage === "camera" ? cameraFailure(error) :
      "手部模型加载失败。请确认已完整解压发布包，使用新版 Edge 或 Chrome，并检查浏览器的 WebGL 设置。");
  }
}

const ready = window.isSecureContext && (sharedCamera || navigator.mediaDevices?.getUserMedia) && location.protocol !== "file:";
if (ready) {
  button.disabled = false;
  button.addEventListener("click", () => current ? stop(current) : start());
} else {
  cameraState("浏览器不可用", "error");
  notice.hidden = false;
  notice.textContent = "请使用新版 Edge 或 Chrome，从启动器打开的本机地址访问工作台。";
}
window.addEventListener("pagehide", () => {
  if (current) stop(current);
});
