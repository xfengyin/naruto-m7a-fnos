/* 火影日常小助手 · FNOS 版 —— 面板前端主逻辑
 *
 * 原则：
 * 1. 纯静态 ES module，无构建步骤、无第三方库（FNOS 上不装构建工具链）。
 * 2. 只做展示与交互；所有游戏判定在后端状态机里，前端不推断"界面是什么"。
 * 3. 未知/阻塞状态一律显示为"需要用户处理"，不提供"继续/跳过"（不绕过验证）。
 * 4. 出厂免密（auth.mode=off）：必须常驻风险提示，且不可关闭。
 */

import { api, ApiError, setApiBase, setUnauthorizedHandler } from "./api.js";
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
  if (Number.isNaN(d.getTime())) return String(iso);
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
  if (!el) return;
  el.textContent = text;
  el.className = "badge " + (tone || "idle");
}

/* ---------------- 文案表（枚举→中文，契约见 docs/api-contract.md） ---------------- */

const LAYER_STATES = {
  ready: { text: "可用", tone: "ok", hint: "会话有效" },
  expired: { text: "已过期", tone: "bad", hint: "会话已过期，需要重新扫码（只影响这一层）" },
  signed_out: { text: "已退出", tone: "bad", hint: "登录态已失效，需要重新扫码（只影响这一层）" },
  blocked: { text: "需人工处理", tone: "warn", hint: "出现了需要人工确认的界面，已停机" },
  unknown: { text: "未检测", tone: "idle", hint: "尚未探测到该层状态" },
};

const LAYER_REASONS = {
  security_event: "出现安全提示",
  human_verification: "出现人机验证",
  state_ambiguous: "界面无法判定",
  capture_unusable: "画面不可用",
  profile_missing: "登录档案缺失",
};

const RUN_STATES = {
  idle: { text: "空闲", tone: "idle" },
  running: { text: "执行中", tone: "run" },
  succeeded: { text: "已完成", tone: "ok" },
  failed: { text: "失败", tone: "bad" },
  blocked: { text: "已阻塞", tone: "warn" },
};

const TASK_STATES = {
  pending: { text: "未开始", tone: "idle" },
  running: { text: "进行中", tone: "run" },
  done: { text: "已完成", tone: "ok" },
  already_done: { text: "已领取过", tone: "ok" },
  failed: { text: "失败", tone: "bad" },
  blocked: { text: "已阻塞", tone: "warn" },
};

const TASK_TITLES = { mail: "邮箱", chest: "活跃宝箱", sign: "月签到 / 一乐拉面", ramen: "一乐拉面" };

const QR_STATES = {
  pending_scan: { text: "等待扫码", tone: "run" },
  waiting_scan: { text: "已扫描待确认", tone: "run" },
  expired: { text: "已失效", tone: "warn" },
  consumed: { text: "已被使用", tone: "ok" },
  invalidated: { text: "已作废", tone: "idle" },
};

const AUTH_MODES = {
  off: {
    label: "免密（默认）",
    hint: "任何能打开这个入口的人都能操作本应用，包括触发任务、改端口、看实时画面。",
  },
  local_only: {
    label: "仅远端需要密码",
    hint: "本机 127.0.0.1 直连免密；经 FNOS 应用入口（含 FN Connect）等带转发的访问需要密码。",
  },
  always: {
    label: "始终需要密码",
    hint: "任何访问都要先登录。密码为首次启动显示的一次性初始密码，登录后可在本页修改。",
  },
};

const AUTH_WARNING =
  "当前免密：任何能打开该入口的人都能操作本应用（含触发任务、改端口、看画面）";

/* 管理动作错误码（架构师定稿）：加严类要一次性确认码，降级类要已认证，缺 CSRF 头直接 403 */
const ADMIN_ERRORS = {
  admin_confirm_required: "这个操作需要一次性管理确认码。",
  confirm_code_invalid: "确认码不正确，请重试。",
  admin_confirm_locked: "确认码错误次数过多，已锁定 60 秒，请稍后再试。",
  confirm_code_locked: "确认码错误次数过多，已锁定 60 秒，请稍后再试。",
  missing_request_header: "请求缺少防伪头（页面可能过旧），请刷新面板后重试。",
  origin_rejected: "请求来源不被允许，请从面板页面操作。",
};

