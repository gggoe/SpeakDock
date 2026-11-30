#!/usr/bin/env node
// DSH 侧的「感官网关」客户端（stdio MCP server）。
//
// 目的：让 DSH 里的助手能用**共用的**那套语音能力（麦克风 / 说话 / 打断），
// 而不是各自维护一份。能力本体在本地 SpeakDock Gateway（127.0.0.1:8780），
// 这个文件只是一层薄壳：把 HTTP 端点包成 4 个工具。
//
// 为什么走 MCP 而不是改插件：
//   dsh-see-now 在 node_modules 里，每次升级都会被整包替换（今天已经踩过两次），
//   而这层薄壳在我们自己的仓库里，升级不会动。
//
// 为什么用「工具返回值」而不是别的投递方式：
//   工具结果不是用户消息 —— 主会话不会因此多出一条可见消息，
//   但模型拿得到全部文字。这是 Antigravity 那边验证过的同一条路子。
//
// 分工（2026-11-29 与哈基米商定）：
//   · 听 / 说 / 打断 / 对话流 → 走网关（这个文件）
//   · 看屏幕（挑帧 + 拼图 + token 预算）→ 仍由 dsh-see-now 负责，不在这里重做
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';

import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js';
import { StdioServerTransport } from '@modelcontextprotocol/sdk/server/stdio.js';
import { z } from 'zod';

const BASE = (process.env.SENSE_GATEWAY_URL || 'http://127.0.0.1:8780').replace(/\/+$/, '');
const DEFAULT_TARGET = process.env.SENSE_TARGET || 'dsh';

/** 游标：记住 `/chat/wait` 已经消费到哪个 msg_seq，免得每次都靠我传参。 */
const CURSOR_FILE = process.env.SENSE_CURSOR_FILE
  || path.join(os.homedir(), '.speakdock', 'sense-cursor.json');

function readCursor(target) {
  try {
    const all = JSON.parse(fs.readFileSync(CURSOR_FILE, 'utf8')) || {};
    return Number(all[target]) || 0;
  } catch {
    return 0;
  }
}

function writeCursor(target, seq) {
  try {
    let all = {};
    try { all = JSON.parse(fs.readFileSync(CURSOR_FILE, 'utf8')) || {}; } catch { /* 首次 */ }
    all[target] = Number(seq) || 0;
    fs.mkdirSync(path.dirname(CURSOR_FILE), { recursive: true });
    fs.writeFileSync(CURSOR_FILE, JSON.stringify(all, null, 1), 'utf8');
  } catch { /* 游标写不进去不该影响这次调用 */ }
}

async function call(method, pathAndQuery, body, timeoutMs) {
  const url = `${BASE}${pathAndQuery}`;
  const init = { method, signal: AbortSignal.timeout(timeoutMs) };
  if (body !== undefined) {
    init.headers = { 'content-type': 'application/json; charset=utf-8' };
    init.body = Buffer.from(JSON.stringify(body), 'utf8');
  }
  const res = await fetch(url, init);
  const text = await res.text();
  if (!res.ok) {
    throw new Error(`网关 ${res.status}：${text.slice(0, 200)}`);
  }
  try {
    return JSON.parse(text);
  } catch {
    return { raw: text };
  }
}

const USER_CLOSED_FILE = path.join(os.homedir(), '.speakdock', 'user-closed.json');
const USER_CLOSED_HARD_COOLDOWN_SEC = 60;
const USER_CLOSED_LOCK_SEC = 300;      // 5 分钟后不再自动拉起，需用户手动重开
const USER_CLOSED_RESET_SEC = 1800;    // 30 分钟后自然过期
const MAX_AUTO_OPENS_PER_10MIN = 2;

function readUserClosedState() {
  try {
    if (!fs.existsSync(USER_CLOSED_FILE)) return { closed_at: null, auto_open_times: [] };
    const raw = fs.readFileSync(USER_CLOSED_FILE, 'utf8').replace(/^\uFEFF/, '');
    const data = JSON.parse(raw);
    return {
      closed_at: Number(data?.closed_at) || null,
      auto_open_times: Array.isArray(data?.auto_open_times) ? data.auto_open_times.map(Number).filter(Number.isFinite) : [],
    };
  } catch {
    return { closed_at: null, auto_open_times: [] };
  }
}

