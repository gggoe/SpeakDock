#!/usr/bin/env node
import { spawn } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js';
import { StdioServerTransport } from '@modelcontextprotocol/sdk/server/stdio.js';
import {
  RESOURCE_MIME_TYPE,
  registerAppResource,
  registerAppTool,
} from '@modelcontextprotocol/ext-apps/server';
import { z } from 'zod';

const __dirname = dirname(fileURLToPath(import.meta.url));
const GATEWAY_URL = (process.env.SENSE_GATEWAY_URL || 'http://127.0.0.1:8780').replace(/\/$/, '');
const START_SCRIPT = process.env.SENSE_GATEWAY_START_SCRIPT || join(__dirname, '..', '..', '..', 'gateway', 'scripts', 'start-gateway.ps1');
const APP_URI = 'ui://sense-companion/panel.html';
const HTML_PATH = process.env.SENSE_COMPANION_HTML || join(__dirname, 'ui', 'panel.html');

// Strictly advancing cursor to guarantee zero duplicate delivery (DSH §12.3 #2)
let lastConsumedMsgSeq = null;
let uiAttachScreenPref = false; // 默认不自动附带截屏（省额度），需在侧边栏手动开启
let consecutiveIdleSec = 0;
const AUTO_SLEEP_IDLE_SEC = 180;
const CLIENT_ID = `antigravity-${process.pid}-${Math.random().toString(36).slice(2, 8)}`;

async function gwFetch(path, options = {}, timeoutMs = 15000) {
  const res = await fetch(`${GATEWAY_URL}${path}`, {
    ...options,
    headers: {
      'Content-Type': 'application/json; charset=utf-8',
      ...(options.headers || {}),
    },
    signal: AbortSignal.timeout(timeoutMs),
  });
  const text = await res.text();
  let data;
  try {
    data = JSON.parse(text);
  } catch {
    data = { ok: res.ok, raw: text };
  }
  if (!res.ok) {
    throw new Error(data?.error || `Gateway HTTP ${res.status}`);
  }
  return data;
}

async function ensureGateway() {
  try {
    const h = await gwFetch('/health', { method: 'GET' }, 1500);
    if (h?.ok) return { ok: true, alreadyRunning: true, health: h };
  } catch {
    // Launch detached gateway
  }

  await new Promise((resolve, reject) => {
    const child = spawn(
      'powershell.exe',
      ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', START_SCRIPT],
      { stdio: 'ignore', windowsHide: true }
    );
    child.on('error', reject);
    child.on('exit', (code) => {
      if (code === 0) resolve();
      else reject(new Error(`start-gateway.ps1 exited with code ${code}`));
    });
  });

  const h = await gwFetch('/health', { method: 'GET' }, 3000);
  return { ok: true, started: true, health: h };
}

async function getGatewaySnapshot(since = 0, includeDevices = false, includeChat = true) {
  try {
    const poll = await gwFetch(`/events/poll?since=${encodeURIComponent(since)}&wait_ms=0`, { method: 'GET' }, 3000);
    let devices = undefined;
    let chat = undefined;
    if (includeDevices) {
      try {
        devices = await gwFetch('/devices', { method: 'GET' }, 3000);
      } catch {
        devices = undefined;
      }
    }
    if (includeChat) {
      try {
        chat = await gwFetch('/chat/history?limit=80', { method: 'GET' }, 3000);
      } catch {
        chat = undefined;
      }
    }
    return {
      gatewayOnline: true,
      seq: poll.seq,
      events: poll.events || [],
      health: poll.health,
      devices,
      chat,
      uiAttachScreenPref,
    };
  } catch (e) {
    return {
      gatewayOnline: false,
      error: `无法连接本机感官网关 (${GATEWAY_URL}): ${e?.message || e}`,
    };
  }
}

const server = new McpServer({
  name: 'sense-companion',
  version: '0.2.0',
});

