/* 火影日常小助手 · FNOS 版 —— 面板前端主逻辑
 *
 * 原则：
 * 1. 纯静态 ES module，无构建步骤、无第三方库（FNOS 上不装构建工具链）。
 * 2. 只做展示与交互；所有游戏判定在后端状态机里，前端不推断"界面是什么"。
 * 3. 未知状态一律按"需要用户处理"显示，不给"一键继续"之类的操作。
 */

import { api, ApiError } from "./api.js";
import { validatePort } from "./ports.js";

/* ---------------- 基础工具 ---------------- */

const $ = (id) => document.getElementById(id);

function toast(message, tone = "") {
  const el = $("toast");
  el.textContent = message;
  el.className = "show " + (tone ? "tone-" + tone : "");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => (el.className = tone ? "tone-" + tone : ""), 4200);
}

function fmtClock(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "—";
  return d.toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
}

function fmtRemain(seconds) {
  if (seconds === null || seconds === undefined || Number.isNaN(seconds)) return "—";
  if (seconds <= 0) return "已失效";
  const m = Math.floor(seconds / 60);
  const s = Math.floor(seconds % 60);
  return m > 0 ? `${m}:${String(s).padStart(2, "0")}` : `${s} 秒`;
}

function secondsLeft(iso) {
  if (!iso) return null;
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return null;
  return Math.round((t - Date.now()) / 1000);
}

function setBadge(el, text, tone) {
  el.textContent = text;
  el.className = "badge " + (tone || "idle");
}

/* ---------------- 状态文案表 ---------------- */

const START_STATES = {
  logged_in: { text: "已登录", tone: "ok", hint: "START 登录态有效" },
  need_login: { text: "需要扫码登录", tone: "warn", hint: "请到「画面 / 扫码」获取登录二维码" },
  qr_ready: { text: "等待扫码", tone: "run", hint: "二维码已就绪" },
  waiting_scan: { text: "已扫描待确认", tone: "run", hint: "请在手机上确认登录" },
  expired: { text: "登录已过期", tone: "bad", hint: "需要重新扫码" },
  error: { text: "登录异常", tone: "bad", hint: "查看日志后重试" },
  unknown: { text: "未知", tone: "idle", hint: "状态未知，不要盲目操作" },
};

const GAME_STATES = {
  not_entered: { text: "未进入游戏", tone: "idle", hint: "进入云游戏后才有画面" },
  loading: { text: "加载中", tone: "run", hint: "云游戏画面加载中" },
  announcement: { text: "公告 / 提示页", tone: "warn", hint: "按规则停止：不点击、不重试，等人工处理" },
  security_check: { text: "安全验证", tone: "bad", hint: "出现安全验证，已停止，不绕过" },
  main: { text: "主界面", tone: "ok", hint: "可以执行任务" },
  error: { text: "异常", tone: "bad", hint: "查看日志" },
  unknown: { text: "未知界面", tone: "bad", hint: "未知界面一律停机，不操作" },
};

const TASK_LABELS = {
  mail: "邮箱",
  chest: "活跃宝箱",
  sign_ramen: "月签到 / 一乐拉面",
  sign: "月签到",
  ramen: "一乐拉面",
};

const TASK_STATES = {
  pending: { text: "未开始", tone: "idle" },
  running: { text: "进行中", tone: "run" },
  done: { text: "已完成", tone: "ok" },
  already_done: { text: "已领取过", tone: "ok" },
  failed: { text: "失败", tone: "bad" },
  blocked: { text: "已阻塞", tone: "warn" },
  skipped: { text: "已跳过", tone: "warn" },
};

const QR_STATES = {
  none: { text: "未获取", tone: "idle" },
  qr_ready: { text: "可扫码", tone: "run" },
  waiting_scan: { text: "已扫描待确认", tone: "run" },
  refreshing: { text: "正在换码", tone: "run" },
  expired: { text: "已失效", tone: "warn" },
  error: { text: "获取失败", tone: "bad" },
};

/* ---------------- 全局状态 ---------------- */

const state = {
  view: "overview",
  config: null,
  session: null,
  tasks: null,
  selfcheck: null,
  qr: null,
  timers: { overview: 0, live: 0, qr: 0 },
  liveObjectUrl: null,
  qrInFlight: false,
  qrRequested: false,
};

