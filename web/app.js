/* Kaggle Radar 前端：无框架，纯 fetch + DOM。 */

const state = {
  competitions: [],
  alerts: [],
  unread_total: 0,
  settings: { scan_interval_minutes: 30, notify_desktop: true },
  kaggle_configured: false,
};

let selectedId = Number(localStorage.getItem("kaggle-radar:selected") || 0) || null;
let lastUnread = null;
let lastPayloadKey = "";

const $ = (sel) => document.querySelector(sel);
const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  let data = null;
  try { data = await res.json(); } catch (_) { /* 可能是空响应 */ }
  if (!res.ok) throw new Error((data && data.error) || `HTTP ${res.status}`);
  return data;
}

function fmtScore(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "—";
  return Number(v).toFixed(5).replace(/0+$/, "").replace(/\.$/, "");
}

function fmtTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const mins = Math.round((Date.now() - d.getTime()) / 60000);
  if (mins < 1) return "刚刚";
  if (mins < 60) return `${mins} 分钟前`;
  if (mins < 1440) return `${Math.round(mins / 60)} 小时前`;
  return d.toLocaleString("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

/* ---------------- 渲染 ---------------- */

function renderComps() {
  const box = $("#comp-list");
  box.innerHTML = "";
  if (!state.competitions.length) {
    box.innerHTML = `<div class="muted" style="padding:8px 2px">还没有比赛</div>`;
    return;
  }
  for (const c of state.competitions) {
    const el = document.createElement("div");
    el.className = "comp-item" + (c.id === selectedId ? " active" : "");
    el.innerHTML = `
      <div class="row1">
        <span class="name">${esc(c.title || c.slug)}</span>
        ${c.unread ? `<span class="badge">${c.unread}</span>` : ""}
      </div>
      <div class="sub">${esc(c.metric_name || "未知指标")} ·
        我的分数 ${esc(fmtScore(c.my_score))} ·
        ${c.rival_count || 0} 支对手</div>`;
    el.onclick = () => selectComp(c.id);
    box.appendChild(el);
  }
}

function currentComp() {
  return state.competitions.find((c) => c.id === selectedId) || null;
}

async function renderCompView() {
  const comp = currentComp();
  if (!comp) {
    $("#comp-view").hidden = true;
    $("#empty").hidden = false;
    return;
  }
  $("#empty").hidden = true;
  $("#comp-view").hidden = false;

  $("#comp-title").textContent = comp.title || comp.slug;
  $("#comp-slug").textContent = `kaggle.com/competitions/${comp.slug}`;
  $("#comp-metric").textContent =
    (comp.metric_name || "未知指标") +
    (comp.is_max ? " · 越高越好" : " · 越低越好") +
    (comp.metric_known ? "" : " ⚠ 方向靠指标名推断，点此切换");
  $("#comp-metric").classList.toggle("clickable", !comp.metric_known);
  $("#comp-metric").onclick = async () => {
    if (comp.metric_known) return;
    await api(`/api/competitions/${comp.id}`, {
      method: "PATCH",
      body: JSON.stringify({ is_max: !comp.is_max }),
    });
    await refresh();
  };

  const scoreEl = $("#my-score");
  scoreEl.textContent = comp.my_score === null || comp.my_score === undefined
    ? (state.kaggle_configured ? "未读取" : "未设置")
    : fmtScore(comp.my_score) + (comp.my_score_source === "auto" ? "（自动）" : "");

  const rankEl = $("#my-rank");
  if (comp.my_rank) {
    rankEl.textContent = "第 " + comp.my_rank + " 名" +
      (comp.total_teams ? " / " + comp.total_teams : "");
  } else {
    rankEl.textContent = "";
  }

  const status = $("#scan-status");
  if (comp.last_scan_error) {
    status.className = "scan-status error";
    const full = comp.last_scan_error.replace(/\s+/g, " ").trim();
    status.textContent = "上次扫描失败：" +
      (full.length > 150 ? full.slice(0, 150) + "…（完整原因见设置 → 运行自检）" : full);
    status.title = comp.last_scan_error;
  } else if (comp.last_scan_at) {
    status.className = "scan-status";
    status.textContent = `上次扫描 ${fmtTime(comp.last_scan_at)}` +
      (comp.baseline_done ? "" : " · 正在建立基线（首次扫描不提醒）");
  } else {
    status.className = "scan-status";
    status.textContent = "尚未扫描";
  }

  const data = await api(`/api/competitions/${comp.id}/alerts`);
  renderAlerts(comp, data.alerts);
  renderRivals(comp, data.rivals || []);
  $("#tab-alert-count").textContent = data.alerts.length ? `(${data.alerts.length})` : "";
}

function leaderboardUrl(slug) {
  return `https://www.kaggle.com/competitions/${slug}/leaderboard`;
}

function renderAlerts(comp, alerts) {
  const panel = $("#alerts-panel");
  panel.innerHTML = "";
  if (!alerts.length) {
    panel.innerHTML = `<div class="muted" style="padding:18px 2px">
      还没有提醒。${comp.my_score === null || comp.my_score === undefined
        ? "先设置你的分数（或配置 Kaggle token 自动读取），之后有人分数超过你就会提醒。"
        : "目前排行榜上没有分数比你更高的新队伍。"}</div>`;
    return;
  }
  for (const a of alerts) {
    const delta = a.score !== null && a.score !== undefined &&
                  a.my_score !== null && a.my_score !== undefined
      ? (comp.is_max ? a.score - a.my_score : a.my_score - a.score)
      : null;
    const card = document.createElement("div");
    card.className = "card" + (a.read ? "" : " unread");

    if (a.kind === "rank_drop") {
      card.innerHTML = `
        <div class="score">↓</div>
        <div class="body">
          <div class="title">排名下滑：第 ${esc(a.my_rank)} 名</div>
          <div class="meta">${esc(fmtTime(a.created_at))} ·
            <a href="${esc(leaderboardUrl(comp.slug))}" target="_blank" rel="noopener">打开排行榜</a></div>
        </div>`;
    } else {
      card.innerHTML = `
        <div class="score">${esc(fmtScore(a.score))}</div>
        <div class="body">
          <div class="title">「${esc(a.team || "未知队伍")}」分数超过你</div>
          <div class="meta">${esc(fmtTime(a.created_at))} · 我的 ${esc(fmtScore(a.my_score))}
            ${a.my_rank ? "（第 " + esc(a.my_rank) + " 名）" : ""} ·
            <a href="${esc(leaderboardUrl(comp.slug))}" target="_blank" rel="noopener">打开排行榜</a></div>
        </div>
        ${delta === null ? "" : `<div class="delta">高出你 ${esc(fmtScore(Math.abs(delta)))}</div>`}`;
    }

    card.onclick = async () => {
      if (!a.read) {
        await api(`/api/alerts/${a.id}/read`, { method: "POST", body: JSON.stringify({ read: true }) });
        card.classList.remove("unread");
        refresh();
      }
    };
    panel.appendChild(card);
  }
}

function renderRivals(comp, rivals) {
  const panel = $("#rivals-panel");
  panel.innerHTML = "";
  if (!rivals.length) {
    panel.innerHTML = `<div class="muted" style="padding:18px 2px">
      还没有记录到分数比你高的队伍。</div>`;
    return;
  }
  for (const r of rivals) {
    const card = document.createElement("div");
    card.className = "card";
    card.innerHTML = `
      <div class="score">${esc(fmtScore(r.score))}</div>
      <div class="body">
        <div class="title">${esc(r.team)}</div>
        <div class="meta">${r.rank ? "第 " + esc(r.rank) + " 名 · " : ""}
          首次发现 ${esc(fmtTime(r.first_seen_at))}</div>
      </div>`;
    panel.appendChild(card);
  }
}

function renderTopbar() {
  const pill = $("#unread-pill");
  pill.textContent = `${state.unread_total} 条新提醒`;
  pill.classList.toggle("hidden", !state.unread_total);
  $("#paused-pill").classList.toggle("hidden", state.settings.scan_enabled !== false);
  document.title = state.unread_total
    ? `(${state.unread_total}) Kaggle Radar`
    : "Kaggle Radar";
}

/* ---------------- 通知 ---------------- */

function notifyNewAlerts(alerts) {
  if (!state.settings.notify_desktop) return;
  if (!("Notification" in window) || Notification.permission !== "granted") return;
  for (const a of alerts.slice(0, 3)) {
    const n = new Notification("有人分数超过你了", {
      body: `${a.competition_title || a.competition_slug}\n${a.title}\n分数 ${fmtScore(a.score)}`,
      tag: `kaggle-radar-${a.id}`,
    });
    n.onclick = () => { window.open(a.url, "_blank"); n.close(); };
  }
}

/* ---------------- 数据刷新 ---------------- */

async function refresh() {
  try {
    const data = await api("/api/state");
    state.competitions = data.competitions;
    state.alerts = data.alerts;
    state.unread_total = data.unread_total;
    state.settings = data.settings;
    state.push_channels = data.push_channels || [];
    state.kaggle_configured = data.kaggle_configured;

    if (selectedId && !state.competitions.some((c) => c.id === selectedId)) {
      selectedId = null;
    }
    if (!selectedId && state.competitions.length) {
      selectedId = state.competitions[0].id;
    }

    renderTopbar();
    renderComps();
    const configured = !!state.kaggle_configured;
    $("#kaggle-hint").classList.toggle("hidden", configured);
    $("#kaggle-invalid-hint").classList.toggle(
      "hidden", !(configured && state.settings.kaggle_valid === "0")
    );
    await renderCompView();

    if (lastUnread !== null) {
      const diff = state.unread_total - lastUnread;
      if (diff > 0) notifyNewAlerts(state.alerts);
    }
    lastUnread = state.unread_total;
  } catch (err) {
    console.error("刷新失败", err);
  }
}

/* ---------------- 交互 ---------------- */

function selectComp(id) {
  selectedId = id;
  localStorage.setItem("kaggle-radar:selected", String(id));
  // 换比赛时回到"提醒"页
  document.querySelectorAll(".tab").forEach((t) =>
    t.classList.toggle("active", t.dataset.tab === "alerts"));
  $("#alerts-panel").hidden = false;
  $("#rivals-panel").hidden = true;
  renderComps();
  renderCompView();
}

function showMsg(text, isError = false) {
  const el = $("#add-msg");
  el.textContent = text;
  el.className = "msg" + (isError ? " error" : "");
  el.classList.remove("hidden");
  if (!isError) setTimeout(() => el.classList.add("hidden"), 4000);
}

$("#add-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = $("#add-input").value.trim();
  if (!input) return;
  const btn = $("#add-btn");
  btn.disabled = true;
  btn.textContent = "添加中…";
  try {
    const res = await api("/api/competitions", {
      method: "POST",
      body: JSON.stringify({ input }),
    });
    $("#add-input").value = "";
    selectedId = res.competition.id;
    localStorage.setItem("kaggle-radar:selected", String(selectedId));
    const scan = res.scan;
    const comp = res.competition;
    if (scan && scan.ok === false) {
      showMsg(`已添加，但首次扫描失败：${scan.error}`, true);
    } else {
      const rankPart = scan && scan.my_rank ? `当前第 ${scan.my_rank} 名；` : "";
      const scorePart = comp.my_score !== null && comp.my_score !== undefined
        ? `我的分数 ${fmtScore(comp.my_score)}`
        : state.kaggle_configured
          ? "我的分数没读到，点「读取我的分数」看原因"
          : "需要配置 Kaggle token 才能读取分数";
      showMsg(`已添加${res.existed ? "（已存在，已刷新）" : ""}：${rankPart}${scorePart}`);
    }
    await refresh();
  } catch (err) {
    showMsg(err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "添加";
  }
});

$("#btn-scan").addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  btn.disabled = true;
  btn.textContent = "扫描中…";
  try {
    const res = await api("/api/scan", { method: "POST" });
    const failed = res.results.filter((r) => r.ok === false);
    showMsg(failed.length
      ? `${res.results.length - failed.length} 个成功，${failed.length} 个失败：${failed[0].error}`
      : `扫描完成，共 ${res.results.length} 个比赛`, failed.length > 0);
    await refresh();
  } catch (err) {
    showMsg(err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "立即扫描";
  }
});

