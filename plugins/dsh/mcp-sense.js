// DSH 侧的「感官网关」客户端（stdio MCP server）。
//
// 目的：让 DSH 里的助手能用**共用的**那套语音能力（麦克风 / 说话 / 打断），
// 而不是各自维护一份。能力本体在本地 gateway（127.0.0.1:8780），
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

import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js';
import { StdioServerTransport } from '@modelcontextprotocol/sdk/server/stdio.js';
import { z } from 'zod';

const BASE = (process.env.SENSE_GATEWAY_URL || 'http://127.0.0.1:8780').replace(/\/+$/, '');
const DEFAULT_TARGET = process.env.SENSE_TARGET || 'dsh';

/** 游标：记住 `/chat/wait` 已经消费到哪个 msg_seq，免得每次都靠我传参。 */
const CURSOR_FILE = process.env.SENSE_CURSOR_FILE
  || path.join(os.homedir(), '.live-voice-mcp', 'sense-cursor.json');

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

/** 统一的失败话术：网关没起是**最常见**的情况，别让它看起来像模型出错。 */
function failText(err) {
  const msg = String(err?.message ?? err);
  if (/ECONNREFUSED|fetch failed|无法连接/i.test(msg)) {
    return `感官网关没在跑（${BASE}）。启动：双击 D:\\tools\\sense-gateway\\启动感官网关.cmd，或跑 start-gateway.ps1。`;
  }
  return `感官网关调用失败：${msg}`;
}

const server = new McpServer({ name: 'sense-gateway', version: '0.1.0' });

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
  },
  async ({ text, display_text, interrupt }) => {
    try {
      const r = await call('POST', '/tts', {
        text: String(text),
        display_text: display_text ? String(display_text) : String(text),
        interrupt: interrupt !== false,
        record_chat: true,
        source: 'dsh',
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
        `版本 ${h.version ?? '?'} · pid ${h.pid ?? '?'}`,
        `抓屏 ${frame}`,
        `麦克风 ${h.mic_running ? '在听' : '没开'}`,
        `TTS ${h.voxd_ok ? '在线' : '离线'}${h.tts_speaking ? '（正在说）' : ''}`,
        `当前焦点 ${h?.config?.active_target ?? '?'}`,
      ];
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

const transport = new StdioServerTransport();
await server.connect(transport);
