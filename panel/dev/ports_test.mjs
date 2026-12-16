/* 端口校验单测（纯前端逻辑，不需要浏览器）。
 *
 *   node --test panel/dev/ports_test.mjs
 *
 * CI 里如果装了 Node 就直接跑；没装也不影响 Python 门禁，
 * 因为同一套规则在服务端 config.py 里还有一份权威实现与测试。
 */

import test from "node:test";
import assert from "node:assert/strict";
import { validatePort } from "../assets/ports.js";

// 保留端口与默认值来自服务端导出（scripts/dump_panel_reserved_ports.py 生成），
// 不再手抄 —— 手抄会与 config.RESERVED_PORTS 漂移，导致前端永远绿、后端已经改了。
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const HERE = dirname(fileURLToPath(import.meta.url));
const FIXTURE = JSON.parse(
  readFileSync(join(HERE, "reserved_ports.generated.json"), "utf8"),
);

// fixture 里服务端的 DEFAULT_PORT 在 /api/config 上是对外的 recommended_port，
// 这里显式映射一次，避免前端猜字段名。
const CFG = {
  panel: {
    min_port: FIXTURE.min_port,
    max_port: FIXTURE.max_port,
    recommended_port: FIXTURE.default_port,
    reserved_ports: FIXTURE.reserved_ports,
  },
};

test("推荐默认值可用", () => {
  const r = validatePort(18765, CFG);
  assert.equal(r.ok, true);
  assert.equal(r.port, 18765);
});

test("字符串端口可归一化", () => {
  const r = validatePort(" 18767 ", CFG);
  assert.equal(r.ok, true);
  assert.equal(r.port, 18767);
});

test("常见软件端口被拒绝并提示建议值", () => {
  const r = validatePort(8080, CFG);
  assert.equal(r.ok, false);
  assert.equal(r.code, "port_reserved");
  assert.match(r.message, /常见软件端口/);
  assert.match(r.message, /18765/);
});

test("特权端口段被拒绝", () => {
  const r = validatePort(80, CFG);
  assert.equal(r.ok, false);
  assert.equal(r.code, "port_out_of_range");
});

test("超出上限被拒绝", () => {
  const r = validatePort(65536, CFG);
  assert.equal(r.ok, false);
  assert.equal(r.code, "port_out_of_range");
});

test("非整数被拒绝", () => {
  for (const bad of ["abc", "18.5", "1e5", "-1", "0x10"]) {
    const r = validatePort(bad, CFG);
    assert.equal(r.ok, false, `应拒绝 ${bad}`);
  }
});

test("空值被拒绝", () => {
  const r = validatePort("", CFG);
  assert.equal(r.ok, false);
  assert.equal(r.code, "port_empty");
});

test("配置缺失时只用区间校验，不误报黑名单", () => {
  const r = validatePort(8080, null);
  assert.equal(r.ok, true, "没有黑名单时应放行，由服务端终判");
});
