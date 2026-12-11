import { api, displayNotice } from "./common.mjs";
import { Capture } from "./capture.mjs";
import { WorkDashboard } from "./work.mjs";
import { VoiceInput, voiceHelp } from "./voice.mjs";
import { CropReview } from "./encyclopedia-review.mjs";
import { Navigation } from "./navigation.mjs";

const get = id => document.getElementById(id);
const views = { work: ["工作协助", "工作总结"], solve: ["工作协助", "题目解答"],
  encyclopedia: ["生活", "万物百科"], navigation: ["生活", "导航"] };
const drafts = new Map();
const edition = new URLSearchParams(location.search).get("edition") === "mobile" ? "mobile" : "desktop";
const capture = new Capture(edition), work = new WorkDashboard();
const review = new CropReview();
const navigation = new Navigation();
capture.onSelectionChange = clearRecognition;
const voice = new VoiceInput({ update: showVoiceState, transcript: text => {
  const input = get("question");
  input.value = (input.value.trimEnd() + (input.value.trim() ? "\n" : "") + text).slice(0, input.maxLength);
} });
let view, page, configured = null, asking = false;
let objectContext = "";
let selectionVersion = 0;

function clearRecognition() {
  ++selectionVersion;
  review.clear();
  objectContext = "";
  get("followup").hidden = true;
  get("object-answer").textContent = "";
  if (view === "encyclopedia") {
    get("answer").textContent = emptyAnswer();
    get("answer-model").textContent = "";
  }
}

function allowQuestions(context) {
  objectContext = context;
  get("followup").hidden = !context;
}

function emptyAnswer() { return view === "solve" ? "提交题目后，解答会显示在这里。" : "框选实物或输入描述，查看百科回答。"; }
function setBusy(value) {
  asking = value;
  for (const control of [get("capture"), get("modes"), get("question").parentElement]) control.inert = value;
  get("model").disabled = value;
  get("fallback").inert = get("followup").inert = value;
  get("answer").setAttribute("aria-busy", String(value));
  get("submit-question").disabled = get("ask-object").disabled = value || Boolean(voice.session);
  get("submit-question").textContent = value ? "正在处理…" : view === "solve" ? "提交题目" : "查询百科";
}

function setMode(mode) {
  stopSpeech();
  capture.configure(view, mode);
  for (const btn of document.querySelectorAll("[data-mode]")) btn.setAttribute("aria-pressed", String(btn.dataset.mode === mode));
  get("send-hint").textContent = view === "encyclopedia" ? "图库先按选区特征检索。具体问题会发送给所选模型，图片经你核对并同意后才会发送。"
    : mode === "text" ? "提交时将文字发送至 DeepSeek。" : "提交时仅将已确认的图像区域和问题发送至 DeepSeek。";
  displayNotice(get("ask-error"));
}

function showVoiceState({ state, message, seconds, level }) {
  const button = get("voice"), hint = get("voice-hint");
  button.dataset.state = state;
  button.textContent = ({ idle: "开始录音", opening: "取消启用", recording: "停止并转写",
    finishing: "正在结束…", transcribing: "取消转写" })[state];
  button.setAttribute("aria-pressed", String(state === "recording"));
  button.disabled = !voice.available || state === "finishing";
  get("submit-question").disabled = get("ask-object").disabled = asking || state !== "idle";
  get("voice-meter").hidden = state !== "recording";
  get("voice-level").value = Math.min(1, (level || 0) * 6);
  get("voice-seconds").textContent = Math.floor(seconds || 0) + " 秒";
  const status = voice.available ? message : "当前页面无法访问麦克风。请用新版 Chrome 或 Edge 从本机启动器打开，也可输入文字。";
  if (hint.textContent !== status) hint.textContent = status;
}

function stopSpeech() { voice.cancel(voiceHelp); }

