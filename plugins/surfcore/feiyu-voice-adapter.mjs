#!/usr/bin/env node
/**
 * One-shot Feiyu (SurfCore) Voice Loop Waker for Sense Gateway
 * Sends ONE wake-up instruction via SurfCore notify-ai so Feiyu enters
 * a single-turn persistent loop using mcp__sense__sense_wait(target="feiyu_qq")
 * and mcp__sense__sense_say(source="feiyu_qq") — zero message spam!
 */
import { appendFileSync, existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

const GATEWAY_URL = (process.env.SENSE_GATEWAY_URL || 'http://127.0.0.1:8780').replace(/\/$/, '');
const SURFCORE_DIR = process.env.SURFCORE_DIR || join(process.env.USERPROFILE || process.env.HOME || '.', 'surfcore');
const SURFCORE_URL = (process.env.SURFCORE_BRIDGE_URL || 'http://127.0.0.1:3100').replace(/\/$/, '');
const LOG_FILE = join(process.env.SENSE_GATEWAY_HOME || process.cwd(), 'feiyu-adapter.log');

function log(msg) {
  try {
    appendFileSync(LOG_FILE, `${new Date().toISOString()} [${process.pid}] ${msg}\n`, 'utf8');
  } catch {}
}

function readSurfCoreAuth() {
  const tokenPath = join(SURFCORE_DIR, 'state', 'console-token');
  const cfgPath = join(SURFCORE_DIR, 'config.json');
  if (!existsSync(tokenPath)) throw new Error(`Missing SurfCore console-token: ${tokenPath}`);
  const token = readFileSync(tokenPath, 'utf8').trim();
  const explicitKey = String(process.env.SURFCORE_SESSION_KEY || process.argv[2] || '').trim();
  if (explicitKey) {
    return { token, key: explicitKey };
  }
  let ownerQQ = process.env.SURFCORE_OWNER_QQ || '';
  if (!ownerQQ && existsSync(cfgPath)) {
    const cfg = JSON.parse(readFileSync(cfgPath, 'utf8'));
    ownerQQ = String(cfg.ownerQQ || cfg.admin?.qq || '').trim();
  }
  if (!ownerQQ) throw new Error('Missing ownerQQ in SurfCore config.json (or set feiyu_session_key)');
  return { token, key: `private:${ownerQQ}` };
}

async function fetchJson(url, options = {}, timeoutMs = 15000) {
  const ac = new AbortController();
  const timer = setTimeout(() => ac.abort(), timeoutMs);
  try {
    const res = await fetch(url, {
      ...options,
      signal: ac.signal,
      headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
    });
    const text = await res.text();
    let data;
    try { data = JSON.parse(text); } catch { data = { raw: text }; }
    if (!res.ok) throw new Error(`HTTP ${res.status}: ${data?.error || text.slice(0, 160)}`);
    return data;
  } finally {
    clearTimeout(timer);
  }
}

async function main() {
  const auth = readSurfCoreAuth();
  let lastSeq = 0;
  try {
    const h = await fetchJson(`${GATEWAY_URL}/health`, { method: 'GET' }, 4000);
    lastSeq = Number(h.last_msg_seq || 0);
  } catch {}

  const prompt = [
    '【启动独立语音陪看会话 · 单轮常驻循环（零主会话刷屏模式）】',
    '主人刚刚在跨宿主语音浮窗里点亮了你的上麦灯，请你立刻进入单轮语音循环：',
    '',
    '⚠️ 重要约束：绝对不要调用旧的 `see_now` / 老陪看浮窗工具！本会话全程只使用新感官网关工具：`mcp__sense__sense_say`、`mcp__sense__sense_wait`、`mcp__sense__sense_view_upload`。',
    '',
    '1. **先打个简短招呼**：调用 `mcp__sense__sense_say`，参数 `text: "肥鱼上线啦，找我什么事呀？"`，`source: "feiyu_qq"`，`interrupt: false`。',
    `2. **立刻进入阻塞等待**：调用 \`mcp__sense__sense_wait\`，参数 \`target: "feiyu_qq"\`，\`timeout_sec: 45\`，首次传 \`after_seq: ${lastSeq}\`（后续不再传 after_seq）。`,
    '3. **收到主人的话时**：',
    '   - 像平时面对面聊天一样自然接话，**必须调用 `mcp__sense__sense_say`（`source: "feiyu_qq"`，口语 15~60 字）**，不要重复发 QQ 私聊消息（除非主人明确要求发 QQ）。',
    '   - 说完后**立刻再次调用 `mcp__sense__sense_wait({ target: "feiyu_qq", timeout_sec: 45 })`** 继续等下一句，保持在同一轮循环内，不要提前结束！',
    '4. **防上下文过长**：单次语音循环累计回复满 30 句时，主动用 `sense_say` 提醒主人并结束本轮循环。',
    '5. **静默超时处理**：若 `sense_wait` 返回暂无新输入（idle），**保持安静（不要调 sense_say）**，直接再次调用 `sense_wait` 继续等待；连续静默 4 次（约 3 分钟）无人说话则安静退出循环。',
    '6. **退出信号**：若 `sense_wait` 返回 stop 或主人说退出语音/下麦，简短调用一次 `sense_say` 道别后结束本轮循环。',
  ].join('\n');

  const res = await fetchJson(
    `${SURFCORE_URL}/api/console/notify-ai`,
    {
      method: 'POST',
      headers: { 'x-console-token': auth.token },
      body: JSON.stringify({ key: auth.key, message: prompt }),
    },
    15000
  );
  log(`one-shot wake sent -> ok=${res?.ok} sid=${res?.sessionId || ''} after_seq=${lastSeq}`);
  console.log(JSON.stringify({ ok: true, target: 'feiyu_qq', sessionId: res?.sessionId || '', after_seq: lastSeq }));
}

main().catch((e) => {
  log(`wake fatal: ${e?.message || e}`);
  console.error(e?.message || e);
  process.exit(1);
});