function errorText(err, fallback) {
  if (err instanceof ApiError) return ADMIN_ERRORS[err.code] || err.message || fallback;
  return fallback;
}

/** 弹出一次性管理确认码输入框；确认返回码，取消返回 null。 */
function askAdminConfirm(reason, errorHint = "") {
  const dlg = $("confirm-dialog");
  $("confirm-reason").textContent = reason;
  $("confirm-code").value = "";
  $("confirm-error").hidden = !errorHint;
  if (errorHint) $("confirm-error").textContent = errorHint;
  return new Promise((resolve) => {
    const close = (value) => {
      dlg.close();
      $("confirm-ok").onclick = null;
      $("confirm-cancel").onclick = null;
      resolve(value);
    };
    $("confirm-ok").onclick = () => {
      const code = $("confirm-code").value.trim();
      if (!code) {
        $("confirm-error").hidden = false;
        $("confirm-error").textContent = "请输入确认码。";
        return;
      }
      close(code);
    };
    $("confirm-cancel").onclick = () => close(null);
    dlg.addEventListener("cancel", () => close(null), { once: true });
    dlg.showModal();
    $("confirm-code").focus();
  });
}

/**
 * 执行一个"加严"动作：先不带确认码试一次；服务端要求确认码时再弹框重试。
 * 本机直连后端会直接放行，所以不需要用户先去找确认码。
 */
async function runAdminAction(reason, fn) {
  const needCode = (err) =>
    err instanceof ApiError && ["admin_confirm_required", "confirm_code_invalid"].includes(err.code);
  const locked = (err) =>
    err instanceof ApiError && ["admin_confirm_locked", "confirm_code_locked"].includes(err.code);

  // 先不带码试一次：本机直连后端会直接放行，用户不必先去翻文件
  try {
    return await fn(null);
  } catch (err) {
    if (!needCode(err)) throw err;
  }

  // 远程操作：最多 3 次输入机会，错误就地提示，不在页面其它地方留下歧义
  let hint = "";
  for (let attempt = 0; attempt < 3; attempt += 1) {
    const code = await askAdminConfirm(reason, hint);
    if (code === null) return null; // 用户取消
    try {
      return await fn(code);
    } catch (err) {
      if (locked(err)) {
        toast(ADMIN_ERRORS[err.code] || "确认码错误次数过多，已锁定，请稍后再试。", "bad");
        return null; // 锁定期间重试没有意义
      }
      if (needCode(err)) {
        hint = ADMIN_ERRORS[err.code] || "确认码不正确，请重试。";
        continue;
      }
      throw err; // 来源被拒、认证失效等直接上抛
    }
  }
  throw new ApiError("确认码多次不正确，已停止本次操作。", { code: "confirm_code_invalid" });
}

/* ---------------- 全局状态 ---------------- */

const state = {
  view: "overview",
  config: null,
  authMode: "off",
  authWarning: AUTH_WARNING,
  session: null,
  tasks: null,
  selfcheck: null,
  qr: null,
  timers: { overview: 0, live: 0, qr: 0 },
  liveObjectUrl: null,
  qrObjectUrl: null,
  qrImageKey: null,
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
    loadTasks(); // 概览里的「最近一次结果」复用任务数据
  }
  if (name === "tasks") loadTasks();
  if (name === "live") {
    loadSession();
    startLiveTimer();
    if (state.qrRequested) startQrPolling();
  }
  if (name === "logs") loadLogs();
  if (name === "settings") loadConfig();
  if (name === "selfcheck") loadSelfcheck();
}

/* ---------------- 免密风险常驻提示 ---------------- */

function renderAuthNotice() {
  const bar = $("auth-notice");
  if (!bar) return;
  const isOff = state.authMode === "off";
  bar.hidden = !isOff;
  if (!isOff) return;
  // 不可关闭：这不是一次性弹窗，免密状态存在多久就显示多久
  $("auth-notice-text").textContent = state.authWarning || AUTH_WARNING;
}

/* ---------------- 概览：两层会话 ---------------- */