function recordAutoOpenTime() {
  try {
    const nowSec = Math.floor(Date.now() / 1000);
    const st = readUserClosedState();
    const recent = st.auto_open_times.filter((t) => (nowSec - t) <= 600);
    recent.push(nowSec);
    fs.mkdirSync(path.dirname(USER_CLOSED_FILE), { recursive: true });
    fs.writeFileSync(USER_CLOSED_FILE, JSON.stringify({ closed_at: st.closed_at, auto_open_times: recent }, null, 2), 'utf8');
  } catch {}
}

/** 统一的失败话术：网关没起时结合共享冷却文件返回清晰契约文案。 */
function failText(err) {
  const msg = String(err?.message ?? err);
  if (/手动关闭浮窗|已达自动拉起上限|网关已停止/.test(msg)) return msg;
  if (/ECONNREFUSED|fetch failed|无法连接/i.test(msg)) {
    const st = readUserClosedState();
    if (st.closed_at) {
      const ago = Math.max(0, Math.floor(Date.now() / 1000) - st.closed_at);
      if (ago < USER_CLOSED_RESET_SEC) {
        return `感官网关已停止（用户于 ${ago} 秒前手动关闭了浮窗）。如需重新启用，请由用户手动打开浮窗或显式要求重开。`;
      }
    }
    return `感官网关没在跑（${BASE}）。启动：首次使用请先运行 SpeakDock 的 gateway/scripts/setup.ps1 完成环境初始化，再运行 gateway/scripts/open-window.ps1 启动本机网关与浮窗。`;
  }
  return `感官网关调用失败：${msg}`;
}

function findGatewayDirs() {
  const dirs = [];
  if (process.env.SENSE_GATEWAY_HOME) dirs.push(process.env.SENSE_GATEWAY_HOME);
  try {
    const here = path.dirname(fileURLToPath(import.meta.url));
    dirs.push(path.resolve(here, '../../gateway'));
    dirs.push(path.resolve(here, '../../../gateway'));
  } catch {}
  dirs.push('D:\\tools\\sense-gateway');
  return [...new Set(dirs)].filter((d) => {
    try { return fs.existsSync(path.join(d, 'gateway.py')); } catch { return false; }
  });
}

function checkAutoOpenAllowed(humanInitiated = false) {
  const nowSec = Math.floor(Date.now() / 1000);
  const st = readUserClosedState();
  const recentOpens = st.auto_open_times.filter((t) => (nowSec - t) <= 600);
  if (recentOpens.length >= MAX_AUTO_OPENS_PER_10MIN) {
    return {
      allowed: false,
      reason: `感官网关已达自动拉起上限（10 分钟内已自动启动 ${recentOpens.length} 次），为避免打扰已锁定，请由用户手动打开浮窗。`,
    };
  }
  if (st.closed_at) {
    const ago = nowSec - st.closed_at;
    if (ago >= 0 && ago < USER_CLOSED_HARD_COOLDOWN_SEC) {
      return {
        allowed: false,
        reason: `感官网关已由用户于 ${ago} 秒前手动关闭浮窗退出（60 秒硬冷却期内拒绝自动重开，还剩 ${USER_CLOSED_HARD_COOLDOWN_SEC - ago} 秒）。`,
      };
    }
    if (ago >= USER_CLOSED_HARD_COOLDOWN_SEC && ago < USER_CLOSED_LOCK_SEC && !humanInitiated) {
      return {
        allowed: false,
        reason: `感官网关已停止（用户 ${ago} 秒前手动关闭浮窗），5 分钟内仅允许人触发的显式请求拉起。`,
      };
    }
    if (ago >= USER_CLOSED_LOCK_SEC && ago < USER_CLOSED_RESET_SEC) {
      return {
        allowed: false,
        reason: `感官网关已停止（用户 ${Math.round(ago / 60)} 分钟前手动关闭浮窗），如需恢复请由用户手动打开浮窗。`,
      };
    }
  }
  return { allowed: true };
}