/* ---------------- 路由 ---------------- */

const VIEWS = ["overview", "tasks", "live", "logs", "settings", "selfcheck"];

function showView(name) {
  if (!VIEWS.includes(name)) name = "overview";
  // 离开"画面/扫码"页必须释放二维码：短时内存图不应在后台继续有效
  if (state.view === "live" && name !== "live") releaseQr({ silent: true });
  state.view = name;

  for (const v of VIEWS) {
    const section = $("view-" + v);
    if (section) section.hidden = v !== name;
  }
  for (const btn of document.querySelectorAll(".nav button[data-view]")) {
    if (btn.dataset.view === name) btn.setAttribute("aria-current", "page");
    else btn.removeAttribute("aria-current");
  }

  if (name === "overview") {
    loadSession();
    loadTasks(); // 概览里的「最近一次结果」直接复用任务数据
  }
  if (name === "tasks") loadTasks();
  if (name === "live") {
    loadSession();
    if (state.qrRequested) startQrPolling();
  }
  if (name === "logs") loadLogs();
  if (name === "settings") loadConfig();
  if (name === "selfcheck") loadSelfcheck();
}

/* ---------------- 概览：两层会话 ---------------- */

async function loadSession() {
  try {
    const data = await api.session();
    state.session = data;
    renderSession(data);
  } catch (err) {
    if (!(err instanceof ApiError && err.code === "unauthorized")) {
      toast(err.message || "会话状态读取失败", "bad");
      $("start-badge").textContent = "读取失败";
      setBadge($("start-badge"), "读取失败", "bad");
      setBadge($("game-badge"), "读取失败", "bad");
    }
  }
}

function renderSession(s) {
  const start = s.start_layer || {};
  const game = s.game_layer || {};
  const run = s.run || {};

  const sm = START_STATES[start.state] || START_STATES.unknown;
  setBadge($("start-badge"), sm.text, sm.tone);
  $("start-state").textContent = sm.hint;
  const startLeft = secondsLeft(start.expires_at);
  $("start-expire").textContent = start.expires_at
    ? `${fmtClock(start.expires_at)}（${startLeft !== null && startLeft > 0 ? "剩余约 " + fmtRemain(startLeft) : "已过期"}）`
    : start.state === "logged_in"
      ? "会话型 cookie（浏览器关闭需重扫）"
      : "—";

  const gm = GAME_STATES[game.state] || GAME_STATES.unknown;
  setBadge($("game-badge"), gm.text, gm.tone);
  $("game-state").textContent = gm.hint;
  $("game-expire").textContent = game.since ? fmtClock(game.since) : "—";

  const runStateText = {
    idle: "空闲",
    running: "执行中",
    done: "已完成",
    failed: "失败",
    blocked: "已阻塞",
  }[run.state] || "—";
  $("run-state").textContent = runStateText;
  $("run-started").textContent = run.started_at ? fmtClock(run.started_at) : "—";
  $("run-next").textContent = s.next_run_at ? fmtClock(s.next_run_at) : "未配置计划";

  // 导航上的小红点：只有"需要用户扫码"时才出现
  $("nav-dot-qr").hidden = !(start.state === "need_login" || start.state === "expired");
}

/* ---------------- 任务 ---------------- */

async function loadTasks() {
  try {
    const data = await api.tasks();
    state.tasks = data;
    renderTasks(data);
  } catch (err) {
    if (!(err instanceof ApiError && err.code === "unauthorized")) toast(err.message || "任务读取失败", "bad");
  }
}

function taskRow(task, index) {
  const meta = TASK_STATES[task.state] || TASK_STATES.pending;
  const li = document.createElement("li");
  const idx = document.createElement("span");
  idx.className = "idx";
  idx.textContent = String(index + 1);
  const box = document.createElement("div");
  const name = document.createElement("div");
  name.className = "name";
  name.textContent = TASK_LABELS[task.key] || task.name || task.key;
  const metaEl = document.createElement("div");
  metaEl.className = "meta";
  metaEl.textContent = task.done_at
    ? "完成于 " + fmtClock(task.done_at)
    : task.note || "—";
  box.append(name, metaEl);
  const badge = document.createElement("span");
  badge.className = "badge " + meta.tone;
  badge.textContent = meta.text;
  li.append(idx, box, badge);
  return li;
}