$("#btn-scan-one").addEventListener("click", async (e) => {
  const comp = currentComp();
  if (!comp) return;
  const btn = e.currentTarget;
  btn.disabled = true;
  btn.textContent = "刷新中…";
  try {
    const res = await api(`/api/competitions/${comp.id}/scan`, { method: "POST" });
    const r = res.results[0] || {};
    showMsg(r.ok === false ? `刷新失败：${r.error}`
      : `新增对手 ${r.new} 条，告警 ${r.alerts} 条`, r.ok === false);
    await refresh();
  } catch (err) {
    showMsg(err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "刷新这个比赛";
  }
});

$("#btn-readall").addEventListener("click", async () => {
  await api("/api/alerts/read_all", { method: "POST", body: JSON.stringify({}) });
  await refresh();
});

$("#btn-refresh-score").addEventListener("click", async (e) => {
  const comp = currentComp();
  if (!comp) return;
  const btn = e.currentTarget;
  btn.disabled = true;
  btn.textContent = "读取中…";
  try {
    const data = await api(`/api/competitions/${comp.id}/refresh-score`, {
      method: "POST",
      body: JSON.stringify({}),
    });
    showMsg((data.ok ? "✅ " : "⚠️ ") + data.detail, !data.ok);
    await refresh();
  } catch (err) {
    showMsg(err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "读取我的分数";
  }
});

$("#btn-edit-score").addEventListener("click", async () => {
  const comp = currentComp();
  if (!comp) return;
  const raw = prompt(
    `填入你在「${comp.title || comp.slug}」上的最佳公开分数\n（${comp.is_max ? "越高越好" : "越低越好"}；留空表示清除）`,
    comp.my_score ?? ""
  );
  if (raw === null) return;
  try {
    await api(`/api/competitions/${comp.id}`, {
      method: "PATCH",
      body: JSON.stringify({ my_score: raw.trim() === "" ? null : raw.trim() }),
    });
    await refresh();
  } catch (err) {
    showMsg(err.message, true);
  }
});

$("#btn-delete").addEventListener("click", async () => {
  const comp = currentComp();
  if (!comp) return;
  if (!confirm(`确定移除「${comp.title || comp.slug}」？相关提醒也会一起删除。`)) return;
  try {
    await api(`/api/competitions/${comp.id}`, { method: "DELETE" });
    selectedId = null;
    await refresh();
  } catch (err) {
    showMsg(err.message, true);
  }
});

document.querySelectorAll(".tab").forEach((tab) => {
  tab.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
    tab.classList.add("active");
    const showAlerts = tab.dataset.tab === "alerts";
    $("#alerts-panel").hidden = !showAlerts;
    $("#rivals-panel").hidden = showAlerts;
  });
});

