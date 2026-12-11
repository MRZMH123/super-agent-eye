import { api, displayNotice } from "./common.mjs";
import { NavigationCamera } from "./navigation-camera.mjs";
import { VoiceInput } from "./voice.mjs";

const get = id => document.getElementById("nav-" + id);
const voiceHelp = "可说地点名称，转写后可编辑。选好终点也可说“带我去这里”开始规划。";
const distance = meters => meters < 1000 ? Math.round(meters) + " 米" : (meters / 1000).toFixed(1) + " 公里";

function mapLink(origin, destination) {
  const point = place => [place.location.lng, place.location.lat, place.name.replaceAll(",", "，")].join(",");
  const url = new URL("https://uri.amap.com/navigation");
  url.search = new URLSearchParams({
    from: point(origin), to: point(destination), mode: "walk", coordinate: "gaode", src: "SuperAgentEye", callnative: "1",
  }).toString();
  return url.href;
}

function browserPosition() {
  if (!navigator.geolocation) throw new Error("当前浏览器无法定位。请手动搜索起点。");
  return new Promise((resolve, reject) => navigator.geolocation.getCurrentPosition(resolve, error => {
    const message = { 1: "未获定位权限", 2: "设备无法确定位置", 3: "定位超时" }[error.code] || "定位失败";
    reject(new Error(message + "。请手动搜索起点，或重新定位。"));
  }, { enableHighAccuracy: true, timeout: 12000, maximumAge: 0 }));
}

function navigationError(error, operation) {
  if (!error.status) return error.message;
  if (error.status === 429) return "导航请求暂时受限，请稍后再试。";
  if ([400, 404, 422].includes(error.status)) return operation === "route"
    ? "未能规划步行路线，请调整起点或终点后重试。"
    : "未能找到对应位置，请换一个地名或手动选择地点。";
  return "导航服务暂时不可用，请稍后重试。如果问题持续，请联系应用维护者。";
}

export class Navigation {
  constructor() {
    this.requests = new Map();
    this.camera = new NavigationCamera(place => this.select("destination", place));
    this.voice = new VoiceInput({
      update: ({ state, message }) => {
        get("voice").textContent = { idle: "说出目的地", opening: "取消启用", recording: "停止并转写",
          finishing: "正在结束…", transcribing: "取消转写" }[state];
        get("voice").setAttribute("aria-pressed", String(state === "recording"));
        get("voice").disabled = !this.voice.available || state === "finishing";
        get("voice-hint").textContent = this.voice.available ? message : "当前浏览器无法录音，可输入地点名称。";
      },
      transcript: text => {
        const command = text.replace(/[\s，。！？、,.!?]/gu, "");
        if (/^(?:请)?(?:带我去这[里儿]|导航到这[里儿]|怎么走|开始导航|规划路线)$/u.test(command)) {
          if (this.origin && this.destination) {
            this.plan();
            return "已收到指路指令，请查看步行指引。";
          }
          return "请先选择起点和终点，再说“带我去这里”。";
        }
        get("destination").value = (command.replace(/^(?:请)?(?:带我去|我要去|导航到|我想去|去)/u, "") || text).slice(0, 80);
        this.edit("destination");
        get("destination").focus();
        return "已填入目的地，可编辑后搜索或查找起点附近地点。";
      },
    });
    for (const type of ["origin", "destination"]) {
      get(type + "-form").onsubmit = event => { event.preventDefault(); this.search(type); };
      get(type).oninput = () => this.edit(type);
    }
    get("nearby").onclick = () => this.search("destination", true);
    get("locate").onclick = () => this.locate();
    get("plan").onclick = () => this.plan();
    get("voice").onclick = () => {
      if (this.voice.session?.state === "recording") this.voice.stop();
      else if (this.voice.session) this.voice.cancel(voiceHelp);
      else this.voice.start();
    };
  }

  open(signal) {
    this.signal = signal;
    this.origin = this.destination = null;
    for (const type of ["origin", "destination"]) {
      get(type).value = "";
      get(type + "-status").textContent = "";
      this.clearPlaces(type);
    }
    displayNotice(get("error"));
    this.voice.cancel(voiceHelp);
    this.clearRoute();
  }

  close() {
    this.signal = null;
    for (const controller of this.requests.values()) controller.abort();
    this.requests.clear();
    this.voice.cancel(voiceHelp);
    this.camera.close();
    this.camera.setPlaces(null, []);
    this.origin = this.destination = null;
    this.clearRoute();
  }

  cancel(key) {
    this.requests.get(key)?.abort();
    this.requests.delete(key);
  }

  async run(key, action) {
    if (!this.signal || this.signal.aborted) return;
    this.cancel(key);
    const controller = new AbortController();
    this.requests.set(key, controller);
    try { await action(controller.signal); }
    catch (error) {
      if (!controller.signal.aborted) {
        get(key + "-status").textContent = "";
        displayNotice(get("error"), navigationError(error, key));
      }
    }
    finally {
      if (this.requests.get(key) === controller) this.requests.delete(key);
    }
  }

  clearRoute() {
    this.cancel("route");
    get("plan").disabled = !(this.origin && this.destination);
    get("itinerary").textContent = this.origin || this.destination
      ? (this.origin?.name ?? "待选起点") + " → " + (this.destination?.name ?? "待选终点")
      : "选定起点与终点后，可查看步行路线。";
    get("route-status").textContent = "";
    get("map-link").hidden = true;
    get("map-link").removeAttribute("href");
    get("steps").replaceChildren();
    get("steps").hidden = true;
    get("nearby").disabled = !this.origin;
  }