function renderTasks(data) {
  const list = $("task-list");
  list.replaceChildren();
  const order = data.order && data.order.length ? data.order : (data.tasks || []).map((t) => t.key);
  const byKey = new Map((data.tasks || []).map((t) => [t.key, t]));
  order.forEach((key, i) => list.append(taskRow(byKey.get(key) || { key, state: "pending" }, i)));

  const overview = $("overview-tasks");
  overview.replaceChildren();
  order.slice(0, 3).forEach((key, i) => {
    overview.append(taskRow(byKey.get(key) || { key, state: "pending" }, i));
  });

  const running = (data.tasks || []).some((t) => t.state === "running");
  $("run-hint").textContent = running ? "正在执行，完成后自动刷新" : "";
}

/* ---------------- 立即执行 ---------------- */

async function runNow() {
  const buttons = [$("btn-run-now"), $("btn-run-now-2")].filter(Boolean);
  buttons.forEach((b) => (b.disabled = true));
  try {
    await api.startRun();
    toast("已开始执行一轮（整轮上限 30 分钟）");
    setTimeout(() => {
      loadTasks();
      loadSession();
    }, 800);
  } catch (err) {
    if (err instanceof ApiError && err.code === "busy") toast("已有一轮在执行中。", "bad");
    else if (err instanceof ApiError && err.code === "session_required") {
      toast("需要先扫码登录并进入游戏。", "bad");
      showView("live");
    } else toast(err.message || "启动失败", "bad");
  } finally {
    buttons.forEach((b) => (b.disabled = false));
  }
}

/* ---------------- 实时画面 ---------------- */

function stopLiveTimer() {
  if (state.timers.live) {
    clearInterval(state.timers.live);
    state.timers.live = 0;
  }
}

async function pullLiveFrame() {
  if (state.view !== "live" || document.hidden) return;
  try {
    const res = await api.live();
    const viewport = res.headers.get("X-Viewport") || "";
    const rect = res.headers.get("X-Frame-Rect") || "";
    const blob = await res.blob();
    const img = $("live-img");
    if (state.liveObjectUrl) URL.revokeObjectURL(state.liveObjectUrl);
    state.liveObjectUrl = URL.createObjectURL(blob);
    img.src = state.liveObjectUrl;
    img.hidden = false;
    $("live-placeholder").hidden = true;
    $("live-meta").textContent = viewport ? `viewport ${viewport}` : "";
    const corner = $("live-corner");
    if (rect) {
      corner.textContent = `内容区 ${rect}`;
      corner.hidden = false;
    } else {
      corner.hidden = true;
    }
  } catch (err) {
    // 409/未进入游戏属于正常等待，不弹错误
    if (err instanceof ApiError && (err.status === 409 || err.code === "not_ready")) {
      $("live-img").hidden = true;
      $("live-placeholder").hidden = false;
      $("live-placeholder").textContent = "尚未进入游戏，暂无画面。";
      $("live-meta").textContent = "";
      $("live-corner").hidden = true;
    } else if (!(err instanceof ApiError && err.code === "unauthorized")) {
      $("live-placeholder").textContent = err.message || "画面读取失败";
      $("live-placeholder").hidden = false;
      $("live-img").hidden = true;
    }
  }
}

function startLiveTimer() {
  stopLiveTimer();
  pullLiveFrame();
  // 1 秒一帧：与后端 capture P50 约 185ms 相符，足够"看状态"而不是做游戏操作
  state.timers.live = setInterval(pullLiveFrame, 1000);
}

/* ---------------- 二维码 ---------------- */