/* ---------------- 设置 ---------------- */

const dlg = $("#settings-dialog");

function pushLabel(value) {
  const found = (state.push_channels || []).find((c) => c.value === value);
  return found ? found.label : value;
}

function renderPushState() {
  const channel = state.settings.push_channel || "off";
  const el = $("#push-state");
  if (channel === "off") {
    el.textContent = "当前未开启微信推送";
  } else if (state.settings.push_configured) {
    el.textContent = `当前：${pushLabel(channel)}，已保存 ${state.settings.push_masked}`;
  } else {
    el.textContent = `已选 ${pushLabel(channel)}，但还没填密钥`;
  }
}

function renderPushChannels() {
  const sel = $("#set-push-channel");
  if (sel.options.length) return;
  for (const c of state.push_channels || []) {
    const opt = document.createElement("option");
    opt.value = c.value;
    opt.textContent = c.label;
    sel.appendChild(opt);
  }
}

$("#btn-settings").addEventListener("click", () => {
  $("#set-interval").value = state.settings.scan_interval_minutes;
  $("#set-scan-enabled").checked = state.settings.scan_enabled !== false;
  $("#set-notify").checked = !!state.settings.notify_desktop;
  refreshNotifyPerm();
  $("#diag-out").textContent = "";

  renderPushChannels();
  $("#set-push-channel").value = state.settings.push_channel || "off";
  $("#set-push-target").value = "";
  $("#set-push-target").placeholder = state.settings.push_configured
    ? `已保存 ${state.settings.push_masked}，留空表示不修改`
    : "Server酱 SendKey / PushPlus token / 企业微信 Webhook 地址";
  $("#push-out").textContent = "";
  renderPushState();

  $("#set-kaggle-token").value = "";
  $("#set-kaggle-token").placeholder = state.settings.kaggle_token_masked
    ? `已保存 ${state.settings.kaggle_token_masked}，留空表示不修改`
    : "粘贴 KGAT_ 开头的 token（旧版 key 也可以）";
  $("#set-kaggle-username").value = state.settings.kaggle_username || "";
  $("#kaggle-auth-out").textContent = "";
  $("#kaggle-auth-state").textContent = state.kaggle_configured
    ? "已配置，可以点下面验证"
    : "尚未配置";

  dlg.showModal();
});