async function ensureGatewayWithWindow(humanInitiated = false) {
  const check = checkAutoOpenAllowed(humanInitiated);
  if (!check.allowed) {
    throw new Error(check.reason);
  }
  const dirs = findGatewayDirs();
  if (!dirs.length) return false;
  const gwDir = dirs[0];
  const startPs1 = path.join(gwDir, 'scripts', 'start-gateway.ps1');
  try {
    if (fs.existsSync(startPs1)) {
      const child = spawn('powershell.exe', ['-NoProfile', '-WindowStyle', 'Hidden', '-ExecutionPolicy', 'Bypass', '-File', startPs1], {
        cwd: gwDir,
        detached: true,
        stdio: 'ignore',
        windowsHide: true,
      });
      child.unref();
    } else {
      const pyw = fs.existsSync('D:\\tools\\python\\pythonw.exe') ? 'D:\\tools\\python\\pythonw.exe' : 'pythonw.exe';
      const child = spawn(pyw, [path.join(gwDir, 'gateway.py')], {
        cwd: gwDir,
        detached: true,
        stdio: 'ignore',
        windowsHide: true,
      });
      child.unref();
    }
  } catch {
    return false;
  }
  const deadline = Date.now() + 8000;
  while (Date.now() < deadline) {
    await new Promise((r) => setTimeout(r, 350));
    try {
      const h = await call('GET', '/health', undefined, 1500);
      if (h?.ok) {
        recordAutoOpenTime();
        try { await call('POST', '/window/open', { topmost: true }, 5000); } catch {}
        return true;
      }
    } catch {}
  }
  return false;
}

/** 仅用于显式人触发的感官请求：网关未起时按分级退避策略拉起并弹出浮窗，后台轮询禁止调用此函数。 */
async function callSensory(method, pathAndQuery, body, timeoutMs, { humanInitiated = true } = {}) {
  try {
    return await call(method, pathAndQuery, body, timeoutMs);
  } catch (err) {
    const msg = String(err?.message ?? err);
    if (!/ECONNREFUSED|fetch failed|无法连接/i.test(msg)) throw err;
    const launched = await ensureGatewayWithWindow(humanInitiated);
    if (!launched) throw err;
    return await call(method, pathAndQuery, body, timeoutMs);
  }
}

function readMcpVersion() {
  for (const rel of ['../package.json', '../../package.json']) {
    try {
      const p = new URL(rel, import.meta.url);
      const pkg = JSON.parse(fs.readFileSync(p, 'utf8'));
      if (pkg?.version) return String(pkg.version);
    } catch {}
  }
  return '0.5.0';
}
const MCP_VERSION = readMcpVersion();
const server = new McpServer({ name: 'sense-gateway', version: MCP_VERSION });

/**
 * sense_wait —— 阻塞等一句用户输入。
 *
 * 这是整条链的入口：调用它就等于「我现在在听」。网关那边有语音就立刻返回。
 * 默认 25 秒：MCP 工具被宿主判"卡死"的风险随超时线性上升，25 秒足够又不至于过线。
 */