function renderQr(q) {
  state.qr = q;
  const meta = QR_STATES[q.state] || QR_STATES.none;
  setBadge($("qr-badge"), meta.text, meta.tone);

  const img = $("qr-img");
  const veil = $("qr-veil");

  if (q.state === "qr_ready" || q.state === "waiting_scan") {
    img.src = "/api/qr/image?ts=" + Date.now();
    img.hidden = false;
    veil.hidden = true;
    veil.textContent = "";
  } else if (q.state === "refreshing") {
    img.hidden = true;
    veil.hidden = false;
    veil.textContent = "正在换码…";
  } else if (q.state === "expired") {
    img.hidden = true;
    veil.hidden = false;
    veil.textContent = "二维码已失效，等待新码";
  } else if (q.state === "error") {
    img.hidden = true;
    veil.hidden = false;
    veil.textContent = "二维码获取失败，请重试";
  } else {
    img.hidden = true;
    veil.hidden = false;
    veil.textContent = "点「获取二维码」开始";
  }

  $("qr-note").textContent =
    q.state === "waiting_scan"
      ? "已扫描，请在手机上确认登录；确认期间不会自动换码。"
      : q.state === "qr_ready"
        ? "未扫码前到期会自动换码；扫码后在手机上确认即可。"
        : "点「获取二维码」开始；码约 2 分钟失效，过期自动换码。";

  // 换码后立刻重算倒计时：否则会出现"徽标已是新码、倒计时还写着已失效"的一秒错位，
  // 这正是用户之前误判"二维码过期了"的那种观感。
  updateCountdown();
}

function updateCountdown() {
  const q = state.qr;
  if (!q) return;
  const left = secondsLeft(q.expires_at);
  const el = $("qr-countdown");

  // 倒计时只表达"这枚码还剩多久"；码之外的状态用文字说清楚，避免出现
  // 徽标是"可扫码"、倒计时却写"已失效"这种自相矛盾的观感。
  if (q.state === "waiting_scan") {
    el.textContent = left !== null && left > 0 ? `等待确认 · 码剩 ${fmtRemain(left)}` : "等待手机确认";
    el.classList.remove("expiring");
  } else if (q.state === "refreshing") {
    el.textContent = "换码中…";
    el.classList.remove("expiring");
  } else if (q.state === "expired") {
    el.textContent = "已失效";
    el.classList.add("expiring");
  } else if (q.state === "qr_ready" || q.state === "none") {
    el.textContent = left === null ? "—" : left > 0 ? fmtRemain(left) : "换码中…";
    el.classList.toggle("expiring", left !== null && left <= 20);
  } else {
    el.textContent = "—";
    el.classList.remove("expiring");
  }

  // 只在"未扫码且已过期"时换码；已扫描待确认时必须等用户手机操作，
  // 否则会把用户正在确认的这次登录作废
  if (left !== null && left <= 0 && q.state === "qr_ready") {
    requestRefresh();
  }
}

async function pollQr() {
  if (state.view !== "live") return;
  try {
    const data = await api.qr();
    renderQr(data);
  } catch (err) {
    if (err instanceof ApiError && err.code === "unauthorized") return;
    if (err instanceof ApiError && err.status === 409) {
      renderQr({ state: "none" });
      return;
    }
    renderQr({ state: "error" });
  }
}

function startQrPolling() {
  stopQrPolling();
  pollQr();
  state.timers.qr = setInterval(pollQr, 2000);
}

function stopQrPolling() {
  if (state.timers.qr) {
    clearInterval(state.timers.qr);
    state.timers.qr = 0;
  }
}

async function requestQr() {
  state.qrRequested = true;
  try {
    renderQr({ state: "refreshing" });
    const data = await api.refreshQr();
    renderQr(data);
    startQrPolling();
  } catch (err) {
    if (err instanceof ApiError && err.code === "scan_pending") {
      await pollQr(); // 已经在手机上确认中，保持当前码，不当作失败
      return;
    }
    if (!(err instanceof ApiError && err.code === "unauthorized")) {
      renderQr({ state: "error" });
      toast(err.message || "二维码获取失败", "bad");
    }
  }
}

async function requestRefresh() {
  if (state.qrInFlight) return;
  state.qrInFlight = true;
  try {
    const data = await api.refreshQr();
    renderQr(data);
  } catch (err) {
    // 已扫描待确认时服务端会拒绝换码（409 scan_pending）：
    // 这不是错误，而是保护用户正在手机确认的这次登录，保持当前码并回到轮询即可。
    if (err instanceof ApiError && err.code === "scan_pending") {
      await pollQr();
    } else if (!(err instanceof ApiError && err.code === "unauthorized")) {
      renderQr({ state: "error" });
    }
  } finally {
    state.qrInFlight = false;
  }
}

