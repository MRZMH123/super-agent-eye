import { displayNotice, duration } from "./common.mjs";

const get = id => document.getElementById(id);
const kinds = { app: "应用", file: "文件", website: "网站" };
const previewRows = 6;

function leader(rows, field, label, detail, format) {
  const best = rows[0][field];
  const ties = rows.filter(row => row[field] === best).length;
  get(label).textContent = rows[0].name;
  get(detail).textContent = format(best) + (ties > 1 ? ` · ${ties} 项并列` : "");
}

export class ActivitySummary {
  constructor() {
    this.view = "items";
    this.sort = "seconds";
    this.expanded = false;
    for (const button of document.querySelectorAll("[data-activity-view]")) {
      button.onclick = () => {
        this.view = button.dataset.activityView;
        this.expanded = false;
        this.render(this.status);
      };
    }
    for (const button of document.querySelectorAll("[data-activity-sort]")) {
      button.onclick = () => {
        this.sort = button.dataset.activitySort;
        this.render(this.status);
      };
    }
    get("activity-more").onclick = () => {
      this.expanded = !this.expanded;
      this.render(this.status);
    };
  }

  render(status) {
    this.status = status;
    const activity = status?.activity;
    const available = activity?.supported;
    const live = Boolean(activity?.enabled);
    const badge = get("activity-state");
    badge.hidden = !status;
    badge.textContent = !status ? "" : !available ? "当前服务不支持" : live ? "正在记录" : "未开启记录";
    badge.dataset.state = live ? "tracking" : "stopped";
    displayNotice(get("activity-error"), activity?.error);

    const current = activity?.current;
    const label = get("activity-current");
    label.hidden = !(live && current);
    label.textContent = live && current
      ? "当前前台 · " + (current.kind === "app" ? current.app : current.app + " / " + current.name)
      : "";

    for (const button of document.querySelectorAll("[data-activity-view]")) {
      button.setAttribute("aria-pressed", String(button.dataset.activityView === this.view));
    }
    for (const button of document.querySelectorAll("[data-activity-sort]")) {
      if (button.dataset.activitySort === this.sort) button.parentElement.setAttribute("aria-sort", "descending");
      else button.parentElement.removeAttribute("aria-sort");
    }
    get("activity-name-heading").textContent = this.view === "apps" ? "应用名称" : "文件或网站";
    const rows = activity?.[this.view] ?? [];
    const hasRows = rows.length > 0;
    for (const id of ["activity-leaders", "activity-table", "activity-rule"]) get(id).hidden = !hasRows;
    const empty = get("activity-empty");
    empty.hidden = hasRows || !status || !available;
    empty.textContent = "";
    const more = get("activity-more");
    more.hidden = rows.length <= previewRows;
    more.setAttribute("aria-expanded", String(this.expanded));
    more.textContent = this.expanded ? "收起列表" : `查看全部 ${rows.length} 项`;
    if (!hasRows) {
      if (available && live) empty.textContent = this.view === "apps" ? "切换到应用后，这里会显示使用记录。" : "切换到可识别的文件或网站后，这里会显示访问记录。";
      else if (available) empty.textContent = status.running ? "本次仅用摄像头计时。下次开始监测时可允许记录桌面活动。" : "今天还没有活动记录。开始监测并允许读取桌面活动后，这里会显示排行。";
      get("activity-rows").replaceChildren();
      return;
    }
    const byTime = [...rows].sort((a, b) => b.seconds - a.seconds || b.visits - a.visits || a.name.localeCompare(b.name, "zh-CN"));
    const byVisits = [...byTime].sort((a, b) => b.visits - a.visits);
    leader(byTime, "seconds", "activity-longest", "activity-longest-duration", duration);
    leader(byVisits, "visits", "activity-frequent", "activity-frequent-visits", n => n + " 次");
    const ranked = this.sort === "seconds" ? byTime : byVisits;
    const fragment = document.createDocumentFragment();
    for (const item of this.expanded ? ranked : ranked.slice(0, previewRows)) {
      const tr = document.createElement("tr");
      const target = tr.insertCell();
      const name = document.createElement("strong");
      name.textContent = item.name;
      target.append(name);
      if (item.important) {
        const marker = document.createElement("span");
        marker.className = "activity-important";
        marker.textContent = "重要" + kinds[item.kind];
        target.append(marker);
      }
      if (item.kind !== "app") {
        const context = document.createElement("small");
        context.textContent = kinds[item.kind] + " · " + item.app;
        target.append(context);
      }
      tr.insertCell().textContent = String(item.visits);
      tr.insertCell().textContent = duration(item.seconds);
      fragment.append(tr);
    }
    get("activity-rows").replaceChildren(fragment);
  }
}