async function loadSession() {
  try {
    const data = await api.session();
    state.session = data;
    renderSession(data);
  } catch (err) {
    if (err instanceof ApiError && err.code === "unauthorized") return;
    setBadge($("start-badge"), "读取失败", "bad");
    setBadge($("game-badge"), "读取失败", "bad");
  }
}

function layerView(layer) {
  const view = LAYER_STATES[layer.state] || LAYER_STATES.unknown;
  let hint = view.hint;
  if (layer.state === "blocked" && layer.reason) {
    hint = "需人工处理：" + (LAYER_REASONS[layer.reason] || layer.reason);
  }
  return { view, hint };
}

function renderSession(s) {
  const start = s.start_layer || { state: "unknown" };
  const game = s.game_layer || { state: "unknown" };
  const run = s.run || { state: "idle" };

  const startV = layerView(start);
  setBadge($("start-badge"), startV.view.text, startV.view.tone);
  $("start-state").textContent = startV.hint;
  const startLeft = secondsLeft(start.expires_at);
  $("start-expire").textContent = start.expires_at
    ? `${fmtClock(start.expires_at)}${startLeft !== null ? `（${startLeft > 0 ? "剩余约 " + fmtRemain(startLeft) : "已过期"}）` : ""}`
    : start.last_ok_at
      ? `上次正常 ${fmtClock(start.last_ok_at)}`
      : "—";

  const gameV = layerView(game);
  setBadge($("game-badge"), gameV.view.text, gameV.view.tone);
  $("game-state").textContent = gameV.hint;
  $("game-expire").textContent = game.last_ok_at ? `上次正常 ${fmtClock(game.last_ok_at)}` : "—";

  // "哪层过期重扫哪层"：只有 expired/signed_out 给扫码入口；blocked 只提示人工处理
  const needScan = start.state === "expired" || start.state === "signed_out";
  const canScan = start.state !== "blocked";
  const btn = $("btn-start-login");
  btn.hidden = !(needScan || canScan);
  btn.textContent = needScan ? "重新扫码（START 层）" : "去扫码登录";
  btn.disabled = !canScan;

  const runV = RUN_STATES[run.state] || RUN_STATES.idle;
  $("run-state").textContent =
    runV.text +
    (run.current_task ? `（${TASK_TITLES[run.current_task] || run.current_task}）` : "");
  $("run-started").textContent = run.started_at ? fmtClock(run.started_at) : "—";
  $("run-next").textContent = s.next_run_at ? fmtClock(s.next_run_at) : "未配置计划";

  $("nav-dot-qr").hidden = !(start.state === "expired" || start.state === "signed_out");
}

/* ---------------- 任务 ---------------- */

function normalizeTask(task) {
  return {
    key: task.id || task.key || "unknown",
    title: task.title || task.name || TASK_TITLES[task.id] || task.id || "任务",
    state: task.status || task.state || "pending",
    at: task.finished_at || task.done_at || null,
    reason: task.reason || task.note || "",
  };
}

async function loadTasks() {
  try {
    const data = await api.tasks();
    state.tasks = data;
    renderTasks(data);
  } catch (err) {
    if (err instanceof ApiError && err.code === "unauthorized") return;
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
  name.textContent = TASK_TITLES[task.key] || task.title;
  const metaEl = document.createElement("div");
  metaEl.className = "meta";
  metaEl.textContent = task.at ? "完成于 " + fmtClock(task.at) : task.reason || "—";
  box.append(name, metaEl);
  const badge = document.createElement("span");
  badge.className = "badge " + meta.tone;
  badge.textContent = meta.text;
  li.append(idx, box, badge);
  return li;
}

function renderTasks(data) {
  const tasks = (data.tasks || []).map(normalizeTask);
  const order = data.order && data.order.length ? data.order : tasks.map((t) => t.key);
  const byKey = new Map(tasks.map((t) => [t.key, t]));

  const list = $("task-list");
  list.replaceChildren();
  order.forEach((key, i) =>
    list.append(taskRow(byKey.get(key) || { key, title: TASK_TITLES[key] || key, state: "pending" }, i)),
  );

  const overview = $("overview-tasks");
  overview.replaceChildren();
  order.slice(0, 3).forEach((key, i) =>
    overview.append(
      taskRow(byKey.get(key) || { key, title: TASK_TITLES[key] || key, state: "pending" }, i),
    ),
  );

  const running = tasks.some((t) => t.state === "running");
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
    // busy 的 message 由后端给（可能是"已有一轮在执行"，也可能是"执行器尚未接入"），
    // 直接用后端原文，避免误导用户以为是自己操作重复了
    if (err instanceof ApiError && err.code === "busy") {
      toast(err.message || "已有一轮在执行中。", "bad");
    }
    else if (err instanceof ApiError && err.code === "layer_blocked")
      toast("有层处于人工处理状态，先处理后才能执行。", "bad");
    else if (err instanceof ApiError && err.code === "unauthorized") return;
    else toast(err.message || "启动失败", "bad");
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
    if (err instanceof ApiError && err.code === "unauthorized") return;
    // not_ready=游戏层未就绪；no_frame=有会话但暂无帧。两者都是正常等待，不弹错误
    const waiting = err instanceof ApiError && ["not_ready", "no_frame"].includes(err.code);
    $("live-img").hidden = true;
    $("live-placeholder").hidden = false;
    $("live-placeholder").textContent = waiting
      ? err.code === "no_frame"
        ? "已进入游戏，正在取首帧…"
        : "尚未进入游戏，暂无画面。"
      : err.message || "画面读取失败";
    $("live-meta").textContent = "";
    $("live-corner").hidden = true;
  }
}