function startVoice() {
  if (voice.session?.state === "recording") { voice.stop(); return; }
  if (voice.session) { voice.cancel("已取消，本次录音不会写入问题。"); return; }
  if (capture.state === "live" && !capture.automatic) capture.freeze();
  voice.start();
}

async function loadSettings(signal) {
  try {
    const data = await api("/api/settings", { signal });
    if (signal.aborted) return;
    configured = data.configured;
    get("key-status").textContent = configured ? "已配置" : "需要 API Key";
    get("settings").open = !configured && view === "solve";
    if (view === "encyclopedia") get("key-hint").textContent = data.encyclopediaCloud
      ? "本机密钥用于文字问答。图库检索和库外识别使用已配置的百科服务。"
      : "图库可直接检索。库外在线识别和文字问答使用本机配置的模型密钥。";
  } catch (error) {
    if (signal.aborted) return;
    get("key-status").textContent = "读取失败";
    get("key-hint").textContent = "无法读取本机模型配置。请检查本机服务，可再次保存密钥或重试提交。";
  }
}

async function saveKey(event) {
  event.preventDefault();
  const signal = page.signal;
  const field = get("api-key"), button = get("key-form").querySelector("button");
  const apiKey = field.value.trim();
  if (!apiKey) return;
  field.value = "";
  button.disabled = true;
  get("key-hint").textContent = "正在保存…";
  try {
    const result = await api("/api/settings/key", { method: "POST", data: { apiKey }, signal });
    if (signal.aborted) return;
    configured = result.configured;
    get("key-status").textContent = configured ? "已配置" : "需要 API Key";
    get("key-hint").textContent = "密钥已载入本次本机服务。";
    displayNotice(get("ask-error"));
  } catch (error) {
    if (!signal.aborted) get("key-hint").textContent = error.message;
  } finally { if (!signal.aborted) button.disabled = false; }
}

const reviewHint = "请核对下方的脱敏选区。确认发送后，在线视觉模型会根据这张图回答。";

function identificationOnly(question) {
  const text = question.replace(/[\s,，。.!！?？]/gu, "");
  return !text || /^(?:请问)?(?:这|那|它|这个|那个|这件东西|这个东西|图中|图里|图片里|图片中)?(?:是(?:个|件)?什么(?:东西|物品|物体)?|叫什么(?:名字)?|是什么名字)(?:呢|呀|啊|吗)?$/u.test(text);
}

function queryText(question, model, signal, context = "") {
  return api("/api/encyclopedia/question", { method: "POST", signal, data: { question, model, context } });
}

async function lookupObject(image, question, model, signal, version) {
  const answer = get("answer"), label = get("answer-model");
  const current = () => !signal.aborted && selectionVersion === version;
  let context = "";
  if (image) {
    answer.textContent = "正在匹配参考图库…";
    const result = await api("/api/encyclopedia", { method: "POST", signal, data: { image } });
    if (!current()) return;
    if (result.status === "matched") {
      context = result.answer;
      answer.textContent = context;
      label.textContent = result.name || "参考图库";
      allowQuestions(context);
      if (identificationOnly(question)) return;
    } else {
      const identify = identificationOnly(question);
      const useLocalModel = result.reviewProvider === "deepseek" || !identify || Boolean(result.catalogIssue && configured);
      review.offer(image, result.reviewTicket, question, useLocalModel);
      if (identify) {
        answer.textContent = reviewHint;
        await review.prepare(signal);
        return;
      }
    }
  }
  if (context) get("object-answer").textContent = "正在查询这个问题…";
  else answer.textContent = "正在根据你的文字描述查询…";
  try {
    const result = await queryText(question, model, signal, context);
    if (!current()) return;
    if (context) get("object-answer").textContent = result.answer;
    else {
      answer.textContent = result.answer;
      label.textContent = "依据文字描述 · " + (result.model || model);
      allowQuestions(result.answer);
    }
  } catch (error) {
    if (!current()) return;
    get("object-answer").textContent = "";
    if (configured === false) get("settings").open = true;
    throw error;
  }
}