function releaseQr({ silent = false } = {}) {
  stopQrPolling();
  state.qrRequested = false;
  state.qr = null;
  try {
    api.releaseQr();
  } catch {
    /* 尽力而为 */
  }
  const img = $("qr-img");
  if (img) {
    img.removeAttribute("src");
    img.hidden = true;
  }
  const veil = $("qr-veil");
  if (veil) {
    veil.hidden = false;
    veil.textContent = "点「获取二维码」开始";
  }
  const cd = $("qr-countdown");
  if (cd) cd.textContent = "—";
  if (!silent) toast("二维码已失效");
}

/* ---------------- 设置：端口 ---------------- */

function setPortStatus(text, tone) {
  const el = $("port-status");
  if (!text) {
    el.hidden = true;
    return;
  }
  el.hidden = false;
  el.className = "note tone-" + tone;
  el.textContent = text;
}

async function loadConfig() {
  try {
    const cfg = await api.config();
    state.config = cfg;
    const panel = cfg.panel || {};
    const input = $("port-input");
    input.value = panel.port ?? "";
    input.placeholder = String(panel.recommended_port ?? "");
    $("port-recommended").textContent = String(panel.recommended_port ?? "—");
    $("port-current").textContent =
      `当前生效端口 ${panel.port ?? "—"}` + (panel.needs_restart ? " · 有改动待重启生效" : "");
    $("top-version").textContent = cfg.version ? "v" + cfg.version : "";
    $("bind-addr").textContent = panel.bind_host
      ? `${panel.bind_host}:${panel.port}`
      : `127.0.0.1:${panel.port ?? "—"}`;
    $("fnos-entry").textContent = panel.fnos_entry_note || "经 FNOS 应用中心入口访问";
    const lan = (cfg.lan || {}).enabled;
    $("lan-toggle").checked = Boolean(lan);
    if (panel.needs_restart) {
      setPortStatus("端口已改，需要重启服务才生效：FNOS 应用中心 → 停止 → 启动。", "warn");
    } else {
      setPortStatus("");
    }
  } catch (err) {
    if (!(err instanceof ApiError && err.code === "unauthorized")) toast(err.message || "设置读取失败", "bad");
  }
}

async function savePort() {
  const cfg = state.config;
  const check = validatePort($("port-input").value, cfg);
  const input = $("port-input");
  input.setAttribute("aria-invalid", check.ok ? "false" : "true");
  if (!check.ok) {
    setPortStatus(check.message, "bad");
    input.focus();
    return;
  }

  const current = cfg && cfg.panel ? cfg.panel.port : null;
  if (check.port === current) {
    setPortStatus("和当前端口相同，不需要保存。", "warn");
    return;
  }

  $("btn-port-save").disabled = true;
  try {
    await api.setPort(check.port);
    setPortStatus(
      `端口已保存为 ${check.port}。需要重启服务生效：FNOS 应用中心 → 停止 → 启动；` +
        `重启后请用新端口或 FNOS 应用入口打开面板。`,
      "ok",
    );
    await loadConfig();
  } catch (err) {
    input.setAttribute("aria-invalid", "true");
    if (err instanceof ApiError && err.code === "port_in_use") {
      const p = err.port ?? check.port;
      setPortStatus(`端口 ${p} 被占用，请换一个。不会自动改端口。`, "bad");
    } else if (err instanceof ApiError && err.code === "port_reserved") {
      setPortStatus(err.message, "bad");
    } else if (err instanceof ApiError && err.code === "port_out_of_range") {
      setPortStatus(err.message, "bad");
    } else if (err instanceof ApiError && err.code === "unauthorized") {
      return;
    } else {
      setPortStatus(err.message || "保存失败", "bad");
    }
  } finally {
    $("btn-port-save").disabled = false;
  }
}

/* ---------------- 设置：密码 ---------------- */

async function savePassword() {
  const oldPw = $("pw-old").value;
  const a = $("pw-new").value;
  const b = $("pw-new2").value;
  const status = $("pw-status");
  const show = (text, tone) => {
    status.hidden = false;
    status.className = "note tone-" + tone;
    status.textContent = text;
  };

  if (!oldPw) return show("请输入当前密码。", "bad");
  if (a.length < 12) return show("新密码至少 12 位。", "bad");
  if (a !== b) return show("两次输入的新密码不一致。", "bad");
  if (a === oldPw) return show("新密码不能和当前密码相同。", "bad");

  $("btn-pw-save").disabled = true;
  try {
    await api.changePassword(oldPw, a);
    show("密码已修改，所有会话已失效，即将回到登录页。", "ok");
    setTimeout(() => location.replace("login.html"), 1200);
  } catch (err) {
    show(err.message || "修改失败", "bad");
  } finally {
    $("btn-pw-save").disabled = false;
  }
}

