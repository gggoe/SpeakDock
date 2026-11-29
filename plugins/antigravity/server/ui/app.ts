import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from '@modelcontextprotocol/ext-apps';

type GatewayHealth = {
  ok: boolean;
  pid?: number;
  seq?: number;
  last_msg_seq?: number;
  loop_active?: boolean;
  voxd_ok?: boolean;
  mic_running?: boolean;
  asr_loaded?: boolean;
  speech_active?: boolean;
  mic_error?: string;
  tts_speaking?: boolean;
  barge_in_count?: number;
  watch_running?: boolean;
  config?: {
    active_target: string;
    barge_in: boolean;
    input_device: number | null;
    output_device: number | null;
    tts_character: string;
    watch_active_notify: boolean;
  };
};

type ChatMsg = {
  msg_seq: number;
  role: 'user' | 'assistant';
  kind: string;
  text: string;
  spoken?: string;
  ts: number;
};

type DeviceItem = {
  id: number;
  name: string;
  hostapi: string;
};

type PollPayload = {
  gatewayOnline: boolean;
  error?: string;
  seq?: number;
  health?: GatewayHealth;
  uiAttachScreenPref?: boolean;
  chat?: {
    ok: boolean;
    last_msg_seq: number;
    loop_active: boolean;
    messages: ChatMsg[];
  };
  devices?: {
    default_input: number | null;
    default_output: number | null;
    selected_input: number | null;
    selected_output: number | null;
    inputs: DeviceItem[];
    outputs: DeviceItem[];
  };
};

const app = new App({ name: 'Sense Companion', version: '0.2.0' }, {});

let lastSeq = 0;
let lastRenderedChatKey = '';
let polling = false;
let pollTimer: number | null = null;
let canSendMessage = false;
let latestHealth: GatewayHealth | null = null;
let devicesLoaded = false;

function $(id: string): HTMLElement {
  return document.getElementById(id)!;
}