function startLiveTimer() {
  stopLiveTimer();
  pullLiveFrame();
  // 1 fps：服务端最多供帧 1 fps，客户端按整帧刷新；掉帧不排队
  state.timers.live = setInterval(pullLiveFrame, 1000);
}

/* ---------------- 二维码 ---------------- */

function renderQr(q) {
  state.qr = q;
  const meta = QR_STATES[q.state] || { text: "未获取", tone: "idle" };
  setBadge($("qr-badge"), meta.text, meta.tone);

  const img = $("qr-img");
  const veil = $("qr-veil");
  const showable = q.state === "pending_scan" || q.state === "waiting_scan";

  if (showable) {
    loadQrImage(q);
    veil.textContent = "";
  } else {
    img.hidden = true;
    veil.hidden = false;
    veil.textContent =
      q.state === "expired"
        ? "二维码已失效，正在自动换码…"
        : q.state === "consumed"
          ? "这枚码已被使用"
          : q.state === "invalidated"
            ? "二维码已作废"
            : "点「获取二维码」开始";
  }

  $("qr-note").textContent =
    q.state === "waiting_scan"
      ? "已扫描，请在手机上确认登录；确认期间服务端不会换码。"
      : q.state === "pending_scan"
        ? "未扫码前到期由服务端自动换码；扫码后在手机上确认即可。"
        : "码约 2 分钟失效；过期换码由服务端负责，这里只展示。";

  updateCountdown();
}

/**
 * 真实二维码出图（契约：GET /api/qr/image，仅 pending_scan / waiting_scan 有图）。
 * 用 fetch 而不是 <img src>：409 not_ready 时要给友好占位，而不是浏览器里的破图标。
 */
async function loadQrImage(q) {
  const key = [q.state, q.refresh_count ?? "", q.expires_at ?? ""].join("|");
  if (state.qrImageKey === key) return; // 同一枚码不重复取图
  state.qrImageKey = key;

  const img = $("qr-img");
  const veil = $("qr-veil");
  try {
    const res = await api.qrImage();
    const blob = await res.blob();
    if (state.qrObjectUrl) URL.revokeObjectURL(state.qrObjectUrl);
    state.qrObjectUrl = URL.createObjectURL(blob);
    img.src = state.qrObjectUrl;
    img.hidden = false;
    veil.hidden = true;
  } catch (err) {
    state.qrImageKey = null;
    img.hidden = true;
    veil.hidden = false;
    if (err instanceof ApiError && err.code === "not_ready") {
      veil.textContent = "二维码尚未就绪，等换码完成后自动出现";
    } else if (err instanceof ApiError && err.code === "unauthorized") {
      veil.textContent = "需要登录后才能查看二维码";
    } else {
      veil.textContent = "二维码已失效，等待新码";
    }
  }
}