/* ---------------- 自检 ---------------- */

async function loadSelfcheck() {
  const tbody = $("selfcheck-rows");
  try {
    const data = await api.selfcheck();
    state.selfcheck = data;
    const rows = [];

    for (const f of data.secret_files || []) {
      rows.push({
        name: `${f.name} 权限`,
        ok: Boolean(f.ok),
        value: f.mode || "—",
        note: f.ok ? "符合 0600 要求" : "应为 0600（仅属主可读写）",
      });
    }
    rows.push({
      name: "初始密码是否已改",
      ok: Boolean(data.password_changed),
      value: data.password_changed ? "已改" : "仍在使用初始密码",
      note: data.password_changed ? "" : "请到「设置」修改密码",
    });
    const bind = data.bind || {};
    rows.push({
      name: "监听地址",
      ok: true,
      value: `${bind.host || "—"}:${bind.port ?? "—"}`,
      note: bind.host === "127.0.0.1" || bind.host === "localhost" ? "仅本机，经 FNOS 入口访问" : "已开放到非本机地址",
    });
    const entry = data.fnos_entry || {};
    rows.push({
      name: "FNOS 入口可达",
      ok: entry.reachable === true ? true : entry.reachable === false ? false : null,
      value: entry.reachable === true ? "可达" : entry.reachable === false ? "不可达" : "未检测",
      note: entry.note || "远程请从 FNOS 应用中心（含 FN Connect）打开",
    });
    rows.push({ name: "版本", ok: true, value: data.version || "—", note: "" });

    tbody.replaceChildren();
    for (const r of rows) {
      const tr = document.createElement("tr");
      const td1 = document.createElement("td");
      td1.textContent = r.name;
      const td2 = document.createElement("td");
      td2.className = "v";
      const badge = document.createElement("span");
      const tone = r.ok === true ? "ok" : r.ok === false ? "bad" : "warn";
      badge.className = "badge " + tone;
      badge.textContent = r.ok === true ? "通过" : r.ok === false ? "异常" : "待确认";
      td2.append(badge);
      const td3 = document.createElement("td");
      if (r.value) {
        const code = document.createElement("code");
        code.textContent = r.value;
        td3.append(code);
        if (r.note) td3.append(document.createTextNode(" · " + r.note));
      } else {
        td3.textContent = r.note;
      }
      tr.append(td1, td2, td3);
      tbody.append(tr);
    }

    $("selfcheck-meta").textContent = "检查时间 " + fmtClock(new Date().toISOString());
    renderBanner(data);
  } catch (err) {
    if (err instanceof ApiError && err.code === "unauthorized") return;
    tbody.replaceChildren();
    const tr = document.createElement("tr");
    const td = document.createElement("td");
    td.colSpan = 3;
    td.textContent = err.message || "自检失败";
    tr.append(td);
    tbody.append(tr);
  }
}

function renderBanner(data) {
  const banner = $("banner");
  if (!data.password_changed) {
    banner.hidden = false;
    banner.className = "note tone-warn";
    banner.replaceChildren();
    const text = document.createElement("span");
    text.textContent = "还在使用初始密码，请先到「设置」修改密码。";
    const btn = document.createElement("button");
    btn.className = "btn";
    btn.type = "button";
    btn.textContent = "去设置";
    btn.style.marginLeft = "10px";
    btn.onclick = () => showView("settings");
    banner.append(text, btn);
  } else {
    banner.hidden = true;
  }
}

/* ---------------- 日志 ---------------- */

async function loadLogs() {
  try {
    const data = await api.logs(300);
    const body = $("log-body");
    body.replaceChildren();
    for (const item of data.items || []) {
      const span = document.createElement("span");
      const lv = String(item.level || "info").toLowerCase();
      if (lv === "warn" || lv === "warning") span.className = "lv-warn";
      if (lv === "error") span.className = "lv-error";
      span.textContent = `${fmtClock(item.ts)}  ${lv.toUpperCase().padEnd(5)}  ${item.msg}\n`;
      body.append(span);
    }
    if (!body.childElementCount) body.textContent = "暂无日志。";
    $("log-meta").textContent = `保留 30 天 · 显示最近 ${(data.items || []).length} 条`;
  } catch (err) {
    if (!(err instanceof ApiError && err.code === "unauthorized")) toast(err.message || "日志读取失败", "bad");
  }
}