async function submit() {
  if (asking) return;
  const signal = page.signal;
  displayNotice(get("ask-error"));
  if (view === "solve" && configured === false) {
    get("settings").open = true;
    get("api-key").focus();
    displayNotice(get("ask-error"), "请先配置 DeepSeek API Key，再提交。当前文字和选区已保留。");
    return;
  }
  const question = get("question").value.trim(), model = get("model").value;
  const lookup = view === "encyclopedia";
  let version = selectionVersion;
  try {
    if (capture.source === "text" && !question) throw new Error("请输入题目，或使用语音输入。");
    const textOnly = lookup && capture.state === "idle" && !identificationOnly(question);
    const image = textOnly ? undefined : capture.image();
    clearRecognition();
    version = selectionVersion;
    stopSpeech();
    setBusy(true);
    get("answer-model").textContent = "";
    if (lookup) {
      await lookupObject(image, question, model, signal, version);
      return;
    }
    get("answer").textContent = "正在等待模型回答…";
    const result = await api("/api/solve", { method: "POST", data: { question, image, model }, signal });
    if (signal.aborted) return;
    get("answer").textContent = result.answer;
    get("answer-model").textContent = Array.isArray(result.modelsUsed) ? result.modelsUsed.join(" → ") : result.model;
  } catch (error) {
    if (signal.aborted || version !== selectionVersion) return;
    displayNotice(get("ask-error"), error.message);
    if (asking && !objectContext) get("answer").textContent = review.miss || review.preview
      ? "可以预览选区后继续在线识别，也可以修改文字后重新查询。" : "可按提示调整后重新提交。";
  } finally { if (!signal.aborted) setBusy(false); }
}

async function fallback(send) {
  if (asking || view !== "encyclopedia") return;
  const signal = page.signal, version = selectionVersion;
  setBusy(true);
  displayNotice(get("ask-error"));
  try {
    if (send) {
      if (review.useLocalModel && configured === false) {
        get("settings").open = true;
        get("api-key").focus();
        throw new Error("请配置 DeepSeek API Key 后再次发送。已保留这张预览和提交的问题。");
      }
      const result = await review.send(signal);
      if (signal.aborted || version !== selectionVersion) return;
      get("answer").textContent = result.answer;
      get("answer-model").textContent = result.source === "vlm" ? (review.useLocalModel ? "DeepSeek Flash" : "在线视觉模型") : "";
      review.clear();
      if (result.source === "vlm") allowQuestions(result.answer);
    } else await review.prepare(signal);
  } catch (error) {
    if (!signal.aborted && version === selectionVersion) displayNotice(get("ask-error"), error.message);
  } finally { if (!signal.aborted) setBusy(false); }
}

async function askObject() {
  if (asking || view !== "encyclopedia" || !objectContext) return;
  const signal = page.signal, question = get("question").value.trim(), version = selectionVersion;
  if (!question) {
    get("question").focus();
    displayNotice(get("ask-error"), "请输入要了解的问题，也可以使用语音输入。");
    return;
  }
  if (configured === false) {
    get("settings").open = true;
    get("api-key").focus();
    displayNotice(get("ask-error"), "文字问答需要本机 DeepSeek 密钥。");
    return;
  }
  stopSpeech();
  setBusy(true);
  displayNotice(get("ask-error"));
  try {
    const result = await queryText(question, get("model").value, signal, objectContext);
    if (!signal.aborted && version === selectionVersion) get("object-answer").textContent = result.answer;
  } catch (error) {
    if (!signal.aborted && version === selectionVersion) displayNotice(get("ask-error"), error.message);
  } finally { if (!signal.aborted) setBusy(false); }
}

function isQuestion(name) { return name === "solve" || name === "encyclopedia"; }