function updateCountdown() {
  const q = state.qr;
  if (!q) return;
  const left = secondsLeft(q.expires_at);
  const el = $("qr-countdown");

  if (q.state === "waiting_scan") {
    el.textContent = left !== null && left > 0 ? `等待确认 · 码剩 ${fmtRemain(left)}` : "等待手机确认";
    el.classList.remove("expiring");
  } else if (q.state === "pending_scan") {
    el.textContent = left === null ? "—" : left > 0 ? fmtRemain(left) : "等待换码…";
    el.classList.toggle("expiring", left !== null && left <= 20);
  } else if (q.state === "expired" || q.state === "consumed" || q.state === "invalidated") {
    el.textContent = "已失效";
    el.classList.add("expiring");
  } else {
    el.textContent = "—";
    el.classList.remove("expiring");
  }

  // 注意：这里**不发**换码请求。契约规定未扫码过期由服务端定时器自动换码，
  // 前端只展示；多标签页同时换码会互相作废（服务端另有 5 秒节流）。
}

async function pollQr() {
  if (state.view !== "live") return;
  try {
    renderQr(await api.qr());
  } catch (err) {
    if (err instanceof ApiError && err.code === "unauthorized") return;
    renderQr({ state: "invalidated" });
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
    renderQr(await api.refreshQr());
    startQrPolling();
  } catch (err) {
    await handleQrError(err);
  }
}

async function requestRefresh() {
  if (state.qrInFlight) return;
  state.qrInFlight = true;
  try {
    renderQr(await api.refreshQr());
  } catch (err) {
    await handleQrError(err);
  } finally {
    state.qrInFlight = false;
  }
}

async function handleQrError(err) {
  if (err instanceof ApiError && err.code === "unauthorized") return;
  if (err instanceof ApiError && err.code === "scan_pending") {
    // 已扫描待确认：服务端拒绝换码是在保护用户手机上的这次确认，不是错误
    toast("已在手机上扫码，正在等待确认，此时不换码。");
    await pollQr();
    startQrPolling();
    return;
  }
  if (err instanceof ApiError && err.code === "refresh_rate_limited") {
    toast("换码太频繁，请等几秒再试。", "bad");
    return;
  }
  if (err instanceof ApiError && err.code === "qr_consumed") {
    renderQr({ state: "consumed" });
    return;
  }
  renderQr({ state: "invalidated" });
  toast(err.message || "二维码获取失败", "bad");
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
  state.qrImageKey = null;
  const img = $("qr-img");
  if (img) {
    img.removeAttribute("src");
    img.hidden = true;
  }
  if (state.qrObjectUrl) {
    URL.revokeObjectURL(state.qrObjectUrl);
    state.qrObjectUrl = null;
  }
  const veil = $("qr-veil");
  if (veil) {
    veil.hidden = false;
    veil.textContent = "点「获取二维码」开始";
  }
  const cd = $("qr-countdown");
  if (cd) cd.textContent = "—";
  if (!silent) toast("二维码已作废");
}

/* ---------------- 设置：端口（按 port_editable 驱动） ---------------- */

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

function renderPortSection(panel) {
  const editable = Boolean(panel.port_editable);
  $("port-editable").hidden = !editable;
  $("port-readonly").hidden = editable;

  if (editable) {
    const input = $("port-input");
    input.value = panel.port ?? "";
    input.placeholder = String(panel.recommended_port ?? "");
    $("port-recommended").textContent = String(panel.recommended_port ?? "—");
  } else {
    $("port-readonly-value").textContent = String(panel.port ?? "—");
    $("port-source").textContent =
      panel.port_source === "appcenter" ? "应用中心配置（面板只读）" : String(panel.port_source || "—");
  }

  $("port-current").textContent =
    `当前生效端口 ${panel.running_port ?? panel.port ?? "—"}` +
    (panel.port !== panel.running_port ? `，已保存为 ${panel.port}（待重启）` : "");

  if (panel.port_error) {
    setPortStatus(
      `上次端口设置未生效：${panel.port_error}。应用继续使用旧端口，请修正后重试。`,
      "bad",
    );
  } else if (panel.needs_restart) {
    setPortStatus("端口已保存，需要重启服务生效：FNOS 应用中心 → 火影日常小助手 → 停止 → 启动。", "warn");
  } else {
    setPortStatus("");
  }
}

