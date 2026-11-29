import { build } from 'esbuild';
import { writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = dirname(fileURLToPath(import.meta.url));
const entry = join(__dirname, 'ui', 'app.ts');
const outHtml = join(__dirname, 'ui', 'panel.html');

const result = await build({
  entryPoints: [entry],
  bundle: true,
  write: false,
  format: 'esm',
  target: 'es2022',
  minify: true,
});

const js = result.outputFiles[0].text.replace(/<\/script>/gi, '<\\/script>');

const html = `<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>语音与实时陪看</title>
<style>
  * { box-sizing: border-box; }
  html, body {
    height: 100%;
    margin: 0;
    padding: 0;
    background: var(--color-background-primary, #121316);
    color: var(--color-text-primary, #e6e8ec);
    font-family: var(--font-sans, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif);
    font-size: 13px;
    line-height: 1.45;
  }
  .shell {
    display: flex;
    flex-direction: column;
    height: 100vh;
    padding: 10px 12px;
    gap: 8px;
  }
  .header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding-bottom: 8px;
    border-bottom: 1px solid var(--color-border-secondary, rgba(255,255,255,0.1));
    flex-shrink: 0;
  }
  .status-line {
    display: flex;
    align-items: center;
    gap: 7px;
    min-width: 0;
  }
  .dot {
    width: 9px;
    height: 9px;
    border-radius: 50%;
    flex-shrink: 0;
    background: #888;
  }
  .dot.online { background: #38bdf8; }
  .dot.live { background: #22c55e; box-shadow: 0 0 8px rgba(34,197,94,0.65); }
  .dot.speaking { background: #f59e0b; box-shadow: 0 0 10px rgba(245,158,11,0.85); }
  .dot.offline { background: #ef4444; }
  .status-text {
    font-size: 12px;
    color: var(--color-text-secondary, #a1a8b5);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .banner {
    display: none;
    padding: 7px 9px;
    border-radius: 8px;
    font-size: 12px;
    flex-shrink: 0;
    background: var(--color-background-info, rgba(56,189,248,0.12));
    color: var(--color-text-info, #7dd3fc);
    border: 1px solid var(--color-border-info, rgba(56,189,248,0.28));
  }
  .banner.error {
    background: var(--color-background-danger, rgba(239,68,68,0.14));
    color: var(--color-text-danger, #fca5a5);
    border-color: var(--color-border-danger, rgba(239,68,68,0.32));
  }
  .toolbar {
    display: flex;
    gap: 6px;
    flex-wrap: wrap;
    flex-shrink: 0;
  }
  .toolbar #loopBtn { flex: 1 1 130px; }
  .btn {
    appearance: none;
    border: 1px solid var(--color-border-primary, rgba(255,255,255,0.15));
    background: var(--color-background-secondary, #1c1f26);
    color: var(--color-text-primary, #e6e8ec);
    border-radius: 8px;
    padding: 7px 10px;
    font-size: 12px;
    font-weight: 500;
    cursor: pointer;
    transition: opacity 0.15s, background 0.15s;
  }
  .btn:hover:not(:disabled) { opacity: 0.9; }
  .btn:disabled { opacity: 0.45; cursor: not-allowed; }
  .btn.small { padding: 4px 8px; font-size: 11px; }
  .btn.primary { background: #2563eb; border-color: #3b82f6; color: #fff; }
  .btn.active { background: #16a34a; border-color: #22c55e; color: #fff; }
  .btn.pulsing { box-shadow: 0 0 0 3px rgba(34,197,94,0.35); }
  .btn.danger { background: #dc2626; border-color: #ef4444; color: #fff; }
  .btn.warn { background: #d97706; border-color: #f59e0b; color: #fff; }

  .live-hint {
    font-size: 11px;
    color: var(--color-text-tertiary, #848d9c);
    padding: 0 2px;
    flex-shrink: 0;
  }

  .preview-box {
    display: none;
    padding: 8px;
    border-radius: 8px;
    background: var(--color-background-secondary, #1a1d24);
    border: 1px solid var(--color-border-secondary, rgba(255,255,255,0.08));
    flex-shrink: 0;
  }
  .preview-head {
    display: flex;
    justify-content: space-between;
    align-items: center;
    font-size: 11px;
    color: var(--color-text-tertiary, #848d9c);
    margin-bottom: 6px;
  }
  .preview-box img {
    width: 100%;
    max-height: 150px;
    object-fit: contain;
    border-radius: 6px;
    display: block;
    background: #000;
  }

  .chat-list {
    flex: 1 1 auto;
    min-height: 140px;
    overflow-y: auto;
    padding: 8px;
    border-radius: 10px;
    background: var(--color-background-secondary, #181b22);
    border: 1px solid var(--color-border-secondary, rgba(255,255,255,0.08));
    display: flex;
    flex-direction: column;
    gap: 5px;
  }
  .empty {
    margin: auto;
    text-align: center;
    color: var(--color-text-tertiary, #848d9c);
    font-size: 12px;
    line-height: 1.5;
    padding: 10px;
  }
  .bubble-row {
    display: flex;
    width: 100%;
  }
  .bubble-row.user { justify-content: flex-end; }
  .bubble-row.assistant { justify-content: flex-start; }
  .bubble {
    max-width: 88%;
    padding: 5px 9px;
    border-radius: 10px;
    word-break: break-word;
    font-size: 12.5px;
    line-height: 1.4;
  }
  .bubble-text {
    white-space: pre-wrap;
  }
  .bubble-row.user .bubble {
    background: #2563eb;
    color: #ffffff;
    border-bottom-right-radius: 3px;
  }
  .bubble-row.assistant .bubble {
    background: var(--color-background-tertiary, rgba(255,255,255,0.08));
    color: var(--color-text-primary, #e6e8ec);
    border: 1px solid var(--color-border-secondary, rgba(255,255,255,0.08));
    border-bottom-left-radius: 3px;
  }
  .bubble-meta {
    margin-top: 2px;
    font-size: 10px;
    line-height: 1.1;
    opacity: 0.68;
    text-align: right;
  }

  .composer {
    display: flex;
    gap: 6px;
    flex-shrink: 0;
  }
  .composer input {
    flex: 1;
    padding: 8px 10px;
    border-radius: 8px;
    border: 1px solid var(--color-border-primary, rgba(255,255,255,0.16));
    background: var(--color-background-secondary, #1a1d24);
    color: var(--color-text-primary, #e6e8ec);
    font-size: 13px;
  }

  .settings {
    padding: 8px 10px;
    border-radius: 8px;
    background: var(--color-background-secondary, #1a1d24);
    border: 1px solid var(--color-border-secondary, rgba(255,255,255,0.08));
    flex-shrink: 0;
  }
  .settings summary {
    cursor: pointer;
    font-size: 12px;
    font-weight: 600;
    color: var(--color-text-secondary, #a1a8b5);
    user-select: none;
  }
  .toggle-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 5px 0;
    gap: 8px;
    font-size: 12px;
  }
  .field {
    margin-top: 7px;
    display: flex;
    flex-direction: column;
    gap: 4px;
  }
  .field label {
    font-size: 11px;
    color: var(--color-text-tertiary, #848d9c);
  }
  select, .field input[type="text"] {
    width: 100%;
    padding: 5px 8px;
    border-radius: 6px;
    border: 1px solid var(--color-border-primary, rgba(255,255,255,0.14));
    background: var(--color-background-primary, #121316);
    color: var(--color-text-primary, #e6e8ec);
    font-size: 12px;
  }
  .row-inline {
    display: flex;
    gap: 6px;
    align-items: center;
  }
</style>
</head>
<body>
<div class="shell">
  <div class="header">
    <div class="status-line">
      <span id="gwDot" class="dot"></span>
      <span id="gwStatusText" class="status-text">连接本机感官网关...</span>
    </div>
    <button id="startGwBtn" class="btn small">拉起网关</button>
  </div>

  <div id="globalNotice" class="banner" style="display:none">
    当前为全局视图，请从对话侧边栏打开以点击「开始语音会话」。
  </div>
  <div id="statusBanner" class="banner"></div>

  <div class="toolbar">
    <button id="loopBtn" class="btn primary">▶ 开始语音会话</button>
    <button id="micBtn" class="btn">🎤 开麦</button>
    <button id="stopTtsBtn" class="btn" disabled>🔇 打断</button>
    <button id="floatWinBtn" class="btn" title="弹出跨宿主半透明独立浮窗">🪟</button>
    <button id="peekBtn" class="btn" title="截屏预览">👁️</button>
  </div>

  <div id="liveHint" class="live-hint">准备中...</div>

  <div id="previewBox" class="preview-box">
    <div class="preview-head">
      <span id="previewMeta">屏幕预览</span>
      <button id="closePreviewBtn" class="btn small">收起</button>
    </div>
    <img id="screenPreview" alt="screen preview" />
  </div>

  <div id="chatList" class="chat-list"></div>

  <div class="composer">
    <input id="chatInput" type="text" placeholder="在独立小窗里打字（不刷主会话）..." />
    <button id="sendBtn" class="btn primary">发送</button>
  </div>

  <details class="settings">
    <summary>陪看与音频设备设置（含 QQ 虚拟声卡路由）</summary>
    <div class="toggle-row">
      <label for="attachScreenToggle">嘴问眼看（开口时自动附带屏幕帧，默认关闭，较耗额度）</label>
      <input id="attachScreenToggle" type="checkbox" />
    </div>
    <div class="toggle-row">
      <label for="bargeInToggle">耳机开口自动打断 (Barge-in)</label>
      <input id="bargeInToggle" type="checkbox" checked />
    </div>
    <div class="toggle-row">
      <label for="activeWatchToggle">主动画面变化陪看（差分 + 20s 冷却）</label>
      <input id="activeWatchToggle" type="checkbox" />
    </div>
    <div class="field">
      <label for="targetSelect">麦克风活跃焦点</label>
      <select id="targetSelect">
        <option value="antigravity">antigravity（反重力 · 哈基米）</option>
        <option value="dsh">dsh（大鲸鱼）</option>
        <option value="feiyu_qq">feiyu_qq（QQ 肥鱼）</option>
        <option value="all">all（全部广播）</option>
      </select>
    </div>
    <div class="field">
      <label for="inputDeviceSelect">输入设备（麦克风 / 虚拟输入）</label>
      <select id="inputDeviceSelect"></select>
    </div>
    <div class="field">
      <label for="outputDeviceSelect">输出设备（耳机 / 虚拟输出）</label>
      <select id="outputDeviceSelect"></select>
    </div>
    <div class="field">
      <label for="voiceCharInput">TTS 音色 (voxd 8767)</label>
      <div class="row-inline">
        <input id="voiceCharInput" type="text" value="age12-cloud" />
        <button id="testTtsBtn" class="btn small">试听</button>
        <button id="refreshDevBtn" class="btn small">刷新</button>
        <button id="clearChatBtn" class="btn small">清屏</button>
      </div>
    </div>
  </details>
</div>
<script type="module">${js}</script>
</body>
</html>
`;

writeFileSync(outHtml, html, 'utf8');
console.log(`Built ${outHtml} (${Buffer.byteLength(html, 'utf8')} bytes)`);