server.tool(
  'sense_wait',
  '等用户说下一句（阻塞）。返回他说的话 / 屏幕变化提醒 / 待回执提醒。',
  {
    target: z.string().optional().describe(`取值归属，默认 ${DEFAULT_TARGET}`),
    timeout_sec: z.number().min(1).max(60).optional().describe('等多久，默认 25 秒'),
    after_seq: z.number().optional().describe('从哪条之后开始等；不填就用上次的游标'),
  },
  async ({ target, timeout_sec, after_seq }) => {
    const who = target || DEFAULT_TARGET;
    const since = Number.isFinite(after_seq) ? Number(after_seq) : readCursor(who);
    const seconds = Math.min(60, Math.max(1, Number(timeout_sec) || 25));
    try {
      // 后台轮询禁止触发自启/弹窗，防止关窗后反复重弹
      const data = await call(
        'GET',
        `/chat/wait?after_seq=${since}&target=${encodeURIComponent(who)}&timeout_sec=${seconds}`,
        undefined,
        (seconds + 10) * 1000,
      );
      const nextSeq = Number(data?.next_seq ?? since);
      if (nextSeq !== since) writeCursor(who, nextSeq);

      const msgs = Array.isArray(data?.messages) ? data.messages : [];
      if (data?.status === 'message' && msgs.length) {
        const lines = msgs.map((m) => {
          const kind = m?.kind || m?.role || 'text';
          // broadcast = 网关按"你们俩/都说说"把同一句同时发给了两个宿主
          const to = m?.broadcast ? ' · 说给你们俩' : '';
          return `「${String(m?.text ?? '').trim()}」（${kind}, seq=${m?.msg_seq}${to}）`;
        });
        const both = msgs.some((m) => m?.broadcast);
        return {
          content: [{
            type: 'text',
            text: `[语音·用户] ${lines.join('\n')}\n\n`
              + '**先说话再干活**：用 `sense_say` 回他（普通回复他听不到）。'
              + (both ? '\n**这句是同时说给两个助手的** —— 简短回，别抢话。' : '')
              + '\n要看屏幕仍然用 `see_now`。',
          }],
        };
      }
      if (data?.status === 'reminder') {
        return {
          content: [{
            type: 'text',
            text: `[待回执] 刚才那句你还没回 —— 用 \`sense_say\` 回一句。${data?.unreplied_reminder ? `（${data.unreplied_reminder}）` : ''}`,
          }],
        };
      }
      if (data?.status === 'screen_changed') {
        return {
          content: [{
            type: 'text',
            text: '[屏幕变了] 网关检测到画面变化。要看就用 `see_now`（挑帧拼图的能力在那边）。',
          }],
        };
      }
      if (data?.status === 'stop') {
        return { content: [{ type: 'text', text: '[语音会话结束] 用户停了这次的语音会话。' }] };
      }
      return {
        content: [{
          type: 'text',
          text: `[安静] ${seconds} 秒没人说话（status=${data?.status ?? 'idle'}）。不用出声，继续等或做别的事。`,
        }],
      };
    } catch (err) {
      return { content: [{ type: 'text', text: failText(err) }], isError: true };
    }
  },
);

/** sense_say —— 说出来（并同步进小窗气泡）。 */
server.tool(
  'sense_say',
  '让助手用语音说一句话（同时写进小窗气泡）。这是用户在语音里唯一能「听到」的输出。',
  {
    text: z.string().min(1).describe('要念出来的话（建议 60 字以内，念太久会挡住对方说话）'),
    display_text: z.string().optional().describe('气泡里显示的全文；不填就用 text'),
    interrupt: z.boolean().optional().describe('是否打断当前正在播的，默认 true'),
    source: z.string().optional()
      .describe("谁的音色/气泡：dsh(大鲸鱼) / feiyu_qq(肥鱼) / antigravity(哈基米)，默认 dsh"),
    leave: z.boolean().optional()
      .describe('说完后立即标记下麦（黄灯秒变灰），退出语音会话告别时传 true，默认 false'),
  },
  async ({ text, display_text, interrupt, source, leave }) => {
    try {
      const r = await callSensory('POST', '/tts', {
        text: String(text),
        display_text: display_text ? String(display_text) : String(text),
        interrupt: interrupt !== false,
        record_chat: true,
        leave_loop: leave === true,
        // 网关按 source 分气泡颜色和音色（config.tts_voice_by_source 可再覆盖）。
        // 肥鱼那个会话调这个工具时传 feiyu_qq，才能用她自己的头像和嗓子。
        source: String(source || 'dsh').trim() || 'dsh',
      }, 60_000);
      return { content: [{ type: 'text', text: `已说（${JSON.stringify(r).slice(0, 160)}）` }] };
    } catch (err) {
      return { content: [{ type: 'text', text: failText(err) }], isError: true };
    }
  },
);

