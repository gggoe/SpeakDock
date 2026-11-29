#!/usr/bin/env node
/**
 * sense-mcp.mjs — 零依赖通用标准 MCP 接入壳（适配 Claude Code / Cursor / Codex / Windsurf / DSH / 任意 MCP Agent）
 *
 * 启动时自动向本机 Sense Gateway (127.0.0.1:8780) 注册自身宿主身份，浮窗立刻长出对应头像与在麦绿灯。
 *
 * 环境变量：
 *   SENSE_GATEWAY_URL   默认 http://127.0.0.1:8780
 *   SENSE_HOST_ID       必填/默认 agent（如 claude / cursor / codex / dsh）
 *   SENSE_HOST_NAME     浮窗按钮名（如 Claude / Cursor）
 *   SENSE_HOST_ICON     头像 Emoji（如 🧡 / ⚡ / 🐳）
 *   SENSE_HOST_COLOR    主题色（如 #f97316）
 *   SENSE_HOST_ALIASES  句首呼唤别名，逗号分隔（如 claude,克劳德）
 *   SENSE_HOST_VOICE    可选专属 TTS 音色名
 */
import readline from 'node:readline';

const GATEWAY_URL = (process.env.SENSE_GATEWAY_URL || 'http://127.0.0.1:8780').replace(/\/$/, '');
const HOST_ID = (process.env.SENSE_HOST_ID || 'agent').trim().toLowerCase();
const HOST_NAME = (process.env.SENSE_HOST_NAME || HOST_ID).trim();
const HOST_ICON = (process.env.SENSE_HOST_ICON || '🤖').trim();
const HOST_COLOR = (process.env.SENSE_HOST_COLOR || '#34d399').trim();
const HOST_ALIASES = (process.env.SENSE_HOST_ALIASES || `${HOST_ID},${HOST_NAME}`)
  .split(/[,，|]/)
  .map((s) => s.trim())
  .filter(Boolean);
const HOST_VOICE = (process.env.SENSE_HOST_VOICE || '').trim();
const CLIENT_ID = `${HOST_ID}-${process.pid}-${Math.random().toString(36).slice(2, 8)}`;

let lastSeq = null;
let idleSec = 0;
const AUTO_SLEEP_SEC = 180;

async function gw(path, body, timeoutMs = 15000) {
  const opt = body !== undefined
    ? { method: 'POST', headers: { 'Content-Type': 'application/json; charset=utf-8' }, body: JSON.stringify(body) }
    : { method: 'GET' };
  const res = await fetch(`${GATEWAY_URL}${path}`, { ...opt, signal: AbortSignal.timeout(timeoutMs) });
  const data = await res.json();
  if (!res.ok) throw new Error(data?.error || `HTTP ${res.status}`);
  return data;
}

async function registerSelf() {
  try {
    await gw('/hosts/register', {
      id: HOST_ID,
      name: HOST_NAME,
      display_name: HOST_NAME,
      icon: HOST_ICON,
      color: HOST_COLOR,
      aliases: HOST_ALIASES,
      voice: HOST_VOICE || undefined,
    }, 3000);
  } catch {
    // Gateway may start later; will retry on first tool call
  }
}

const TOOLS = [
  {
    name: 'sense_wait',
    description: `Block and wait for user voice or floating-window text routed to ${HOST_ID} (single-turn loop, zero main-chat spam).`,
    inputSchema: {
      type: 'object',
      properties: {
        timeout_sec: { type: 'integer', minimum: 5, maximum: 90, default: 40 },
        attach_screen: { type: 'boolean', default: false },
      },
    },
  },
  {
    name: 'sense_say',
    description: 'Speak concise reply aloud (interruptible via headset mic) and mirror full text bubble to floating window.',
    inputSchema: {
      type: 'object',
      required: ['text'],
      properties: {
        text: { type: 'string', description: 'Concise spoken text (15-60 chars)' },
        display_text: { type: 'string', description: 'Optional fuller bubble text (up to 600 chars)' },
      },
    },
  },
  {
    name: 'sense_grab_screen',
    description: 'Capture current screen JPEG via local Sense Gateway.',
    inputSchema: {
      type: 'object',
      properties: {
        width: { type: 'integer', default: 1280 },
      },
    },
  },
  {
    name: 'sense_open_window',
    description: 'Open the shared translucent always-on-top Sense Companion floating window.',
    inputSchema: {
      type: 'object',
      properties: {
        topmost: { type: 'boolean', default: true },
        opacity: { type: 'number', default: 0.92 },
      },
    },
  },
  {
    name: 'sense_status',
    description: 'Check Sense Gateway health, online hosts, and mic/frame status.',
    inputSchema: { type: 'object', properties: {} },
  },
];

