/* 面板 API 客户端。
 *
 * 契约约定（字段名待架构师在阶段 2 定稿，本文件是前端的唯一取值处，
 * 后端改名只需改这里，视图层不动）：
 *
 *   GET  /api/session      -> {start_layer:{...}, game_layer:{...}, run:{...}, next_run_at}
 *   GET  /api/tasks        -> {order:[key], tasks:[{key,name,state,done_at,note}]}
 *   POST /api/run          -> 202 {ok:true,run_id} | 409 {code,message}
 *   GET  /api/live         -> PNG（头：X-Viewport、X-Frame-Rect、X-Redacted）
 *   GET  /api/qr           -> {state,expires_at,ttl_seconds,refresh_count,layer,decode_ok}
 *   GET  /api/qr/image     -> PNG（短时内存图，禁止落盘）
 *   POST /api/qr/refresh   -> {ok:true,state,expires_at}
 *   POST /api/qr/release   -> 离开页面时尽力通知后端释放二维码
 *   GET  /api/config       -> {panel:{port,recommended_port,min_port,max_port,
 *                              reserved_ports[],needs_restart},
 *                             lan:{enabled}, version, data_dir}
 *   PUT  /api/config/panel -> {port} -> 200 {ok:true,port,needs_restart:true}
 *                             400 {code:"port_invalid"|"port_out_of_range"|"port_reserved",message}
 *                             409 {code:"port_in_use",message,port}
 *   POST /api/config/lan   -> {enabled} -> {ok:true}
 *   GET  /api/selfcheck    -> {secret_files:[{name,mode,ok}], password_changed,
 *                             bind:{host,port}, fnos_entry:{reachable,note}, version}
 *   GET  /api/logs?limit=  -> {items:[{ts,level,msg}]}
 *   POST /api/auth/password {old,new} -> {ok:true} | 400 {code,message}
 *   POST /api/auth/logout  -> {ok:true}
 *
 * 全部相对路径：FNOS 应用入口/反代可能带路径前缀，不能写死 host 或 origin。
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

async function request(path, { method = "GET", body = null, signal = null, raw = false } = {}) {
  const init = { method, credentials: "same-origin", signal, headers: {} };
  if (body !== null) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }

  let res;
  try {
    res = await fetch(path, init);
  } catch (err) {
    if (err && err.name === "AbortError") throw err;
    // 面板服务停了 / 反代断了：给出能指导用户操作的错误，而不是 "Failed to fetch"
    throw new ApiError("连不上面板服务，请确认服务在运行；改过端口需重启服务。", {
      code: "network",
    });
  }

  if (res.status === 401) {
    // 会话失效（改密、过期、后台重启）——统一回登录页，避免在各视图里各写一份
    if (!location.pathname.endsWith("/login.html")) {
      location.replace("login.html?next=" + encodeURIComponent(location.hash || ""));
    }
    throw new ApiError("登录已失效，请重新登录。", { code: "unauthorized", status: 401 });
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
    const msg = (payload && (payload.message || payload.error)) || `请求失败（HTTP ${res.status}）`;
    throw new ApiError(msg, {
      code: (payload && payload.code) || `http_${res.status}`,
      status: res.status,
      port: (payload && payload.port) || null,
    });
  }
  return payload;
}

export const api = {
  session: (signal) => request("/api/session", { signal }),
  tasks: (signal) => request("/api/tasks", { signal }),
  startRun: () => request("/api/run", { method: "POST" }),
  live: (signal) => request("/api/live", { signal, raw: true }),
  qr: (signal) => request("/api/qr", { signal }),
  refreshQr: () => request("/api/qr/refresh", { method: "POST" }),
  releaseQr: () => {
    // 离开页面必须让二维码尽快失效；sendBeacon 不保证送达，失败也不阻塞用户
    const blob = new Blob(["{}"], { type: "application/json" });
    if (navigator.sendBeacon && navigator.sendBeacon("/api/qr/release", blob)) return;
    fetch("/api/qr/release", { method: "POST", keepalive: true, credentials: "same-origin" }).catch(
      () => {},
    );
  },
  config: (signal) => request("/api/config", { signal }),
  setPort: (port) => request("/api/config/panel", { method: "PUT", body: { port } }),
  setLan: (enabled) => request("/api/config/lan", { method: "POST", body: { enabled } }),
  selfcheck: (signal) => request("/api/selfcheck", { signal }),
  logs: (limit = 200, signal) => request(`/api/logs?limit=${encodeURIComponent(limit)}`, { signal }),
  changePassword: (oldPassword, newPassword) =>
    request("/api/auth/password", { method: "POST", body: { old: oldPassword, new: newPassword } }),
  logout: () => request("/api/auth/logout", { method: "POST" }),
};