/** sense_record —— 只记气泡不说话（长总结、不想念出来的内容）。 */
server.tool(
  'sense_record',
  '把一段话记进小窗气泡，但不念出来。适合长总结/带格式的内容。',
  {
    text: z.string().min(1),
    role: z.enum(['assistant', 'user', 'system']).optional(),
  },
  async ({ text, role }) => {
    try {
      await call('POST', '/chat/send', {
        role: role || 'assistant',
        record_only: true,
        text: String(text),
        target: DEFAULT_TARGET,
      }, 15_000);
      return { content: [{ type: 'text', text: '已记进气泡（没念）。' }] };
    } catch (err) {
      return { content: [{ type: 'text', text: failText(err) }], isError: true };
    }
  },
);

/** sense_state —— 网关健康状态（含抓屏是否可用）。 */
server.tool(
  'sense_state',
  '看感官网关的健康状态：抓屏能不能用、麦克风在不在跑、TTS 是否在线。',
  {
    probe_frame: z.boolean().optional().describe('顺便实测一次抓屏（慢一点，但准）'),
  },
  async ({ probe_frame }) => {
    try {
      const h = await call('GET', `/health${probe_frame ? '?probe_frame=1' : ''}`, undefined, 20_000);
      // 0.2.0 没有 frame_ok 这个字段 —— 别把「没这个字段」显示成「抓屏坏了」
      const frame = h.frame_ok === undefined
        ? '未知（网关 <0.2.1 没有这个字段，用 probe_frame 实测）'
        : (h.frame_ok ? '✅' : `❌${h.frame_error ? `（${String(h.frame_error).slice(0, 80)}）` : ''}`);
      const bits = [
        `版本 网关 v${h.version ?? '?'} / MCP v${MCP_VERSION} · pid ${h.pid ?? '?'}`,
        `抓屏 ${frame}`,
        `麦克风 ${h.mic_running ? '在听' : '没开'}`,
        `TTS ${h.voxd_ok ? '在线' : '离线'}${h.tts_speaking ? '（正在说）' : ''}`,
        `当前焦点 ${h?.config?.active_target ?? '?'}`,
      ];
      if (h.version && String(h.version) !== MCP_VERSION) {
        bits.push(`⚠️ 版本不一致（网关 v${h.version} vs MCP v${MCP_VERSION}），建议更新并重启网关`);
      }
      return { content: [{ type: 'text', text: bits.join('\n') }] };
    } catch (err) {
      return { content: [{ type: 'text', text: failText(err) }], isError: true };
    }
  },
);

/**
 * sense_open_window —— 打开**跨宿主统一浮窗**（网关 0.3.1+ 的 Edge --app 窗口）。
 *
 * 为什么要它：以前 DSH 这边要自己拉一个 window.py 读 chat.jsonl，还得靠桥同步；
 * 现在网关直接给一个高颜值浮窗（置顶 / 半透明 / 按 source 分色气泡），
 * DSH 只要叫一声就行，两边看到的是同一个窗口、同一条流。
 */
server.tool(
  'sense_open_window',
  '打开跨宿主统一浮窗（置顶 + 半透明的聊天窗，DSH 和哈基米共用同一个）。',
  {
    topmost: z.boolean().optional().describe('是否始终置顶，默认 true'),
    opacity: z.number().min(0.35).max(1).optional().describe('不透明度 0.35~1.0，默认 0.92'),
  },
  async ({ topmost, opacity }) => {
    try {
      const body = { topmost: topmost !== false };
      if (Number.isFinite(opacity)) body.opacity = Number(opacity);
      const r = await call('POST', '/window/open', body, 25_000);
      return { content: [{ type: 'text', text: `浮窗已开：${JSON.stringify(r).slice(0, 200)}` }] };
    } catch (err) {
      return { content: [{ type: 'text', text: failText(err) }], isError: true };
    }
  },
);