// 1. UI HTML Resource
registerAppResource(
  server,
  'Sense Companion Panel',
  APP_URI,
  {
    description: 'Standalone side-pane voice chat & real-time screen companion window.',
    mimeType: RESOURCE_MIME_TYPE,
    _meta: {
      ui: {
        prefersBorder: false,
      },
    },
  },
  async () => {
    const html = readFileSync(HTML_PATH, 'utf8');
    return {
      contents: [
        {
          uri: APP_URI,
          mimeType: RESOURCE_MIME_TYPE,
          text: html,
          _meta: {
            ui: {
              prefersBorder: false,
            },
          },
        },
      ],
    };
  }
);

// 2. Side-Pane / Global UI Entrypoint Tool
registerAppTool(
  server,
  'open_companion',
  {
    title: '语音陪看控制台',
    description:
      'Open or refresh the Sense Companion side pane — a standalone voice & screen companion chat window that does not spam the main conversation.',
    inputSchema: {},
    _meta: {
      ui: {
        resourceUri: APP_URI,
      },
      'com.google.antigravity/ui': {
        entrypoints: [
          { type: 'aux_pane', title: '语音陪看' },
        ],
      },
    },
  },
  async () => {
    const snap = await getGatewaySnapshot(0, true, true);
    const summary = snap.gatewayOnline
      ? `已打开「语音陪看」独立侧边栏。感官网关在线 (pid=${snap.health?.pid}, mic=${snap.health?.mic_running ? '开' : '关'}, loop=${snap.health?.loop_active ? '活跃' : '待机'}, voxd=${snap.health?.voxd_ok ? '就绪' : '离线'})。`
      : `已打开「语音陪看」侧边栏，但感官网关当前离线：${snap.error}`;
    return {
      content: [{ type: 'text', text: summary }],
      structuredContent: snap,
    };
  }
);

// 3. Model Tools
server.registerTool(
  'sense_status',
  {
    title: '感官网关状态',
    description: 'Check local Sense Gateway health, microphone/ASR state, voice loop state, TTS state, and audio devices.',
    inputSchema: {
      include_devices: z.boolean().optional().describe('Whether to also list all audio input/output devices'),
    },
  },
  async ({ include_devices = false }) => {
    const snap = await getGatewaySnapshot(0, include_devices, false);
    return {
      content: [{ type: 'text', text: JSON.stringify(snap, null, 2) }],
      structuredContent: snap,
    };
  }
);