  clearPlaces(type) {
    const list = get(type + "-results");
    list.replaceChildren();
    list.hidden = true;
    if (type === "destination") {
      this.nearby = false;
      this.camera.setSelection(null);
      this.camera.setPlaces(this.origin?.location, []);
    }
  }

  edit(type) {
    this.cancel(type);
    this[type] = null;
    get(type + "-status").textContent = "";
    this.clearPlaces(type);
    if (type === "origin") this.originChanged();
    this.clearRoute();
    displayNotice(get("error"));
  }

  originChanged() {
    if (this.nearby) {
      this.cancel("destination");
      this.clearPlaces("destination");
      this.destination = null;
      get("destination-status").textContent = "";
    }
    this.camera.setPlaces(this.origin?.location, []);
  }

  locate() {
    this.edit("origin");
    get("origin").value = "";
    get("origin-status").textContent = "正在获取当前位置…";
    this.run("origin", async signal => {
      const { coords } = await browserPosition();
      if (signal.aborted) return;
      const { location } = await api("/api/navigation/locate", { method: "POST", signal,
        data: { lng: coords.longitude, lat: coords.latitude } });
      if (signal.aborted) return;
      const accuracy = Number.isFinite(coords.accuracy) ? "，定位精度约 " + distance(coords.accuracy) : "";
      this.select("origin", { name: "我的位置", location });
      get("origin-status").textContent = "已使用当前位置" + accuracy + "。";
    });
  }

  search(type, nearby = false) {
    const query = get(type).value.trim();
    if ((!nearby && !query) || (nearby && !this.origin)) {
      displayNotice(get("error"), nearby ? "请先选择起点。" : "请输入地点名称，可加上城市名。");
      get(nearby ? "origin" : type).focus();
      return;
    }
    this.edit(type);
    if (nearby) this.nearby = true;
    const status = get(type + "-status");
    status.textContent = "正在搜索高德地点…";
    const data = nearby ? { query, origin: this.origin.location } : { query };
    this.run(type, async signal => {
      const { places } = await api("/api/navigation/places", { method: "POST", data, signal });
      if (signal.aborted) return;
      const list = get(type + "-results");
      for (const place of places) {
        const button = document.createElement("button"), name = document.createElement("span");
        button.type = "button";
        button.place = place;
        button.setAttribute("aria-pressed", "false");
        name.textContent = place.name;
        button.append(name);
        const detail = [place.address, Number.isFinite(place.distanceMeters) ? "距起点 " + distance(place.distanceMeters) : ""].filter(Boolean);
        if (detail.length) {
          const subtitle = document.createElement("small");
          subtitle.textContent = detail.join(" · ");
          button.append(subtitle);
        }
        button.onclick = () => this.select(type, place);
        list.append(button);
      }
      list.hidden = !places.length;
      status.textContent = places.length ? `请选择${type === "origin" ? "起点" : "终点"}（${places.length} 个结果）。`
        : nearby ? "起点附近 5 公里内没有匹配地点。可更换关键词，或点击“搜索终点”扩大范围。"
          : "没有找到匹配地点。请补充城市、街道或地标名称再试。";
      if (nearby) this.camera.setPlaces(this.origin.location, places);
    });
  }

  select(type, place) {
    this[type] = place;
    if (type === "origin") this.originChanged();
    get(type).value = place.name;
    get(type + "-status").textContent = "已选择" + (type === "origin" ? "起点" : "终点") + "「" + place.name + "」。";
    for (const button of get(type + "-results").children) {
      button.setAttribute("aria-pressed", String(button.place === place));
    }
    if (type === "destination") this.camera.setSelection(place);
    displayNotice(get("error"));
    this.clearRoute();
  }

  plan() {
    if (!this.origin || !this.destination) return;
    displayNotice(get("error"));
    this.clearRoute();
    const data = { origin: this.origin.location, destination: this.destination.location };
    get("plan").disabled = true;
    get("route-status").textContent = "正在获取步行指引…";
    this.run("route", async signal => {
      try {
        const route = await api("/api/navigation/walking", { method: "POST", signal, data });
        if (signal.aborted) return;
        const summary = [];
        if (Number.isFinite(route.durationSeconds)) summary.push("约 " + Math.ceil(route.durationSeconds / 60) + " 分钟");
        if (Number.isFinite(route.distanceMeters)) summary.push("步行 " + distance(route.distanceMeters));
        get("route-status").textContent = summary.join(" · ") || "已取得步行路线";
        get("map-link").href = mapLink(this.origin, this.destination);
        get("map-link").hidden = false;
        const steps = get("steps");
        for (const step of route.steps) {
          const li = document.createElement("li");
          li.textContent = step.instruction;
          if (Number.isFinite(step.distanceMeters)) {
            const segment = document.createElement("small");
            segment.textContent = distance(step.distanceMeters);
            li.append(segment);
          }
          steps.append(li);
        }
        steps.hidden = !steps.childElementCount;
        if (steps.hidden) get("route-status").textContent += "。高德未返回分段指引。";
      } finally { if (!signal.aborted) get("plan").disabled = false; }
    });
  }
}
