/* 面板 API 客户端（唯一取值处）。
 *
 * 契约见 docs/api-contract.md（架构师 2026-12-16 11:15 定稿）。要点：
 * - 全部同源相对路径；前缀 `BASE = (config.base_path || "") + "/api"`，不写死 host/端口。
 * - 错误信封统一 `{"error":{"code":"<snake_case>","message":"<中文>"}}`（4xx/5xx）。
 * - 认证 cookie `naruto_session`；`auth.mode=off` 时服务端不返回 401。
 * - 浏览器侧不存会话/密码（no localStorage / sessionStorage / document.cookie）。
 */

export class ApiError extends Error {
  constructor(message, { code = "unknown", status = 0, port = null } = {}) {
    super(message);
    this.name = "ApiError";
    this.code = code;
    this.status = status;
    this.port = port;
  }
}

// 未拿到 base_path 之前用「相对文档的 api/」，这样即使被反代到
// /app/com.naruto.fnos/ 之下也能正确解析；拿到 base_path 后再显式拼前缀。
let API_BASE = "api/";
let onUnauthorized = null;

export function setApiBase(basePath) {
  const prefix = String(basePath || "").replace(/\/+$/, "");
  API_BASE = prefix ? `${prefix}/api/` : "api/";
}

export function setUnauthorizedHandler(handler) {
  onUnauthorized = handler;
}

function buildUrl(path) {
  // path 以 "/" 开头：去掉前导斜杠后拼到 BASE 上
  return API_BASE + String(path).replace(/^\/+/, "");
}

// 反 CSRF：架构师定稿要求所有非 GET 请求带这个头，缺失服务端 403 missing_request_header。
// 放在统一入口，避免逐个接口漏加。
const REQUEST_HEADER = { name: "X-Naruto-Request", value: "1" };

async function request(path, { method = "GET", body = null, signal = null, raw = false } = {}) {
  const init = { method, credentials: "same-origin", signal, headers: {} };
  if (method !== "GET") init.headers[REQUEST_HEADER.name] = REQUEST_HEADER.value;
  if (body !== null) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }

  let res;
  try {
    res = await fetch(buildUrl(path), init);
  } catch (err) {
    if (err && err.name === "AbortError") throw err;
    throw new ApiError("连不上面板服务，请确认服务在运行；改过端口需重启服务。", {
      code: "network",
    });
  }

  if (res.status === 401) {
    if (onUnauthorized) onUnauthorized();
    throw new ApiError("需要登录后才能访问面板。", { code: "unauthorized", status: 401 });
  }

  if (raw && res.ok) return res;

  let payload = null;
  const type = res.headers.get("Content-Type") || "";
  if (type.includes("application/json")) {
    try {
      payload = await res.json();
    } catch {
      payload = null;
    }
  }

  if (!res.ok) {
    // 契约：{"error":{"code","message"}}；早期实现有顶层 code/message，一并兼容
    const env = (payload && payload.error) || payload || {};
    const code = env.code || `http_${res.status}`;
    const message = env.message || `请求失败（HTTP ${res.status}）`;
    throw new ApiError(message, { code, status: res.status, port: env.port || null });
  }
  return payload;
}

export const api = {
  config: (signal) => request("/config", { signal }),
  session: (signal) => request("/session", { signal }),
  tasks: (signal) => request("/tasks", { signal }),
  startRun: () => request("/run", { method: "POST" }),
  live: (signal) => request("/live", { signal, raw: true }),
  qr: (signal) => request("/qr", { signal }),
  qrImage: (signal) => request("/qr/image", { signal, raw: true }),
  refreshQr: () => request("/qr/refresh", { method: "POST" }),
  releaseQr: () => {
    // 离开页面必须让二维码尽快失效；sendBeacon 不保证送达，失败也不阻塞用户
    const url = buildUrl("/qr/release");
    const blob = new Blob(["{}"], { type: "application/json" });
    if (navigator.sendBeacon && navigator.sendBeacon(url, blob)) return;
    fetch(url, { method: "POST", keepalive: true, credentials: "same-origin" }).catch(() => {});
  },
  setPort: (port, confirmCode) =>
    request("/config/panel", {
      method: "PUT",
      body: confirmCode ? { port, confirm_code: confirmCode } : { port },
    }),
  setAuthMode: (mode, confirmCode) =>
    request("/auth/mode", {
      method: "POST",
      body: confirmCode ? { mode, confirm_code: confirmCode } : { mode },
    }),
  setLan: (enabled, confirmCode) =>
    request("/config/lan", {
      method: "POST",
      body: enabled && confirmCode ? { enabled, confirm_code: confirmCode } : { enabled },
    }),
  selfcheck: (signal) => request("/selfcheck", { signal }),
  logs: (limit = 300, signal) => request(`/logs?limit=${encodeURIComponent(limit)}`, { signal }),
  changePassword: (oldPassword, newPassword) =>
    request("/auth/password", {
      method: "POST",
      body: { old_password: oldPassword, new_password: newPassword },
    }),
  login: (password) => request("/auth/login", { method: "POST", body: { password } }),
  logout: () => request("/auth/logout", { method: "POST" }),
  firstRunAck: () => request("/auth/first-run-ack", { method: "POST" }),
};