function refreshNotifyPerm() {
  const el = $("#notify-perm");
  if (!("Notification" in window)) { el.textContent = "此浏览器不支持桌面通知"; return; }
  el.textContent = { default: "未授权", granted: "已授权", denied: "已被拒绝（需在浏览器站点设置里恢复）" }[Notification.permission];
}

$("#btn-grant").addEventListener("click", async () => {
  if (!("Notification" in window)) return;
  await Notification.requestPermission();
  refreshNotifyPerm();
});

$("#btn-save-settings").addEventListener("click", async () => {
  try {
    const payload = {
      scan_interval_minutes: Number($("#set-interval").value) || 30,
      scan_enabled: $("#set-scan-enabled").checked,
      notify_desktop: $("#set-notify").checked,
      push_channel: $("#set-push-channel").value,
    };
    const target = $("#set-push-target").value.trim();
    if (target) payload.push_target = target;
    const token = $("#set-kaggle-token").value.trim();
    if (token) payload.kaggle_token = token;
    const kgUser = $("#set-kaggle-username").value.trim();
    if (kgUser) payload.kaggle_username = kgUser;
    await api("/api/settings", { method: "PUT", body: JSON.stringify(payload) });
    await refresh();
    renderPushState();
    $("#set-push-target").value = "";
    $("#set-kaggle-token").value = "";
  } catch (err) {
    alert(err.message);
  }
});