function route() {
  const id = location.hash.slice(1);
  const next = Object.hasOwn(views, id) ? id : "work";
  if (view === next) return;
  if (isQuestion(view)) {
    const keepAnswer = view === "solve" && !asking;
    drafts.set(view, { question: get("question").value, model: get("model").value,
      answer: keepAnswer ? get("answer").textContent : "", answerModel: keepAnswer ? get("answer-model").textContent : "" });
    stopSpeech();
    capture.reset();
    get("api-key").value = "";
  }
  work.close();
  if (view === "navigation") navigation.close();
  page?.abort();
  page = new AbortController();
  configured = null;
  view = next;
  for (const link of document.querySelectorAll("[data-view]")) {
    if (link.dataset.view === view) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  get("domain").textContent = views[view][0];
  get("view-title").textContent = views[view][1];
  get("edition").hidden = view !== "encyclopedia";
  if (view === "encyclopedia") {
    const mobile = edition === "mobile";
    const nextURL = new URL(location.href);
    if (mobile) nextURL.searchParams.delete("edition"); else nextURL.searchParams.set("edition", "mobile");
    nextURL.hash = "encyclopedia";
    get("edition-name").textContent = mobile ? "手机版" : "电脑版";
    get("edition-link").textContent = mobile ? "切换到电脑版" : "切换到手机版";
    get("edition-link").href = nextURL.href;
  }
  document.title = views[view][1] + " · Super Agent Eye";
  get("work-panel").hidden = view !== "work";
  get("navigation-panel").hidden = view !== "navigation";
  get("ask").hidden = !isQuestion(view);
  if (view === "work") work.open();
  if (view === "navigation") navigation.open(page.signal);
  if (!isQuestion(view)) return;
  const solve = view === "solve", saved = drafts.get(view);
  get("modes").hidden = !solve;
  get("model-label").textContent = solve ? "回答模型" : "文字问答模型";
  get("question-label").textContent = solve ? "题目与问题" : "想了解什么？（可选）";
  get("question").placeholder = solve ? "输入题目，或描述你想了解的解题步骤…" : "例如：保温杯上的 304 是什么意思？";
  get("question").value = saved?.question ?? "";
  get("model").value = saved?.model ?? "flash";
  get("answer-title").textContent = solve ? "解答" : "百科回答";
  get("answer-model").textContent = saved?.answerModel ?? "";
  get("answer").textContent = saved?.answer || emptyAnswer();
  get("settings").open = false;
  get("settings").hidden = false;
  get("key-status").textContent = "读取中…";
  get("key-hint").textContent = solve ? "密钥仅在本机服务运行期间使用。" : "本地图库可直接检索。库外在线识别使用本机配置的模型密钥。";
  get("key-form").querySelector("button").disabled = false;
  setBusy(false);
  setMode(solve ? "text" : "camera");
  loadSettings(page.signal);
}

get("voice").onclick = startVoice;
document.querySelector(".skip").onclick = event => { event.preventDefault(); get("main").focus(); };
get("regions").onclick = () => {
  if (configured === false) {
    get("settings").open = true;
    get("api-key").focus();
    displayNotice(get("capture-error"), "请先配置 DeepSeek API Key，或直接手动框选。");
    return;
  }
  capture.identify();
};
get("key-form").onsubmit = saveKey;
get("review-crop").onclick = () => fallback(false);
get("send-crop").onclick = () => fallback(true);
get("ask-object").onclick = askObject;
get("submit-question").onclick = submit;
for (const btn of document.querySelectorAll("[data-mode]")) btn.onclick = () => setMode(btn.dataset.mode);
get("calendar").textContent = new Intl.DateTimeFormat("zh-CN", { month: "long", day: "numeric", weekday: "long" }).format(new Date());
window.addEventListener("hashchange", route);
window.addEventListener("pagehide", () => { work.close(); capture.reset(); stopSpeech(); navigation.close(); page?.abort(); });
window.addEventListener("pageshow", event => { if (event.persisted) { view = undefined; route(); } });
route();
