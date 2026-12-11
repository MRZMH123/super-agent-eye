const SAMPLE_RATE = 16000;
const QUIET_PEAK = 0.0007;
export const voiceHelp = "点击录音，再点击停止。本机中文转写，每段最长 60 秒。";

export function wavBody(samples) {
  const out = new ArrayBuffer(44 + samples.length * 2);
  const data = new DataView(out);
  function label(offset, text) {
    for (let i = 0; i < text.length; i++) data.setUint8(offset + i, text.charCodeAt(i));
  }
  label(0, "RIFF"); data.setUint32(4, out.byteLength - 8, true); label(8, "WAVE");
  label(12, "fmt "); data.setUint32(16, 16, true); data.setUint16(20, 1, true);
  data.setUint16(22, 1, true); data.setUint32(24, SAMPLE_RATE, true);
  data.setUint32(28, SAMPLE_RATE * 2, true); data.setUint16(32, 2, true);
  data.setUint16(34, 16, true); label(36, "data");
  data.setUint32(40, samples.length * 2, true);
  for (let i = 0; i < samples.length; i++) data.setInt16(44 + 2 * i, samples[i], true);
  return out;
}

function microphoneError(error) {
  const hints = {
    NotAllowedError: "麦克风权限被拒绝。请在浏览器地址栏和系统隐私设置中允许麦克风，再点录音。",
    NotFoundError: "没有找到麦克风。请连接输入设备后重试。",
    NotReadableError: "麦克风无法读取。请检查系统默认输入设备和设备占用情况。",
    SecurityError: "浏览器阻止了麦克风访问。请从启动器打开本机应用。",
  };
  return hints[error.name] ?? "麦克风未能启动。请检查输入设备、浏览器权限，并用当前版本的 Chrome 或 Edge 重试。";
}

export class VoiceInput {
  constructor({ update, transcript }) {
    this.update = update;
    this.transcript = transcript;
    this.session = null;
  }

  get available() {
    return Boolean(globalThis.isSecureContext && navigator.mediaDevices?.getUserMedia &&
      globalThis.AudioContext && globalThis.AudioWorkletNode);
  }

  change(session, state, message, seconds = 0, level = 0) {
    if (this.session !== session) return;
    session.state = state;
    this.update({ state, message, seconds, level });
  }

  releaseMic(session) {
    clearTimeout(session.watchdog);
    session.stream?.getTracks().forEach(t => t.stop());
    session.stream = null;
    session.source?.disconnect();
    session.source = null;
    if (session.node) {
      session.node.port.onmessage = null;
      session.node.port.close();
      session.node.disconnect();
      session.node = null;
    }
    if (session.context && session.context.state !== "closed") session.context.close().catch(() => {});
    session.context = null;
  }

  cancel(message = voiceHelp) {
    const session = this.session;
    this.session = null;
    if (session) {
      clearTimeout(session.requestTimeout);
      session.controller.abort();
      this.releaseMic(session);
    }
    this.update({ state: "idle", message, seconds: 0, level: 0 });
  }

  async start() {
    if (this.session || !this.available) return;
    const session = { controller: new AbortController(), state: "opening" };
    this.session = session;
    this.change(session, "opening", "正在打开麦克风，请在浏览器提示中允许录音。");
    try {
      // Arm the audio engine from the click itself, before the permission prompt.
      const context = new AudioContext({ sampleRate: SAMPLE_RATE, latencyHint: "interactive" });
      session.context = context;
      if (context.sampleRate !== SAMPLE_RATE) throw new Error("Unsupported recording rate");
      const microphone = navigator.mediaDevices.getUserMedia({ video: false,
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } }).then(stream => {
        if (this.session !== session) { stream.getTracks().forEach(t => t.stop()); return; }
        session.stream = stream;
        session.watchdog = setTimeout(() => {
          if (this.session === session) this.cancel("麦克风已获授权，但未收到音频。请检查系统输入设备后重试。");
        }, 8000);
        for (const track of stream.getAudioTracks()) {
          track.addEventListener("ended", () => {
            if (this.session === session && ["opening", "recording"].includes(session.state)) {
              this.cancel("麦克风已断开，请重新连接后录音。");
            }
          }, { once: true });
        }
      });
      await Promise.all([microphone, context.resume(), context.audioWorklet.addModule(new URL("./voice-worklet.mjs", import.meta.url))]);
      if (this.session !== session) return;
      session.source = context.createMediaStreamSource(session.stream);
      session.node = new AudioWorkletNode(context, "sae-voice-recorder", {
        numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1],
        channelCount: 1, channelCountMode: "explicit", channelInterpretation: "speakers",
      });
      session.node.onprocessorerror = () => { if (this.session === session) this.cancel("录音处理已中断，请重新录制。"); };
      session.node.port.onmessage = ({ data }) => {
        if (this.session !== session) return;
        if (data.type === "complete") { this.transcribe(session, data); return; }
        if (session.state === "finishing") return;
        clearTimeout(session.watchdog);
        const message = data.seconds >= 1.5 && data.peak < QUIET_PEAK
          ? "没有检测到音量，请检查麦克风是否静音。"
          : "正在录音，说完后点击停止。";
        this.change(session, "recording", message, data.seconds, data.level);
      };
      session.source.connect(session.node);
      session.node.connect(context.destination);
    } catch (error) {
      if (this.session === session) this.cancel(microphoneError(error));
    }
  }

  stop() {
    const session = this.session;
    if (session?.state !== "recording") return;
    this.change(session, "finishing", "正在结束录音…");
    session.node.port.postMessage("finish");
    session.stream?.getTracks().forEach(t => t.stop());
    session.watchdog = setTimeout(() => {
      if (this.session === session) this.cancel("录音未正常结束，请重新录制。");
    }, 2500);
  }

  async transcribe(session, { samples, peak }) {
    this.releaseMic(session);
    if (peak < QUIET_PEAK) { this.cancel("没有录到声音。请检查麦克风是否静音，再重新录制。"); return; }
    if (samples.length < SAMPLE_RATE / 5) { this.cancel("录音太短，请重新录制并说完整个问题。"); return; }
    this.change(session, "transcribing", "正在本机转写中文，麦克风已关闭。");
    session.requestTimeout = setTimeout(() => {
      if (this.session === session) this.cancel("本机语音转写超时。请稍后重试，或直接输入文字。");
    }, 120000);
    try {
      const response = await fetch("/api/speech/transcribe", {
        method: "POST", headers: { "Content-Type": "audio/wav" }, body: wavBody(samples),
        signal: session.controller.signal, cache: "no-store",
      });
      const data = await response.json().catch(() => ({}));
      if (this.session !== session) return;
      if (!response.ok) {
        this.cancel(typeof data.detail === "string" ? data.detail : "本机语音转写服务未能完成识别，请重试。");
        return;
      }
      const text = typeof data.text === "string" ? data.text.trim() : "";
      const feedback = text ? this.transcript(text) : null;
      this.cancel(feedback ?? (text ? "语音已转成文字，可编辑后提交。" : "没有识别出文字，请靠近麦克风说话后重试。"));
    } catch {
      if (this.session === session) this.cancel("无法连接本机语音转写服务。请双击 Start.cmd 重新打开工作台，再重试。");
    }
  }
}