async function handleTool(name, args = {}) {
  await registerSelf();
  if (name === 'sense_status') {
    const h = await gw('/health');
    return { content: [{ type: 'text', text: JSON.stringify(h, null, 2) }] };
  }
  if (name === 'sense_open_window') {
    const r = await gw('/window/open', { topmost: args.topmost ?? true, opacity: args.opacity ?? 0.92 });
    return { content: [{ type: 'text', text: JSON.stringify(r) }] };
  }
  if (name === 'sense_grab_screen') {
    const r = await gw(`/frame?width=${Number(args.width || 1280)}&quality=75&base64=1`);
    const content = [{ type: 'text', text: `Screen ${r.width}x${r.height} -> ${r.path}` }];
    if (r.base64) content.push({ type: 'image', data: r.base64, mimeType: 'image/jpeg' });
    return { content };
  }
  if (name === 'sense_say') {
    const payload = {
      text: args.text,
      display_text: args.display_text || args.text,
      source: HOST_ID,
      interrupt: true,
      record_chat: true,
    };
    if (lastSeq !== null) payload.after_seq = lastSeq;
    const r = await gw('/tts', payload, 20000);
    const pending = Array.isArray(r.pending_user_messages) ? r.pending_user_messages : [];
    const note = pending.length
      ? `\n[未读语音提醒] 刚收到 ${pending.length} 条未读消息：${pending.map((m) => m.text).join(' / ')}`
      : '';
    return { content: [{ type: 'text', text: `已播报 (${r.duration_ms}ms): ${r.spoken_text}${note}` }] };
  }
  if (name === 'sense_wait') {
    const timeout = Math.max(5, Math.min(90, Number(args.timeout_sec || 40)));
    if (lastSeq === null) {
      const h = await gw('/health');
      lastSeq = Number(h.last_msg_seq || 0);
    }
    const qs = new URLSearchParams({
      after_seq: String(lastSeq),
      target: HOST_ID,
      timeout_sec: String(timeout),
      client_id: CLIENT_ID,
    });
    const r = await gw(`/chat/wait?${qs.toString()}`, undefined, (timeout + 10) * 1000);
    if (r.status === 'replaced') {
      idleSec = 0;
      return { content: [{ type: 'text', text: '[已被新会话接管] 本旧会话已自动下麦，请静默结束循环。' }] };
    }
    if (r.status === 'stop') {
      idleSec = 0;
      return { content: [{ type: 'text', text: '[语音会话已结束] 请结束本轮循环。' }] };
    }
    if (r.status === 'idle') {
      idleSec += timeout;
      if (idleSec >= AUTO_SLEEP_SEC) {
        idleSec = 0;
        return { content: [{ type: 'text', text: '[静默自动休眠] 超过 3 分钟无输入，请静默退出循环。' }] };
      }
      return { content: [{ type: 'text', text: `[静默超时 ${timeout}s] 保持安静，直接再次调用 sense_wait。` }] };
    }
    idleSec = 0;
    if (r.status === 'message') {
      lastSeq = Number(r.next_seq ?? lastSeq);
      const txt = (r.messages || []).map((m) => `[#${m.msg_seq}] ${m.text}`).join('\n');
      const content = [{ type: 'text', text: `${txt}\n\n请先调用 sense_say 回复，再继续调用 sense_wait。` }];
      if (args.attach_screen) {
        try {
          const f = await gw('/frame?width=1280&quality=72&base64=1', undefined, 6000);
          if (f.base64) content.push({ type: 'image', data: f.base64, mimeType: 'image/jpeg' });
        } catch {}
      }
      return { content };
    }
    return { content: [{ type: 'text', text: JSON.stringify(r) }] };
  }
  throw new Error(`Unknown tool: ${name}`);
}

function reply(id, result) {
  process.stdout.write(JSON.stringify({ jsonrpc: '2.0', id, result }) + '\n');
}
function replyErr(id, code, message) {
  process.stdout.write(JSON.stringify({ jsonrpc: '2.0', id, error: { code, message } }) + '\n');
}

void registerSelf();

const rl = readline.createInterface({ input: process.stdin });
rl.on('line', async (line) => {
  if (!line.trim()) return;
  let req;
  try { req = JSON.parse(line); } catch { return; }
  const { id, method, params } = req;
  if (id === undefined) return; // notification
  try {
    if (method === 'initialize') {
      reply(id, {
        protocolVersion: params?.protocolVersion || '2024-11-05',
        capabilities: { tools: {} },
        serverInfo: { name: `sense-mcp-${HOST_ID}`, version: '0.4.0' },
      });
    } else if (method === 'tools/list') {
      reply(id, { tools: TOOLS });
    } else if (method === 'tools/call') {
      const result = await handleTool(params?.name, params?.arguments || {});
      reply(id, result);
    } else if (method === 'ping') {
      reply(id, {});
    } else {
      replyErr(id, -32601, `Method not found: ${method}`);
    }
  } catch (e) {
    if (method === 'tools/call') {
      reply(id, { isError: true, content: [{ type: 'text', text: String(e?.message || e) }] });
    } else {
      replyErr(id, -32603, String(e?.message || e));
    }
  }
});