function escapeHtml(str: string): string {
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function fmtTime(ts: number): string {
  const d = new Date(ts);
  return d.toTimeString().slice(0, 8);
}

function setBanner(msg: string, isError = false) {
  const el = $('statusBanner');
  if (!msg) {
    el.style.display = 'none';
    el.textContent = '';
    return;
  }
  el.style.display = 'block';
  el.className = isError ? 'banner error' : 'banner';
  el.textContent = msg;
}

function renderChat(messages: ChatMsg[]) {
  const key = messages.map((m) => `${m.msg_seq}:${m.text.length}`).join('|');
  if (key === lastRenderedChatKey) return;
  lastRenderedChatKey = key;

  const list = $('chatList');
  if (!messages.length) {
    list.innerHTML =
      '<div class="empty">这里是独立语音陪看小窗，不会刷爆主会话。<br/>点上方「▶ 开始语音会话」后直接戴耳机说话，或在底部输入框发消息。</div>';
    return;
  }

  const nearBottom = list.scrollHeight - list.scrollTop - list.clientHeight < 60;
  list.innerHTML = messages
    .map((m) => {
      const isUser = m.role === 'user';
      const badge = isUser ? (m.kind === 'voice' ? '🎤' : '⌨️') : '🔊';
      return `<div class="bubble-row ${isUser ? 'user' : 'assistant'}"><div class="bubble"><div class="bubble-text">${escapeHtml(m.text)}</div><div class="bubble-meta">${badge} ${fmtTime(m.ts)}</div></div></div>`;
    })
    .join('');

  if (nearBottom || messages.length <= 3) {
    list.scrollTop = list.scrollHeight;
  }
}

function renderDevices(devices: PollPayload['devices']) {
  if (!devices) return;
  const inSel = $('inputDeviceSelect') as HTMLSelectElement;
  const outSel = $('outputDeviceSelect') as HTMLSelectElement;

  const buildOpts = (items: DeviceItem[], selected: number | null, defId: number | null) => {
    const opts = [`<option value="">系统默认 (#${defId ?? '-'})</option>`];
    for (const d of items) {
      const sel = selected === d.id ? ' selected' : '';
      opts.push(`<option value="${d.id}"${sel}>[${d.id}] ${escapeHtml(d.name)} (${escapeHtml(d.hostapi)})</option>`);
    }
    return opts.join('');
  };

  inSel.innerHTML = buildOpts(devices.inputs || [], devices.selected_input, devices.default_input);
  outSel.innerHTML = buildOpts(devices.outputs || [], devices.selected_output, devices.default_output);
  devicesLoaded = true;
}

function renderState(payload: PollPayload) {
  const dot = $('gwDot');
  const gwText = $('gwStatusText');
  const loopBtn = $('loopBtn') as HTMLButtonElement;
  const micBtn = $('micBtn') as HTMLButtonElement;
  const stopBtn = $('stopTtsBtn') as HTMLButtonElement;
  const liveHint = $('liveHint');

  if (!payload.gatewayOnline || !payload.health) {
    dot.className = 'dot offline';
    gwText.textContent = '感官网关离线 (127.0.0.1:8780)';
    loopBtn.disabled = true;
    micBtn.disabled = true;
    liveHint.textContent = '网关未运行';
    setBanner(payload.error || '感官网关未启动，点击右上角「拉起网关」即可启动。', true);
    return;
  }

  const h = payload.health;
  latestHealth = h;
  const loopActive = Boolean(h.loop_active);

  dot.className = h.speech_active
    ? 'dot speaking'
    : loopActive
      ? 'dot live'
      : 'dot online';

  const parts = [
    loopActive ? '会话已连线' : '待机',
    h.mic_running ? '麦开' : '麦关',
    h.voxd_ok ? 'TTS就绪' : 'TTS离线',
  ];
  if ((h.barge_in_count || 0) > 0) parts.push(`打断×${h.barge_in_count}`);
  gwText.textContent = parts.join(' · ');

  loopBtn.disabled = false;
  loopBtn.className = loopActive ? 'btn danger' : 'btn primary';
  loopBtn.textContent = loopActive ? '⏹ 结束语音会话' : '▶ 开始语音会话';

  micBtn.disabled = false;
  micBtn.className = h.mic_running ? (h.speech_active ? 'btn active pulsing' : 'btn active') : 'btn';
  micBtn.textContent = h.mic_running ? '🎤 关麦' : '🎤 开麦';

  stopBtn.disabled = !h.tts_speaking;
  stopBtn.className = h.tts_speaking ? 'btn warn' : 'btn';

  if (h.speech_active) {
    liveHint.textContent = '🎙️ 正在听你说话...';
  } else if (h.tts_speaking) {
    liveHint.textContent = '🔊 哈基米播报中（戴耳机开口即打断）';
  } else if (loopActive) {
    liveHint.textContent = '✨ 独立语音会话连线中（零主会话刷屏）';
  } else {
    liveHint.textContent = '点「▶ 开始语音会话」进入独立小窗接话';
  }

  if (typeof payload.uiAttachScreenPref === 'boolean') {
    ($('attachScreenToggle') as HTMLInputElement).checked = payload.uiAttachScreenPref;
  }

  if (h.config) {
    ($('bargeInToggle') as HTMLInputElement).checked = Boolean(h.config.barge_in);
    ($('activeWatchToggle') as HTMLInputElement).checked = Boolean(h.watch_running && h.config.watch_active_notify);
    ($('targetSelect') as HTMLSelectElement).value = h.config.active_target || 'antigravity';
    const voiceInput = $('voiceCharInput') as HTMLInputElement;
    if (document.activeElement !== voiceInput) {
      voiceInput.value = h.config.tts_character || 'age12-cloud';
    }
  }

  if (h.mic_error) {
    setBanner(`麦克风错误: ${h.mic_error}`, true);
  } else {
    setBanner('');
  }

  if (payload.chat?.messages) {
    renderChat(payload.chat.messages);
  }
  if (payload.devices && !devicesLoaded) {
    renderDevices(payload.devices);
  }
}

async function callTool<T = any>(name: string, args: Record<string, unknown> = {}): Promise<T | null> {
  try {
    const res: any = await app.callServerTool({ name, arguments: args });
    if (res?.structuredContent) return res.structuredContent as T;
    const txt = res?.content?.find((c: any) => c.type === 'text')?.text;
    if (txt) {
      try {
        return JSON.parse(txt) as T;
      } catch {
        return { text: txt } as unknown as T;
      }
    }
    return null;
  } catch (e: any) {
    setBanner(`调用失败 (${name}): ${e?.message || e}`, true);
    return null;
  }
}

async function pollOnce() {
  if (polling) return;
  polling = true;
  try {
    const payload = await callTool<PollPayload>('app_poll_state', {
      since: lastSeq,
      include_devices: !devicesLoaded,
      include_chat: true,
    });
    if (payload) {
      if (typeof payload.seq === 'number') lastSeq = payload.seq;
      renderState(payload);
    }
  } finally {
    polling = false;
  }
}

function startPolling() {
  if (pollTimer !== null) window.clearInterval(pollTimer);
  void pollOnce();
  pollTimer = window.setInterval(() => {
    void pollOnce();
  }, 550);
}

async function sendTextFromBox() {
  const input = $('chatInput') as HTMLInputElement;
  const text = input.value.trim();
  if (!text) return;
  input.value = '';
  await callTool('app_control', { action: 'chat_send', text });
  await pollOnce();
}

function bindUI() {
  $('loopBtn').addEventListener('click', async () => {
    const loopActive = Boolean(latestHealth?.loop_active);
    const btn = $('loopBtn') as HTMLButtonElement;
    btn.disabled = true;

    if (loopActive) {
      btn.textContent = '正在结束...';
      await callTool('app_control', { action: 'stop_loop' });
      await callTool('app_control', { action: 'mic_stop' });
      await callTool('app_control', { action: 'tts_stop' });
      await pollOnce();
      return;
    }

    // Start mic + launch ONE single turn in the owning conversation (zero per-message sendMessage spam!)
    btn.textContent = '连线并开麦...';
    if (!latestHealth?.mic_running) {
      await callTool('app_control', { action: 'mic_start' });
    }
    try {
      await app.sendMessage({
        role: 'user',
        content: [
          {
            type: 'text',
            text: '[启动独立语音陪看会话] 请直接调用 sense_wait_input 进入侧边栏单轮语音接话循环：之后每句语音与回复都在侧边栏小窗通过 sense_wait_input 与 sense_speak 流转，不再污染主会话。',
          },
        ],
      });
    } catch {
      setBanner(
        '麦克风已开启！当前面板未直接绑定会话按钮投递，请在你想绑定的对话里发一句「开始语音陪看」即可立刻连线。',
        false
      );
    }
    await pollOnce();
  });

  $('micBtn').addEventListener('click', async () => {
    const running = Boolean(latestHealth?.mic_running);
    const btn = $('micBtn') as HTMLButtonElement;
    btn.disabled = true;
    btn.textContent = running ? '关闭中...' : '开麦中...';
    await callTool('app_control', { action: running ? 'mic_stop' : 'mic_start' });
    await pollOnce();
  });

  $('stopTtsBtn').addEventListener('click', async () => {
    await callTool('app_control', { action: 'tts_stop' });
    await pollOnce();
  });

  $('floatWinBtn').addEventListener('click', async () => {
    const res = await callTool<any>('app_control', { action: 'open_floating_window' });
    if (res?.error) setBanner(res.error, true);
  });

  $('startGwBtn').addEventListener('click', async () => {
    setBanner('正在检查并启动本机感官网关...');
    const res = await callTool('app_control', { action: 'ensure_gateway' });
    if (res?.ok) {
      setBanner('');
      devicesLoaded = false;
    }
    await pollOnce();
  });

  $('peekBtn').addEventListener('click', async () => {
    const btn = $('peekBtn') as HTMLButtonElement;
    btn.disabled = true;
    try {
      const res = await callTool<any>('app_control', { action: 'grab_frame', width: 960 });
      if (res?.ok && res.base64) {
        const preview = $('screenPreview') as HTMLImageElement;
        preview.src = `data:image/jpeg;base64,${res.base64}`;
        $('previewBox').style.display = 'block';
        $('previewMeta').textContent = `${res.width}×${res.height} · ${Math.round((res.bytes || 0) / 1024)} KB`;
      } else if (res?.error) {
        setBanner(res.error, true);
      }
    } finally {
      btn.disabled = false;
    }
  });

  $('closePreviewBtn').addEventListener('click', () => {
    $('previewBox').style.display = 'none';
  });

  $('sendBtn').addEventListener('click', () => {
    void sendTextFromBox();
  });
  $('chatInput').addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      void sendTextFromBox();
    }
  });

  $('attachScreenToggle').addEventListener('change', async (e) => {
    const val = (e.target as HTMLInputElement).checked;
    await callTool('app_control', { action: 'set_ui_prefs', attach_screen: val });
  });

  $('bargeInToggle').addEventListener('change', async (e) => {
    const val = (e.target as HTMLInputElement).checked;
    await callTool('app_control', { action: 'update_config', config: { barge_in: val } });
  });

  $('activeWatchToggle').addEventListener('change', async (e) => {
    const on = (e.target as HTMLInputElement).checked;
    await callTool('app_control', {
      action: on ? 'watch_start' : 'watch_stop',
      active_notify: on,
    });
    await pollOnce();
  });

  $('targetSelect').addEventListener('change', async (e) => {
    const active_target = (e.target as HTMLSelectElement).value;
    await callTool('app_control', { action: 'update_config', config: { active_target } });
  });

  $('inputDeviceSelect').addEventListener('change', async (e) => {
    const v = (e.target as HTMLSelectElement).value;
    const input_device = v === '' ? null : Number(v);
    await callTool('app_control', { action: 'update_config', config: { input_device } });
  });

  $('outputDeviceSelect').addEventListener('change', async (e) => {
    const v = (e.target as HTMLSelectElement).value;
    const output_device = v === '' ? null : Number(v);
    await callTool('app_control', { action: 'update_config', config: { output_device } });
  });

  $('refreshDevBtn').addEventListener('click', async () => {
    devicesLoaded = false;
    await pollOnce();
  });

  $('clearChatBtn').addEventListener('click', async () => {
    await callTool('app_control', { action: 'chat_clear' });
    lastRenderedChatKey = '';
    await pollOnce();
  });

  $('testTtsBtn').addEventListener('click', async () => {
    const char = ($('voiceCharInput') as HTMLInputElement).value.trim() || 'age12-cloud';
    await callTool('app_control', { action: 'update_config', config: { tts_character: char } });
    await callTool('app_control', {
      action: 'tts_speak',
      text: '主人，独立语音陪看小窗连接正常啦。',
      character: char,
    });
  });
}

// Register handlers BEFORE connecting
app.ontoolinput = () => {};
app.ontoolresult = (result: any) => {
  if (result?.structuredContent?.gatewayOnline !== undefined) {
    renderState(result.structuredContent as PollPayload);
  }
};
app.onhostcontextchanged = (ctx) => {
  if (ctx?.theme) applyDocumentTheme(ctx.theme);
  if (ctx?.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
};

async function init() {
  bindUI();
  await app.connect();

  const ctx = app.getHostContext();
  if (ctx?.theme) applyDocumentTheme(ctx.theme);
  if (ctx?.styles?.variables) applyHostStyleVariables(ctx.styles.variables);

  const caps: any = app.getHostCapabilities() || {};
  canSendMessage = Boolean(caps.message || caps.sendMessage);
  if (!canSendMessage) {
    $('globalNotice').style.display = 'block';
    $('globalNotice').textContent =
      '提示：点「▶ 开始语音会话」会自动开麦；若未自动唤醒当前对话，只需在目标对话里发一句「开始语音陪看」即可 100% 绑定该会话。';
  }

  startPolling();
}

void init();