server.registerTool(
  'sense_wait_input',
  {
    title: '等待侧边栏语音/文字输入',
    description:
      'Block and wait for the next user voice transcript, side-pane text message, active screen-change alert, or stop signal. Use this inside a single turn so voice dialogue stays inside the side-pane window without spamming the main chat.',
    inputSchema: {
      timeout_sec: z
        .number()
        .int()
        .min(5)
        .max(110)
        .optional()
        .describe('Seconds to wait before returning idle (default 45)'),
      attach_screen: z
        .boolean()
        .optional()
        .describe('Override whether to attach a fresh screen image when user speaks (defaults to side-pane setting)'),
      target: z.enum(['antigravity', 'dsh', 'feiyu_qq', 'all']).optional().describe('Target filter (default antigravity)'),
      reset_cursor: z.boolean().optional().describe('Reset cursor to latest gateway message before waiting'),
    },
  },
  async ({ timeout_sec = 45, attach_screen, target = 'antigravity', reset_cursor = false }) => {
    const isTransientConnErr = (err) => {
      const msg = String(err?.message || err || '');
      return /fetch failed|ECONNREFUSED|ECONNRESET|ETIMEDOUT|socket|terminated|other side closed/i.test(msg);
    };
    const waitGatewayUp = async (maxMs = 18000) => {
      const deadline = Date.now() + maxMs;
      while (Date.now() < deadline) {
        try {
          const hh = await gwFetch('/health', { method: 'GET' }, 2000);
          if (hh?.ok) return hh;
        } catch {}
        await new Promise((r) => setTimeout(r, 800));
      }
      throw new Error('网关重启后超过 18 秒未恢复');
    };

    try {
      let h;
      try {
        h = await gwFetch('/health', { method: 'GET' }, 3000);
      } catch (e) {
        if (!isTransientConnErr(e)) throw e;
        h = await waitGatewayUp(18000);
      }
      if (lastConsumedMsgSeq === null || reset_cursor) {
        // On first entry, consume only messages arriving after entering (or unread within last 8s)
        const hist = await gwFetch('/chat/history?limit=5', { method: 'GET' }, 3000);
        const now = Date.now();
        const recentUnread = (hist.messages || []).filter(
          (m) => m.role === 'user' && now - (m.ts || 0) <= 8000
        );
        if (recentUnread.length > 0 && !reset_cursor) {
          lastConsumedMsgSeq = recentUnread[0].msg_seq - 1;
        } else {
          lastConsumedMsgSeq = Number(h.last_msg_seq || 0);
        }
      }

      let res;
      for (let attempt = 0; attempt < 3; attempt++) {
        const qs = new URLSearchParams({
          after_seq: String(lastConsumedMsgSeq),
          target,
          timeout_sec: String(timeout_sec),
          client_id: CLIENT_ID,
        });
        try {
          res = await gwFetch(`/chat/wait?${qs.toString()}`, { method: 'GET' }, (timeout_sec + 10) * 1000);
          break;
        } catch (e) {
          if (!isTransientConnErr(e) || attempt >= 2) throw e;
          h = await waitGatewayUp(18000);
        }
      }

      if (res.status === 'replaced') {
        consecutiveIdleSec = 0;
        return {
          content: [
            {
              type: 'text',
              text: '[已被新会话接管] 已有另一个反重力会话开启了语音陪看，本旧会话已自动下麦。请不要播报打扰用户，直接结束本轮即可。',
            },
          ],
          structuredContent: res,
        };
      }

      if (res.status === 'stop') {
        consecutiveIdleSec = 0;
        lastConsumedMsgSeq = Number(res.next_seq ?? lastConsumedMsgSeq);
        return {
          content: [
            {
              type: 'text',
              text: '[语音会话已结束] 用户点击了「结束语音会话」。请简短告别（可不播报或极简播报一句）并结束本轮循环，不再继续调用 sense_wait_input。',
            },
          ],
          structuredContent: res,
        };
      }

      if (res.status === 'reminder') {
        consecutiveIdleSec = 0;
        return {
          content: [
            {
              type: 'text',
              text: `[待回执提醒] ${res.unreplied_reminder}`,
            },
          ],
          structuredContent: res,
        };
      }

      if (res.status === 'idle') {
        consecutiveIdleSec += timeout_sec;
        const curHealth = await gwFetch('/health', { method: 'GET' }, 2000).catch(() => h);
        const cfgSleep = curHealth?.config?.auto_sleep_sec;
        const sleepLimit = Number.isFinite(Number(cfgSleep)) ? Number(cfgSleep) : AUTO_SLEEP_IDLE_SEC;
        if ((sleepLimit > 0 && consecutiveIdleSec >= sleepLimit) || !curHealth.mic_running) {
          const reason = !curHealth.mic_running
            ? '麦克风已关闭且暂无新输入'
            : `已连续静默 ${consecutiveIdleSec} 秒（达到 ${sleepLimit} 秒防空转上限）`;
          consecutiveIdleSec = 0;
          await gwFetch('/mic/stop', { method: 'POST', body: '{}' }, 3000).catch(() => {});
          await gwFetch('/chat/stop_loop', { method: 'POST', body: JSON.stringify({ target, reason: 'auto_sleep' }) }, 3000).catch(() => {});
          return {
            content: [
              {
                type: 'text',
                text: `[静默自动休眠] ${reason}，已自动关闭麦克风并退出语音轮询以节省额度。请不要播报吵醒用户，直接结束本轮即可（需要时再点侧边栏「▶ 开始语音会话」随时续连）。`,
              },
            ],
            structuredContent: { ...res, auto_sleep: true, reason },
          };
        }
        return {
          content: [
            {
              type: 'text',
              text: `[静默超时 ${timeout_sec}s，累计静默 ${consecutiveIdleSec}/${AUTO_SLEEP_IDLE_SEC}s] 暂无新输入，麦克风仍在开启中。请保持安静（不要调 sense_speak），直接再次调用 sense_wait_input 继续等待。`,
            },
          ],
          structuredContent: { ...res, mic_running: curHealth.mic_running, consecutiveIdleSec },
        };
      }

      consecutiveIdleSec = 0;

      if (res.status === 'screen_changed') {
        const content = [
          {
            type: 'text',
            text: `[主动陪看触发] 屏幕画面变化 ${Math.round((res.screen?.diff || 0) * 100)}%。如值得提醒或点评，请用 sense_speak 简短说一句（≤45字）并附带 display_text，然后继续调用 sense_wait_input。`,
          },
        ];
        try {
          const frame = await gwFetch('/frame?width=1280&quality=72&base64=1', { method: 'GET' }, 8000);
          if (frame?.base64) {
            content.push({ type: 'image', data: frame.base64, mimeType: frame.mime_type || 'image/jpeg' });
          }
        } catch (e) {
          content.push({ type: 'text', text: `(附带抓屏失败：${e?.message || e})` });
        }
        return { content, structuredContent: res };
      }

      // status === 'message'
      lastConsumedMsgSeq = Number(res.next_seq ?? lastConsumedMsgSeq);
      const msgs = res.messages || [];
      const joined = msgs
        .map((m) => {
          const imgs = Array.isArray(m.images) ? m.images.filter((x) => x?.path) : [];
          const imgNote = imgs.length ? ` [附带${imgs.length}张图片: ${imgs.map((x) => x.path).join(', ')}]` : '';
          return `[${m.kind === 'voice' ? '语音' : '侧边栏文字'} #${m.msg_seq}] ${m.text}${imgNote}`;
        })
        .join('\n');
      const exitIntent = msgs.some((m) => /(退出语音|结束语音|关闭语音|停止陪看|退出陪看)/.test(m.text || ''));

      // 截屏默认关闭（省额度）：仅在 显式参数 / 侧边栏开关 / 浮窗设置开关 / 用户口头要求看屏 时附带
      let gwAutoAttach = false;
      try {
        const hh = await gwFetch('/health', { method: 'GET' }, 2500);
        gwAutoAttach = Boolean(hh?.config?.auto_attach_screen);
      } catch {}
      const askedToLook = msgs.some((m) =>
        /(看(一下|一眼|看)?(屏幕|画面|这个|这里|那里)|截(个|一下)?屏|帮我看|你看(一下|看)|看得到吗|看到了吗)/.test(m.text || '')
      );
      const wantScreen = attach_screen !== undefined ? attach_screen : (uiAttachScreenPref || gwAutoAttach || askedToLook);
      const lines = [joined];
      if (res.unreplied_reminder) lines.push(`[待回执提醒] ${res.unreplied_reminder}`);
      if (exitIntent) {
        lines.push('[退出意图] 用户要求退出语音会话：请先调用 sense_speak 简短道别，然后结束本轮，不再调用 sense_wait_input。');
      } else {
        lines.push(
          '[执行要求] 普通文字回复在侧边栏不可见。请先调用 sense_speak（text 写 15-60 字自然口语用于耳机朗读，display_text 写完整气泡文字≤600字），说完后再立即调用 sense_wait_input 等待下一句。'
        );
      }

      const content = [{ type: 'text', text: lines.join('\n\n') }];
      for (const m of msgs) {
        const imgs = Array.isArray(m.images) ? m.images : [];
        for (const img of imgs) {
          if (!img?.path) continue;
          try {
            const buf = readFileSync(img.path);
            content.push({
              type: 'image',
              data: buf.toString('base64'),
              mimeType: img.mime_type || 'image/png',
            });
          } catch (e) {
            content.push({ type: 'text', text: `(读取用户附带图片失败 ${img.path}：${e?.message || e})` });
          }
        }
      }
      if (wantScreen && !exitIntent) {
        try {
          const frame = await gwFetch('/frame?width=798&quality=72&base64=1', { method: 'GET' }, 6000);
          if (frame?.base64) {
            content.push({ type: 'image', data: frame.base64, mimeType: frame.mime_type || 'image/jpeg' });
          }
        } catch (e) {
          content.push({ type: 'text', text: `(当前无法自动抓屏：${e?.message || e})` });
        }
      }

      return { content, structuredContent: { ...res, exitIntent } };
    } catch (e) {
      return {
        isError: true,
        content: [{ type: 'text', text: `sense_wait_input 失败：${e?.message || e}` }],
      };
    }
  }
);