/* ---------------- 启动 ---------------- */

function bindEvents() {
  for (const btn of document.querySelectorAll(".nav button[data-view]")) {
    btn.addEventListener("click", () => {
      location.hash = "#" + btn.dataset.view;
    });
  }
  window.addEventListener("hashchange", () => showView(location.hash.replace(/^#/, "")));

  $("btn-run-now").addEventListener("click", runNow);
  $("btn-run-now-2").addEventListener("click", runNow);
  $("btn-start-login").addEventListener("click", () => {
    showView("live");
  });
  $("btn-game-live").addEventListener("click", () => showView("live"));

  $("btn-qr-get").addEventListener("click", requestQr);
  $("btn-qr-refresh").addEventListener("click", requestRefresh);
  $("btn-qr-release").addEventListener("click", () => releaseQr());

  $("btn-log-reload").addEventListener("click", loadLogs);

  $("btn-port-save").addEventListener("click", savePort);
  $("btn-port-reset").addEventListener("click", () => {
    const rec = state.config && state.config.panel && state.config.panel.recommended_port;
    if (rec) $("port-input").value = String(rec);
    setPortStatus("");
  });
  $("port-input").addEventListener("input", () => {
    $("port-input").setAttribute("aria-invalid", "false");
    setPortStatus("");
  });

  $("lan-toggle").addEventListener("change", async (ev) => {
    const enabled = ev.target.checked;
    if (!enabled) {
      try {
        await api.setLan(false);
        toast("已关闭局域网直接访问。");
      } catch (err) {
        ev.target.checked = true;
        toast(err.message || "修改失败", "bad");
      }
      return;
    }
    // 开启局域网暴露是高影响操作：需求当前密码 + 明确风险确认，前端不代替用户决定
    const pw = window.prompt("开启后局域网内其他设备可直接访问面板。请输入当前面板密码确认：");
    if (!pw) {
      ev.target.checked = false;
      return;
    }
    try {
      const res = await fetch("/api/config/lan", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: true, password: pw }),
      });
      if (!res.ok) throw new Error("密码不正确或操作被拒绝");
      toast("已开启局域网访问，请确保密码足够强。", "bad");
    } catch (err) {
      ev.target.checked = false;
      toast(err.message || "开启失败", "bad");
    }
  });

  // 密码放在 <form> 里，浏览器密码管理器和可访问性才正常；
  // 提交动作仍由按钮显式触发，回车提交只做阻止，避免误提交。
  $("pw-form").addEventListener("submit", (ev) => ev.preventDefault());
  $("btn-pw-save").addEventListener("click", savePassword);
  $("btn-check-reload").addEventListener("click", loadSelfcheck);
  $("btn-account").addEventListener("click", () => showView("settings"));

  // 页面隐藏 / 关闭时释放二维码，避免短时码在后台继续有效
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      stopLiveTimer();
      if (state.view === "live") {
        stopQrPolling();
        api.releaseQr();
      }
    } else if (state.view === "live") {
      startLiveTimer();
      if (state.qrRequested) startQrPolling();
    }
  });
  window.addEventListener("pagehide", () => {
    stopLiveTimer();
    stopQrPolling();
    api.releaseQr();
  });
}

async function boot() {
  bindEvents();
  showView(location.hash.replace(/^#/, "") || "overview");

  // 概览每 3 秒刷新一次；执行中的一轮会自动反映到界面上
  setInterval(() => {
    if (state.view === "overview" && !document.hidden) loadSession();
  }, 3000);

  // 倒计时独立 1 秒一跳，和二维码轮询解耦
  setInterval(updateCountdown, 1000);

  // 首屏拿一次自检，用于"还在用初始密码"的横幅提醒
  try {
    const data = await api.selfcheck();
    state.selfcheck = data;
    renderBanner(data);
    if (data.version) $("top-version").textContent = "v" + data.version;
  } catch (err) {
    if (err instanceof ApiError && err.code === "network") {
      toast(err.message, "bad");
    }
  }
}

boot();