$("#btn-kaggle-verify").addEventListener("click", async () => {
  const out = $("#kaggle-auth-out");
  const typed = $("#set-kaggle-token").value.trim();
  out.textContent = typed ? "先保存再验证…" : "验证中…";
  try {
    // 手上有新 token 就先存，避免"输完直接点验证"没生效
    if (typed) {
      const user = $("#set-kaggle-username").value.trim();
      const payload = { kaggle_token: typed };
      if (user) payload.kaggle_username = user;
      await api("/api/settings", { method: "PUT", body: JSON.stringify(payload) });
      $("#set-kaggle-token").value = "";
      await refresh();
    }
    const data = await api("/api/kaggle/verify", { method: "POST", body: JSON.stringify({}) });
    out.textContent = (data.ok ? "✅ " : "❌ ") + data.detail;
    $("#kaggle-auth-state").textContent = data.ok ? "已配置且验证通过" : "已保存，但验证未通过";
  } catch (err) {
    out.textContent = "❌ " + err.message;
  }
});

$("#btn-push-test").addEventListener("click", async () => {
  const out = $("#push-out");
  out.textContent = "发送中…";
  try {
    const data = await api("/api/push/test", { method: "POST", body: JSON.stringify({}) });
    out.textContent = (data.ok ? "✅ " : "❌ ") + data.detail;
  } catch (err) {
    out.textContent = "❌ " + err.message;
  }
});

$("#btn-diag").addEventListener("click", async () => {
  const out = $("#diag-out");
  out.textContent = "检查中…";
  try {
    const data = await api("/api/diagnostics");
    out.textContent = JSON.stringify(data, null, 2);
  } catch (err) {
    out.textContent = "自检失败: " + err.message;
  }
});

/* ---------------- 启动 ---------------- */

refresh();
setInterval(refresh, 20000);