server.registerTool(
  'sense_grab_screen',
  {
    title: '看一眼屏幕',
    description:
      'Capture the user screen via local Sense Gateway. Supports token-efficient 798x462 grid contact sheet (pack="grid", ~222 tokens with timestamps & dark boost) or single frame.',
    inputSchema: {
      pack: z.enum(['single', 'grid']).optional().describe('Use "grid" for 798x462 multi-frame change-scored contact sheet (~222 tokens) or "single" (default)'),
      frames: z.number().int().min(1).max(6).optional().describe('Frame count when pack="grid" (1..6, zero black space)'),
      region: z.string().optional().describe('Optional crop region "x,y,w,h" in screen pixels for sharp text reading on ultrawide monitors'),
      strip: z.boolean().optional().describe('Legacy horizontal 3-frame strip'),
      width: z.number().int().min(320).max(1920).optional().describe('Max width for single frame (default 798 for token efficiency)'),
      quality: z.number().int().min(40).max(95).optional().describe('JPEG quality (default 75)'),
    },
  },
  async ({ pack = 'single', frames = 4, region, strip = false, width = 798, quality = 75 }) => {
    try {
      const qs = new URLSearchParams({
        pack,
        frames: String(frames),
        cols: '2',
        w: '798',
        h: '462',
        width: String(width),
        quality: String(quality),
        strip: strip ? '1' : '0',
        base64: '1',
      });
      if (region) qs.set('region', region);
      const res = await gwFetch(`/frame?${qs.toString()}`, { method: 'GET' }, 10000);
      const tokNote = res.token_est ? `，约 ${res.token_est} token` : '';
      const content = [
        {
          type: 'text',
          text: `已抓取屏幕（${pack}）：${res.width}x${res.height} (${Math.round((res.bytes || 0) / 1024)} KB${tokNote})，路径：${res.path}`,
        },
      ];
      if (res.base64) {
        content.push({
          type: 'image',
          data: res.base64,
          mimeType: res.mime_type || 'image/jpeg',
        });
      }
      return { content };
    } catch (e) {
      return {
        isError: true,
        content: [{ type: 'text', text: `抓屏失败：${e?.message || e}` }],
      };
    }
  }
);

