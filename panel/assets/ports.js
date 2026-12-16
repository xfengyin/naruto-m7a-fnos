/* 面板端口校验（纯函数，无 DOM / 无网络依赖，便于单测与复用）。
 *
 * 规则与服务端 config.py 保持一致：
 * - 整数、范围 [min_port, max_port]
 * - 不得落在 reserved_ports（常见软件端口）里
 * 服务端仍是最终判定者：这里只是让用户在点击保存前就看到错误，
 * 避免"填完提交才失败"。
 */

export function validatePort(raw, cfg) {
  const panel = (cfg && cfg.panel) || {};
  const text = String(raw ?? "").trim();

  if (!text) return { ok: false, code: "port_empty", message: "请输入端口。" };
  if (!/^\d+$/.test(text)) return { ok: false, code: "port_invalid", message: "端口必须是整数。" };

  const port = Number(text);
  const min = panel.min_port ?? 1024;
  const max = panel.max_port ?? 65535;
  if (port < min || port > max) {
    return { ok: false, code: "port_out_of_range", message: `端口必须在 ${min}–${max} 之间。` };
  }

  const reserved = panel.reserved_ports || [];
  if (reserved.includes(port)) {
    const rec = panel.recommended_port;
    return {
      ok: false,
      code: "port_reserved",
      message: `端口 ${port} 是常见软件端口，请换一个${rec ? `（建议 ${rec} 附近）` : ""}。`,
    };
  }

  return { ok: true, code: "ok", port };
}