async function loadConfig() {
  try {
    const cfg = await api.config();
    state.config = cfg;
    if (cfg.base_path) setApiBase(cfg.base_path);
    const panel = cfg.panel || {};
    state.authMode = panel.auth_mode || state.authMode;
    if (cfg.version) $("top-version").textContent = "v" + cfg.version;
    $("bind-addr").textContent = `${panel.bind_host || "127.0.0.1"}:${panel.running_port ?? panel.port ?? "—"}`;
    $("fnos-entry").textContent = "经 FNOS 应用中心入口访问（含 FN Connect），面板只绑本机";
    $("lan-toggle").checked = Boolean((cfg.lan || {}).enabled);
    renderPortSection(panel);
    renderAuthSettings(panel);
    renderAuthNotice();
  } catch (err) {
    if (err instanceof ApiError && err.code === "unauthorized") return;
    toast(err.message || "设置读取失败", "bad");
  }
}

async function savePort() {
  const cfg = state.config || {};
  const panel = cfg.panel || {};
  if (!panel.port_editable) {
    setPortStatus("当前入口模式下端口只读：请在 FNOS 应用中心 → 火影日常小助手 → 配置 里修改。", "warn");
    return;
  }
  const check = validatePort($("port-input").value, cfg);
  const input = $("port-input");
  input.setAttribute("aria-invalid", check.ok ? "false" : "true");
  if (!check.ok) {
    setPortStatus(check.message, "bad");
    input.focus();
    return;
  }
  if (check.port === panel.port) {
    setPortStatus("和已保存的端口相同，不需要保存。", "warn");
    return;
  }

  $("btn-port-save").disabled = true;
  try {
    // 改端口属于"加严"类管理动作：本机直连后端免确认码，远程会要一次性确认码
    const result = await runAdminAction(
      "修改面板端口是一项管理操作。远程操作需要一次性确认码（数据目录 admin_confirm.txt）。",
      (code) => api.setPort(check.port, code),
    );
    if (result === null) {
      setPortStatus("已取消修改端口。", "warn");
      return;
    }
    // needs_restart 由服务端给，前端不自行推断
    await loadConfig();
    setPortStatus(
      `端口已保存为 ${check.port}，需要重启服务生效：FNOS 应用中心 → 火影日常小助手 → 停止 → 启动。`,
      "ok",
    );
  } catch (err) {
    input.setAttribute("aria-invalid", "true");
    if (err instanceof ApiError && err.code === "port_in_use") {
      setPortStatus(`端口 ${check.port} 被占用，请换一个；不会自动改端口。`, "bad");
    } else if (err instanceof ApiError && err.code === "port_read_only") {
      setPortStatus("当前入口模式下端口只读：请在应用中心 → 配置 里修改。", "bad");
      await loadConfig();
    } else if (err instanceof ApiError && err.code === "unauthorized") {
      return;
    } else {
      setPortStatus(errorText(err, "保存失败"), "bad");
    }
  } finally {
    $("btn-port-save").disabled = false;
  }
}

/* ---------------- 设置：认证模式 ---------------- */

function renderAuthSettings(panel) {
  const mode = panel.auth_mode || "off";
  state.authMode = mode;
  const select = $("auth-mode");
  select.value = mode;
  const info = AUTH_MODES[mode] || AUTH_MODES.off;
  $("auth-mode-hint").textContent = info.hint;
  $("auth-warning").hidden = mode !== "off";
  $("auth-warning").textContent = AUTH_WARNING;
  $("pw-card").hidden = false;
}

// 认证模式的方向性：off < local_only < always。
// 往更严的方向走＝加严（要一次性确认码）；往更松的方向走＝降级（必须已认证）。
const AUTH_RANK = { off: 0, local_only: 1, always: 2 };