server.registerTool(
  'sense_speak',
  {
    title: '语音播报并写入侧边栏气泡',
    description:
      'Speak a concise reply aloud through the local Sense Gateway (interruptible via headset mic) AND mirror the reply bubble into the side-pane chat window.',
    inputSchema: {
      text: z.string().min(1).describe('Concise, natural spoken text to read aloud (recommended 15-60 chars)'),
      display_text: z
        .string()
        .optional()
        .describe('Optional richer reply text (up to 600 chars) shown in the side-pane chat bubble; defaults to text'),
      character: z.string().optional().describe('Optional voxd voice character override (default age12-cloud)'),
      interrupt: z.boolean().optional().describe('Interrupt previous TTS immediately (default false so back-to-back replies queue cleanly)'),
      max_chars: z.number().int().min(0).max(500).optional().describe('Max characters to speak aloud (default 220)'),
    },
  },
  async ({ text, display_text, character, interrupt = false, max_chars }) => {
    try {
      const payload = {
        text,
        display_text: display_text || text,
        interrupt,
        clean_markdown: true,
        record_chat: true,
        source: 'antigravity',
      };
      if (lastConsumedMsgSeq !== null) payload.after_seq = lastConsumedMsgSeq;
      if (character) payload.character = character;
      if (typeof max_chars === 'number') payload.max_chars = max_chars;

      const res = await gwFetch('/tts', { method: 'POST', body: JSON.stringify(payload) }, 20000);
      const pending = Array.isArray(res.pending_user_messages) ? res.pending_user_messages : [];
      const pendingNote =
        pending.length > 0
          ? `\n[防漏话提醒] 刚刚有 ${pending.length} 句未读语音正在等待回复：${pending
              .map((m) => `(#${m.msg_seq} ${m.text})`)
              .join(' / ')}。请立即调用 sense_wait_input 接住！`
          : '';
      return {
        content: [
          {
            type: 'text',
            text: `已播报并同步气泡（约 ${res.duration_ms}ms，合成 ${res.synth_ms}ms）：${res.spoken_text}${pendingNote}`,
          },
        ],
        structuredContent: res,
      };
    } catch (e) {
      return {
        isError: true,
        content: [{ type: 'text', text: `语音播报失败：${e?.message || e}` }],
      };
    }
  }
);

server.registerTool(
  'sense_stop_speaking',
  {
    title: '立即停止播报',
    description: 'Immediately stop any currently playing TTS speech on the local Sense Gateway.',
    inputSchema: {},
  },
  async () => {
    const res = await gwFetch('/tts/stop', { method: 'POST', body: JSON.stringify({ reason: 'model' }) }, 3000);
    return {
      content: [{ type: 'text', text: res.stopped ? '已立即停止当前语音播报。' : '当前没有正在播报的语音。' }],
      structuredContent: res,
    };
  }
);

server.registerTool(
  'sense_mic_control',
  {
    title: '麦克风控制',
    description: 'Start or stop the local microphone VAD+ASR listener and optionally update active_target or barge_in.',
    inputSchema: {
      action: z.enum(['start', 'stop']).describe('start or stop microphone listening'),
      active_target: z.enum(['antigravity', 'dsh', 'feiyu_qq', 'all']).optional(),
      barge_in: z.boolean().optional(),
    },
  },
  async ({ action, active_target, barge_in }) => {
    if (active_target !== undefined || barge_in !== undefined) {
      const patch = {};
      if (active_target !== undefined) patch.active_target = active_target;
      if (barge_in !== undefined) patch.barge_in = barge_in;
      await gwFetch('/config', { method: 'POST', body: JSON.stringify(patch) }, 5000);
    }
    const res = await gwFetch(action === 'start' ? '/mic/start' : '/mic/stop', { method: 'POST', body: '{}' }, 20000);
    return {
      content: [{ type: 'text', text: JSON.stringify(res) }],
      structuredContent: res,
    };
  }
);

server.registerTool(
  'sense_watch_control',
  {
    title: '陪看监听控制',
    description: 'Start or stop the low-cost background screen ring watcher (optional active change notification).',
    inputSchema: {
      action: z.enum(['start', 'stop']),
      active_notify: z.boolean().optional().describe('Push screen_changed events when screen changes significantly'),
    },
  },
  async ({ action, active_notify }) => {
    const body = action === 'start' && active_notify !== undefined ? { active_notify } : {};
    const res = await gwFetch(
      action === 'start' ? '/watch/start' : '/watch/stop',
      { method: 'POST', body: JSON.stringify(body) },
      5000
    );
    return {
      content: [{ type: 'text', text: JSON.stringify(res) }],
      structuredContent: res,
    };
  }
);

// 4. App-Only Tools (called by side-pane MCP App UI)
registerAppTool(
  server,
  'app_poll_state',
  {
    title: 'App Poll Gateway State',
    description: 'App-only tool for polling gateway health, devices, chat history, and incremental events.',
    inputSchema: {
      since: z.number().int().min(0).optional(),
      include_devices: z.boolean().optional(),
      include_chat: z.boolean().optional(),
    },
    _meta: {
      ui: {
        visibility: ['app'],
      },
    },
  },
  async ({ since = 0, include_devices = false, include_chat = true }) => {
    const snap = await getGatewaySnapshot(since, include_devices, include_chat);
    return {
      content: [{ type: 'text', text: JSON.stringify(snap) }],
      structuredContent: snap,
    };
  }
);

registerAppTool(
  server,
  'app_control',
  {
    title: 'App Control Gateway',
    description: 'App-only control actions for the Sense Companion UI.',
    inputSchema: {
      action: z.enum([
        'ensure_gateway',
        'mic_start',
        'mic_stop',
        'tts_stop',
        'tts_speak',
        'watch_start',
        'watch_stop',
        'grab_frame',
        'update_config',
        'chat_send',
        'stop_loop',
        'chat_clear',
        'set_ui_prefs',
        'open_floating_window',
      ]),
      text: z.string().optional(),
      character: z.string().optional(),
      width: z.number().int().optional(),
      active_notify: z.boolean().optional(),
      attach_screen: z.boolean().optional(),
      config: z.record(z.any()).optional(),
    },
    _meta: {
      ui: {
        visibility: ['app'],
      },
    },
  },
  async (args) => {
    try {
      let res;
      switch (args.action) {
        case 'ensure_gateway':
          res = await ensureGateway();
          break;
        case 'mic_start':
          res = await gwFetch('/mic/start', { method: 'POST', body: '{}' }, 25000);
          break;
        case 'mic_stop':
          res = await gwFetch('/mic/stop', { method: 'POST', body: '{}' }, 5000);
          break;
        case 'tts_stop':
          res = await gwFetch('/tts/stop', { method: 'POST', body: JSON.stringify({ reason: 'ui_button' }) }, 3000);
          break;
        case 'tts_speak':
          res = await gwFetch(
            '/tts',
            {
              method: 'POST',
              body: JSON.stringify({
                text: args.text || '测试发声。',
                character: args.character,
                interrupt: true,
                record_chat: false,
                source: 'ui_test',
              }),
            },
            20000
          );
          break;
        case 'watch_start':
          res = await gwFetch(
            '/watch/start',
            { method: 'POST', body: JSON.stringify({ active_notify: args.active_notify ?? true }) },
            5000
          );
          break;
        case 'watch_stop':
          res = await gwFetch('/watch/stop', { method: 'POST', body: '{}' }, 5000);
          break;
        case 'grab_frame':
          res = await gwFetch(
            `/frame?width=${encodeURIComponent(args.width || 960)}&quality=72&base64=1`,
            { method: 'GET' },
            10000
          );
          break;
        case 'update_config':
          res = await gwFetch('/config', { method: 'POST', body: JSON.stringify(args.config || {}) }, 5000);
          break;
        case 'chat_send':
          res = await gwFetch(
            '/chat/send',
            { method: 'POST', body: JSON.stringify({ role: 'user', kind: 'text', text: args.text || '' }) },
            5000
          );
          break;
        case 'stop_loop':
          res = await gwFetch('/chat/stop_loop', { method: 'POST', body: JSON.stringify({ reason: 'ui_stop' }) }, 3000);
          break;
        case 'chat_clear':
          res = await gwFetch('/chat/clear', { method: 'POST', body: '{}' }, 3000);
          break;
        case 'set_ui_prefs':
          if (typeof args.attach_screen === 'boolean') uiAttachScreenPref = args.attach_screen;
          res = { ok: true, uiAttachScreenPref };
          break;
        case 'open_floating_window':
          res = await gwFetch(
            '/window/open',
            { method: 'POST', body: JSON.stringify({ width: 400, height: 720, topmost: true, opacity: 0.92 }) },
            6000
          );
          break;
      }
      return {
        content: [{ type: 'text', text: JSON.stringify(res) }],
        structuredContent: res,
      };
    } catch (e) {
      const errObj = { ok: false, error: e?.message || String(e) };
      return {
        isError: true,
        content: [{ type: 'text', text: JSON.stringify(errObj) }],
        structuredContent: errObj,
      };
    }
  }
);

async function main() {
  const transport = new StdioServerTransport();
  await server.connect(transport);
}

main().catch((err) => {
  console.error('[sense-companion] fatal error:', err);
  process.exit(1);
});