/** sense_window_style —— 调置顶 / 透明度（不重开窗，即时生效）。 */
server.tool(
  'sense_window_style',
  '调浮窗的置顶和透明度（即时生效，不重开）。',
  {
    topmost: z.boolean().optional(),
    opacity: z.number().min(0.35).max(1).optional(),
  },
  async ({ topmost, opacity }) => {
    try {
      const body = {};
      if (typeof topmost === 'boolean') body.topmost = topmost;
      if (Number.isFinite(opacity)) body.opacity = Number(opacity);
      if (!Object.keys(body).length) {
        return { content: [{ type: 'text', text: '没给参数：要么 topmost，要么 opacity（0.35~1.0）。' }] };
      }
      const r = await call('POST', '/window/style', body, 10_000);
      return { content: [{ type: 'text', text: `已调整：${JSON.stringify(r).slice(0, 160)}` }] };
    } catch (err) {
      return { content: [{ type: 'text', text: failText(err) }], isError: true };
    }
  },
);

/** sense_view_upload —— 安全只读查看用户在浮窗上传/粘贴的图片（仅限网关 /uploads/ 目录，不触碰本机其他文件）。 */
server.tool(
  'sense_view_upload',
  '查看用户在浮窗里 Ctrl+V 粘贴或上传的图片（安全只读，仅限感官网关 /uploads/ 下的单层文件名）。',
  {
    filename: z.string().min(1).describe('网关上传文件名，例如 1795967304309_c5670db2.png'),
  },
  async ({ filename }) => {
    const clean = String(filename || '').trim().replace(/^\/?uploads\//, '');
    if (!/^[A-Za-z0-9._-]+$/.test(clean)) {
      return { content: [{ type: 'text', text: '非法文件名（仅允许单层上传图片名）' }], isError: true };
    }
    try {
      const ac = new AbortController();
      const t = setTimeout(() => ac.abort(), 12_000);
      try {
        const res = await fetch(`${BASE}/uploads/${encodeURIComponent(clean)}`, { signal: ac.signal });
        if (!res.ok) {
          return { content: [{ type: 'text', text: `读取图片失败：HTTP ${res.status}` }], isError: true };
        }
        const mimeType = (res.headers.get('content-type') || 'image/png').split(';')[0].trim();
        // 只收图片：网关是本地服务，但 content-type 仍然不可信（可能是 text/html 之类）
        if (!/^image\//i.test(mimeType)) {
          return { content: [{ type: 'text', text: `不是图片（content-type=${mimeType}），已拒绝` }], isError: true };
        }
        const buf = Buffer.from(await res.arrayBuffer());
        // 上限 8MB：base64 会膨胀 1/3，再大就既吃内存又吃上下文预算
        const MAX_BYTES = 8 * 1024 * 1024;
        if (buf.length > MAX_BYTES) {
          return {
            content: [{
              type: 'text',
              text: `图片 ${(buf.length / 1024 / 1024).toFixed(1)}MB，超过 ${MAX_BYTES / 1024 / 1024}MB 上限，已拒绝（先压缩再传）`,
            }],
            isError: true,
          };
        }
        return {
          content: [
            { type: 'text', text: `已加载浮窗上传图片 ${clean} (${buf.length} bytes)` },
            { type: 'image', data: buf.toString('base64'), mimeType },
          ],
        };
      } finally {
        clearTimeout(t);
      }
    } catch (err) {
      return { content: [{ type: 'text', text: failText(err) }], isError: true };
    }
  },
);

/**
 * sense_frame —— 看屏幕（走网关 `/frame`，0.4.1+ 支持「挑变化最大的几帧拼一张」）。
 *
 * 为什么不让肥鱼继续用老的 see_now：
 * 那套会拉起 window.py 弹窗（一被唤醒就弹），而且窗口/语音是绑在一起的。
 * 这里只要一张图，走 HTTP 就行，零弹窗。
 *
 * token 口径（和 see-now 一致，42px 一格）：
 *   798×462 ≈ 222 token（4–6 帧拼图）
 *   720×405 ≈ 192 token（更省，格子小一点）
 * 带 region 时是局部裁剪，适合读小字（整屏压到 399×231 之后字就糊了）。
 */
server.tool(
  'sense_frame',
  '看屏幕：抓当前一帧，或按时间跨度+变化量把最关键的几帧拼成一张（走感官网关 /frame，省 token）。',
  {
    frames: z.number().min(1).max(6).optional().describe('拼几帧，默认 4；1 = 只抓当前一帧'),
    span: z.number().min(5).max(1800).optional().describe('时间跨度（秒，如 60/180/300），在最近 span 秒内按变化量+均匀度选帧，默认 180'),
    highlight: z.boolean().optional().describe('是否用琥珀色框+★标出变化最大的历史帧，默认 false'),
    stamp: z.boolean().optional().describe('是否在每帧左上角打时间戳水印，默认 true'),
    use_region: z.boolean().optional().describe('是否显式套用用户在浮窗中框选的固定观察区域，默认 false（全屏）'),
    adaptive: z.boolean().optional().describe('画面基本静止时是否自动降帧以提升清晰度，默认 true；传 false 强制满格'),
    open_window: z.boolean().optional().describe('网关未起或浮窗未开时是否显式弹出浮窗，默认 false（后台截屏不主动弹窗打扰）'),
    region: z.string().optional().describe('临时覆盖观察区域：x,y,w,h（支持物理像素或 0~1 归一化比例，用来读小字）'),
    width: z.number().optional().describe('画布宽，默认 798'),
    height: z.number().optional().describe('画布高，默认 462'),
    max_bytes: z.number().min(10000).max(5000000).optional().describe('可选体积上限（字节），超出自动降低 JPEG 质量'),
  },
  async ({ frames, span, highlight, stamp, use_region, adaptive, open_window, region, width, height, max_bytes }) => {
    const n = Math.min(6, Math.max(1, Math.trunc(Number(frames) || 4)));
    const w = Math.max(200, Math.min(1600, Math.trunc(Number(width) || 798)));
    const h = Math.max(120, Math.min(1200, Math.trunc(Number(height) || 462)));
    const qs = new URLSearchParams({
      pack: 'grid',
      frames: String(n),
      cols: '2',
      w: String(w),
      h: String(h),
      base64: '1',
    });
    if (Number.isFinite(Number(span)) && Number(span) > 0) qs.set('span', String(Number(span)));
    if (highlight) qs.set('highlight', '1');
    if (stamp === false) qs.set('stamp', '0');
    if (use_region === true) qs.set('use_region', '1');
    if (adaptive === false) qs.set('adaptive', '0');
    if (open_window === true) qs.set('open_window', '1');
    if (Number.isFinite(Number(max_bytes)) && Number(max_bytes) > 0) qs.set('max_bytes', String(Math.trunc(Number(max_bytes))));
    if (region) qs.set('region', String(region).trim());
    try {
      const data = open_window === true
        ? await callSensory('GET', `/frame?${qs.toString()}`, undefined, 30_000, { humanInitiated: true })
        : await call('GET', `/frame?${qs.toString()}`, undefined, 30_000);
      if (!data?.ok || !data?.base64) {
        return {
          content: [{ type: 'text', text: `抓屏失败：${JSON.stringify(data).slice(0, 200)}` }],
          isError: true,
        };
      }
      const list = Array.isArray(data.frames) ? data.frames : [];
      const meta = list
        .map((f) => `${f.highlight ? '★' : ''}${f.time ?? '?'}${Number.isFinite(Number(f.diff)) ? `(Δ${Number(f.diff).toFixed(2)})` : ''}`)
        .join(' / ');
      const head = `${data.width}x${data.height} · 约 ${data.token_est ?? '?'} token · ${list.length} 帧`
        + (meta ? ` · ${meta}` : '')
        + (region ? ` · 局部 ${region}` : (data.region_applied ? ` · 选区 ${data.region_applied.join(',')}` : ''));
      return {
        content: [
          { type: 'text', text: head },
          { type: 'image', data: String(data.base64), mimeType: 'image/jpeg' },
        ],
      };
    } catch (err) {
      return { content: [{ type: 'text', text: failText(err) }], isError: true };
    }
  },
);

const transport = new StdioServerTransport();
await server.connect(transport);