async function saveAuthMode() {
  const mode = $("auth-mode").value;
  const current = (state.config && state.config.panel && state.config.panel.auth_mode) || "off";
  const btn = $("btn-auth-save");
  btn.disabled = true;
  try {
    const stricter = (AUTH_RANK[mode] ?? 0) > (AUTH_RANK[current] ?? 0);
    if (stricter) {
      const result = await runAdminAction(
        "切换到更严格的登录保护是一项加严操作。远程操作需要一次性确认码（数据目录 admin_confirm.txt）。",
        (code) => api.setAuthMode(mode, code),
      );
      if (result === null) {
        toast("已取消切换。");
        $("auth-mode").value = current;
        return;
      }
    } else {
      // 降级：服务端要求已认证；未登录时这里会拿到 401 并被送到登录页
      await api.setAuthMode(mode);
    }
    toast(`认证模式已切换为「${(AUTH_MODES[mode] || {}).label || mode}」`);
    await loadConfig();
    if (mode === "always") toast("已改为始终需要密码：刷新或下一步操作会要求登录。");
  } catch (err) {
    if (err instanceof ApiError && err.code === "unauthorized") return;
    if (err instanceof ApiError && err.code === "not_found") {
      toast("后端还没提供切换接口（POST /api/auth/mode），请联系后端补齐。", "bad");
      $("auth-mode").value = current;
    } else {
      toast(errorText(err, "切换失败"), "bad");
      $("auth-mode").value = current;
    }
  } finally {
    btn.disabled = false;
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
  if (a.length < 8) return show("新密码至少 8 位。", "bad");
  if (a !== b) return show("两次输入的新密码不一致。", "bad");
  if (a === oldPw) return show("新密码不能和当前密码相同。", "bad");

  $("btn-pw-save").disabled = true;
  try {
    await api.changePassword(oldPw, a);
    show("密码已修改，所有会话已失效。", "ok");
    if (state.authMode !== "off") setTimeout(() => location.replace("login.html"), 1200);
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
    if (data.auth_mode) state.authMode = data.auth_mode;
    if (data.auth_warning) state.authWarning = data.auth_warning;
    renderAuthNotice();

    const rows = [];
    const mode = data.auth_mode || state.authMode || "off";
    rows.push({
      name: "认证模式",
      ok: mode === "off" ? false : true,
      value: (AUTH_MODES[mode] || AUTH_MODES.off).label,
      note:
        mode === "off"
          ? "当前免密：任何能打开该入口的人都能操作本应用"
          : (AUTH_MODES[mode] || {}).hint || "",
    });

    for (const f of data.secret_files || []) {
      if (f.exists === false) {
        rows.push({ name: `${f.name} 权限`, ok: true, value: "未创建", note: "尚未生成（首次需要时创建）" });
        continue;
      }
      rows.push({
        name: `${f.name} 权限`,
        ok: Boolean(f.ok),
        value: f.mode || "—",
        note: f.ok ? "符合 0600 要求" : "应为 0600（仅属主可读写）",
      });
    }

    rows.push({
      name: "初始密码是否已改",
      ok: mode === "off" ? null : Boolean(data.password_changed),
      value: data.password_changed ? "已改" : "仍是初始密码",
      note: mode === "off" ? "免密模式下密码暂不生效" : "",
    });

    const bind = data.bind || {};
    rows.push({
      name: "监听地址",
      ok: true,
      value: `${bind.host || "—"}:${bind.running_port ?? bind.port ?? "—"}`,
      note:
        bind.host === "127.0.0.1" || bind.host === "localhost"
          ? "仅本机，经 FNOS 入口访问"
          : "已开放到非本机地址",
    });

    if (data.port_error) {
      rows.push({ name: "端口设置", ok: false, value: data.port_error, note: "上次改端口未生效，仍在用旧端口" });
    }

    const entry = data.fnos_entry || {};
    rows.push({
      name: "FNOS 入口可达",
      ok: entry.reachable === true ? true : entry.reachable === false ? false : null,
      value: entry.reachable === true ? "可达" : entry.reachable === false ? "不可达" : "未检测",
      note: entry.note || "阶段 5 实机验收后回填",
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
      badge.textContent = r.ok === true ? "通过" : r.ok === false ? "注意" : "待确认";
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

/* ---------------- 日志 ---------------- */

async function loadLogs() {
  try {
    const data = await api.logs(300);
    const entries = data.entries || data.items || [];
    const body = $("log-body");
    body.replaceChildren();
    for (const item of entries) {
      const span = document.createElement("span");
      const lv = String(item.level || "info").toLowerCase();
      if (lv === "warn" || lv === "warning") span.className = "lv-warn";
      if (lv === "error") span.className = "lv-error";
      const when = item.time || item.ts || "";
      const text = item.text || item.msg || "";
      const src = item.source ? `[${item.source}] ` : "";
      span.textContent = `${when}  ${lv.toUpperCase().padEnd(5)}  ${src}${text}\n`;
      body.append(span);
    }
    if (!body.childElementCount) body.textContent = "暂无日志。";
    $("log-meta").textContent = `保留 30 天 · 显示最近 ${entries.length} 条`;
  } catch (err) {
    if (err instanceof ApiError && err.code === "unauthorized") return;
    toast(err.message || "日志读取失败", "bad");
  }
}

/* ---------------- 事件绑定与启动 ---------------- */

function bindEvents() {
  for (const btn of document.querySelectorAll(".nav button[data-view]")) {
    btn.addEventListener("click", () => {
      location.hash = "#" + btn.dataset.view;
    });
  }
  window.addEventListener("hashchange", () => showView(location.hash.replace(/^#/, "")));

  $("btn-run-now").addEventListener("click", runNow);
  $("btn-run-now-2").addEventListener("click", runNow);
  $("btn-start-login").addEventListener("click", () => showView("live"));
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

  $("auth-mode").addEventListener("change", () => {
    const mode = $("auth-mode").value;
    $("auth-mode-hint").textContent = (AUTH_MODES[mode] || AUTH_MODES.off).hint;
  });
  $("btn-auth-save").addEventListener("click", saveAuthMode);

  $("lan-toggle").addEventListener("change", async (ev) => {
    const enabled = ev.target.checked;
    if (!enabled) {
      try {
        await api.setLan(false);
        toast("已关闭局域网直接访问。");
      } catch (err) {
        ev.target.checked = true;
        toast(errorText(err, "关闭直接访问失败"), "bad");
      }
      return;
    }
    try {
      const result = await runAdminAction(
        "开放局域网访问是一项加严操作，远程操作需要一次性确认码（数据目录 admin_confirm.txt）。",
        (code) => api.setLan(true, code),
      );
      if (result === null) {
        ev.target.checked = false;
        toast("已取消开放局域网访问。");
        return;
      }
      toast("已开启局域网直接访问，请确保已设置强密码。", "bad");
    } catch (err) {
      ev.target.checked = false;
      toast(errorText(err, "开启失败"), "bad");
    }
  });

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

setUnauthorizedHandler(() => {
  // 只有"需要密码"的模式才会拿到 401；免密模式下不该出现
  if (state.authMode === "off") return;
  if (!location.pathname.endsWith("/login.html")) {
    location.replace("login.html?next=" + encodeURIComponent(location.hash || ""));
  }
});

async function boot() {
  bindEvents();

  // 先取一次 config：拿到 base_path（反代前缀）与 auth_mode（免密与否）
  try {
    const cfg = await api.config();
    state.config = cfg;
    if (cfg.base_path) setApiBase(cfg.base_path);
    const panel = cfg.panel || {};
    state.authMode = panel.auth_mode || "off";
    if (cfg.version) $("top-version").textContent = "v" + cfg.version;
    // 提前把认证模式回填到设置页，避免用户打开设置时看到默认项「免密」而误判
    renderAuthSettings(panel);
  } catch (err) {
    if (err instanceof ApiError && err.code === "unauthorized") {
      location.replace("login.html");
      return;
    }
    if (err instanceof ApiError && err.code === "network") toast(err.message, "bad");
  }

  renderAuthNotice();
  showView(location.hash.replace(/^#/, "") || "overview");

  // 概览每 3 秒刷新一次；执行中的一轮会自动反映到界面上
  setInterval(() => {
    if (state.view === "overview" && !document.hidden) loadSession();
  }, 3000);
  // 倒计时独立 1 秒一跳，和二维码轮询解耦
  setInterval(updateCountdown, 1000);

  // 首屏拿一次自检：免密风险文案与后端同源，顺便刷新版本号
  try {
    const data = await api.selfcheck();
    state.selfcheck = data;
    if (data.auth_mode) state.authMode = data.auth_mode;
    if (data.auth_warning) state.authWarning = data.auth_warning;
    renderAuthNotice();
  } catch {
    /* 免密模式下自检失败不影响使用 */
  }
}

boot();
