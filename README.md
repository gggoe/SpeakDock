# SpeakDock

**跨 AI 宿主的本机实时语音与屏幕陪看浮窗（MCP 语音停靠坞）**

[![Version](https://img.shields.io/badge/Version-v0.6.0-10b981.svg)](./CHANGELOG.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](https://www.python.org/)
[![Node.js 18+](https://img.shields.io/badge/Node.js-18%2B-339933.svg)](https://nodejs.org/)
[![Protocol: MCP](https://img.shields.io/badge/Protocol-MCP-7C3AED.svg)](https://modelcontextprotocol.io/)
[![Platform: Windows](https://img.shields.io/badge/Platform-Windows-0078D6.svg)](#快速开始windows)

SpeakDock 是一个纯本机运行（`127.0.0.1:8780`）的轻量级感官网关与半透明置顶浮窗。它通过标准的 **MCP (Model Context Protocol)** 与 HTTP/SSE 接口，让 **DeepSeek Harness (DSH)**、**Antigravity**（以及基于 DSH 的 SurfCore 多会话智能体）共享同一套耳朵、嘴巴、眼睛与对话浮窗，**实现多平台 AI 智能体交流协作**——无需在每个客户端里重复折腾语音插件。

> **平台与兼容性说明**：
> - **仅支持 Windows（Windows 10 / 11 实测）**，暂未适配 macOS / Linux。
> - 当前已在 **DeepSeek Harness (DSH)** 与 **Antigravity** 上完成完整实测；其他支持 MCP 的平台（如 Claude Desktop、Cursor、Codex、Windsurf 等）可通过内置的通用 MCP 薄壳接入，**暂未实际测试**，欢迎体验与反馈。

---

## 目录

- [为什么选择 SpeakDock](#为什么选择-speakdock)
- [核心功能全景](#核心功能全景)
- [系统架构](#系统架构)
- [快速开始（Windows）](#快速开始windows)
- [多 AI 宿主接入指南](#多-ai-宿主接入指南)
- [统一配置文件（config.yml）](#统一配置文件configyml)
- [目录结构](#目录结构)
- [常见问题（FAQ）](#常见问题faq)
- [隐私与安全](#隐私与安全)
- [开源协议](#开源协议)

---

## 为什么选择 SpeakDock

| 痛点 | 传统单宿主语音插件 | SpeakDock |
|---|---|---|
| 多客户端割裂 | 换一个 IDE/客户端就要重装一套语音工具 | **一套本机网关 + 统一浮窗**，所有 MCP 客户端共享 |
| 刷屏主聊天框 | 每说一句话都在主会话产生新气泡 | **单轮常驻循环**，全程在半透明置顶浮窗内对话 |
| 播报无法打断 | AI 念长文时只能干等 | **20ms 级开口打断（Barge-in）** + 底噪门限防误触 |
| 截屏烧额度 | 每轮强行附带高清大图 | **默认关闭截屏**，仅在手动开启或口头要求看屏时按需抓屏 |
| 传图打断语音 | 切去主窗口传图会打断语音会话 | **Ctrl+V 贴图 / 拖图 / 选图**，网关自动压图直传不中断语音 |
| 配置散落难调 | 多个 JSON / 环境变量到处找 | **单一分组 `config.yml`** + 浮窗内「🧩 全部参数」可视化热保存 |

---

## 核心功能全景

### 1. 全双工实时语音与可调断句
- **本地低延迟识别**：基于 `sherpa-onnx`（Silero VAD + 中文 Paraformer int8），纯 CPU 运行、无需独立显卡。
- **自定义停顿断句**：内置 `0.8s / 1.5s / 2.5s` 与 `0.3 ~ 30s` 自定义断句停顿时间，热生效，思考喘气不再把一句话切碎。
- **防空转静默休眠**：连续静默达到设定秒数（`auto_sleep_sec`，默认 180s，填 `0` 禁用）自动关麦下线，零额度浪费。

### 2. 多引擎、多角色专属音色
- **🌐 免费在线神经网络语音（默认推荐）**：基于 Edge TTS，零密钥、零费用、开箱即用。
- **💻 纯本地离线语音**：支持 Windows 系统 SAPI 与本机离线语音包，断网自动无缝兜底。
- **☁️ 云端声音复刻（可选进阶）**：支持火山引擎 ICL 声音复刻与本机 `voxd (8767)`，复刻凭证独立隔离在 `volc_voices.json`，不混入主配置。
- **各角色独立声线**：为不同 AI 宿主绑定不同音色，多角色群聊时听声辨人。

### 3. 跨宿主多选路由与三态状态灯
- **多选开关模式**：点击顶栏角色按钮可自由 **单选 / 多选同收 / 全不选静默**；支持句首喊名字自动切换焦点。
- **三态呼吸灯**：
  - 🟢 **绿灯**：正在麦上实时监听（毫秒级接话）；
  - 🟡 **呼吸黄灯**：在线且正在思考/写代码中（可配置宽限时长，超时自动高亮提醒防假在线）；
  - ⚪ **灰灯**：未上麦或已下麦（带防连点冷却锁，支持点击左灯一键唤醒/下麦）。
- **无感断线重连**：浮窗 SSE 与 MCP 监听端均支持网关重启后静默自动重连与补拉历史。

### 4. 全链路发图与智能看屏陪看
- **浮窗直接发图**：支持 **Ctrl+V 粘贴截图 / 拖放图片进窗口 / 点击 🖼️ 按钮选图**，气泡内展示圆角缩略图；内置 Pillow 自动压图（默认最长边 ≤ `1280px`、JPEG `q82`，2~3MB 截图直降至 ~200KB）。
- **时间跨度 + 变化量加权选帧拼图**：60 帧环形缓存 + 静态画面保底定时入队（`15s`）+ 黑屏过滤；支持在 `span` 秒窗口内按 `0.5·变化量 + 0.3·新近度 + 0.2·时间分散度` 选帧拼接，`highlight=1` 自动用琥珀框 + `★` 标出变化最大帧；静态画面自动自适应降帧并缩小画布，精确按 42px 网格估算视觉 Token。
- **可视化拖拽框选区域**：点击 `👁️` 预览后可直接按住鼠标左键拖拽锁定 AI 重点观察区域（`POST /region` 归一化持久化，显式 `use_region=1` 生效），顶部一键切换 **「🎞️ 拼图」** 与 **「🎯 全屏」**。
- **实时陪看节奏预设与 3 道防打扰止损阀**：内置 `calm / normal / dense / game` 四档节奏，默认关闭主动提醒；开启后受播音礼让（播完 3s 内不插嘴）、连续未回应自动熔断（默认 3 次）与单次会话上限（默认 30 次）三重保护。

### 5. 原生级桌面浮窗与隐私生命周期
- **半透明始终置顶**：支持无级透明度调节、64 位 Windows 稳定置顶（📌）、一键刷新按钮。
- **「窗在 = 服务在」隐私生命周期**：默认 `close_window_shutdown_gateway: true`——点击右上角 `×` 立刻全员下麦、关麦、停抓屏并退出网关，同时写入共享冷却文件 `~/.speakdock/user-closed.json`（分级退避 + 10 分钟最多 2 次上限 + 后台轮询禁止自启）；点 `_` 最小化可保留后台服务。
- **数据自主可控 & 单实例保护**：设置页内置「📁 数据存储位置与空间」与「⏹ 停止网关」；`start-gateway.ps1` 启动前自动清理残留旧实例，保证本机永远只有唯一一份网关在跑。

---

## 系统架构

```text
  [耳机 / 麦克风 / 屏幕 / Ctrl+V 贴图]
                   │
                   ▼
  ┌──────────────────────────────────────┐
  │        SpeakDock Gateway             │  HTTP / SSE (127.0.0.1:8780)
  │  · Silero VAD + Paraformer ASR       │ ◄──────────────────────────────► 半透明置顶浮窗 (/ui)
  │  · Multi-Engine Interruptible TTS    │                                   · 多选路由 / 三态灯
  │  · Pillow Upload Compressor / Screen │                                   · Ctrl+V 发图 / 预览
  │  · Unified config.yml & ChatStore    │                                   · 全部参数树 / 空间管理
  └──────────────────┬───────────────────┘
                     │  MCP (stdio) / HTTP
        ┌────────────┼────────────┬───────────────────┐
        ▼            ▼            ▼                   ▼
   Antigravity  Universal MCP    DSH            SurfCore (多会话)
   (完整插件)  (Claude/Cursor/ (薄壳示例)   (支持指定任意私聊/群聊)
                   Codex)
```

---

## 快速开始（Windows）

### 环境要求
- **Python 3.11+**（推荐独立安装的 Python 3.12，带 `pythonw.exe`）
- **Node.js 18+**（用于运行 MCP 插件薄壳）
- **Microsoft Edge 或 Google Chrome**（用于以无边框 `--app` 模式呈现置顶浮窗）

### 第一步：克隆并一键安装依赖

```powershell
git clone https://github.com/gggoe/SpeakDock.git
cd SpeakDock
powershell -ExecutionPolicy Bypass -File .\gateway\scripts\setup.ps1
```

> 国内网络可追加清华镜像加速：
> `powershell -ExecutionPolicy Bypass -File .\gateway\scripts\setup.ps1 -PipIndex https://pypi.tuna.tsinghua.edu.cn/simple`

安装脚本会自动创建独立虚拟环境、安装 `gateway/requirements.txt` 中的全部依赖，并在桌面创建 **「打开陪看浮窗」** 与 **「重启感官网关」** 快捷方式。

### 第二步：放置本地 ASR 模型（语音识别）

下载 `sherpa-onnx` 的以下两个轻量模型文件，放入 `gateway/asr-models/`（或通过环境变量 `SENSE_ASR_MODELS` 指定路径）：
1. **Silero VAD**：`silero_vad.onnx`
2. **Paraformer 中文语音识别（int8）**：`model.int8.onnx` 与 `tokens.txt`

> 仅使用文字/TTS 播报时无需 ASR 模型；放入上述模型后重启网关即可解锁本地离线麦克风识别。

### 第三步：启动 SpeakDock 浮窗

直接双击桌面的 **「打开陪看浮窗」**，或运行：

```powershell
powershell -ExecutionPolicy Bypass -File .\gateway\scripts\open-window.ps1
```

### 第四步：首次配置与开始第一句语音对话

刚装好并打开浮窗时，默认尚未绑定任何具体会话，各角色左灯均为 ⚪ 灰灯（未上麦）。按以下 3 步即可开始实时对话：

1. **接入至少一个 AI 宿主**：先按下方「[多 AI 宿主接入指南](#多-ai-宿主接入指南)」将 **DSH** 或 **Antigravity**（可单用，也可同时接入实现多智能体协作）连入 MCP。
2. **点浮窗右上角 `⚙️` 完成首次设置**：
   - **`🎙️ 语音` 页**：默认已使用免费的 Edge 在线神经网络语音，点试听确认耳机出声正常（也可切换纯本地离线语音，或配置火山声音复刻）。
   - **`🎛️ 设备` 页**：
     - 核对输入麦克风、输出耳机与「🎙️ 说话停顿断句时间」（默认 `1.5` 秒）；
     - 若使用 **DSH**：在 **「🐳 DSH 一键唤醒目标会话」** 下拉框中点 `↻` 刷新并选中一个会话（首次为空，选定后即可支持左灯一键唤醒）；
     - 若使用 **SurfCore**：在 **「🐟 肥鱼 / 外部桥接目标会话」** 中保持默认主人私聊，或按需指定其他私聊/群聊。
3. **让 AI 上麦亮灯（左边小圆点 = 在线状态）**：
   - **Antigravity**：在 Antigravity 对话框发送一句 `进语音`（或点击侧边栏「▶ 开始语音会话」），浮窗对应角色左灯亮起 🟢 绿灯；
   - **DSH / SurfCore**：选好目标会话后，直接点击浮窗中对应角色左侧的 ⚪ 灰灯即可一键唤醒上麦并亮 🟢 绿灯（再次点击绿灯/黄灯可让该角色单独下麦）。
4. **点选要接收消息的角色并开启麦克风（右边名称按钮 = 消息接收开关）**：
   - **重要区分**：左灯只代表该角色是否在线上麦，**必须点击角色名称按钮（如「🐱 猫猫」「🐳 大鲸鱼」「🐟 肥鱼」）使其高亮选中，该角色才会收到你接下来发出的语音、文字或图片**。
   - **灵活多选与静默**：
     - **单聊**：只点亮一个角色；
     - **多智能体协作**：可同时点亮多个角色（例如同时选中猫猫 + 大鲸鱼，或三者全选），你的同一句话会同步发给所有高亮且在线的角色；
     - **取消 / 全不选**：再次点击已高亮的角色即可取消选中；若全部取消选中，则谁都不会收到消息（适合临时静默，且选中离线角色不会自动唤醒它）；
     - **快捷呼唤**：开启「句首喊名字自动切换焦点」时，也可直接在句首喊角色名或“你们俩”快速路由。
   - 最后点击浮窗中的 **「🎤 开启麦克风」**，即可直接开口说话、打字或 Ctrl+V 贴图互动！

---

## 多 AI 宿主接入指南

### 1. DeepSeek Harness (DSH) 与 SurfCore 多会话桥接（已实测）

- **一键安装为 DSH 插件**：
  ```powershell
  dsh plugin add github:gggoe/SpeakDock
  ```
  根目录已提供 `package.json`、`cordis.patch.yml` 与 `icon.svg`，安装后自动注册 `sense` MCP 客户端（含 `sense_wait` / `sense_say` / `sense_record` / `sense_state` / `sense_open_window` / `sense_window_style` / `sense_view_upload` / `sense_frame` 共 8 个工具）。首次使用时请按上方第一步运行 `gateway/scripts/setup.ps1` 初始化本机 Python 网关。
- **SurfCore 多只肥鱼 / 多会话接入**：
  - 将 `plugins/surfcore/feiyu-voice-adapter.mjs` 配合网关一键唤醒使用；
  - 在浮窗 `⚙️ → 🎛️ 设备 → 🐟 肥鱼 / 外部桥接目标会话` 中，可自由切换 **默认主人私聊**、**指定其他私聊 (`private:<QQ>`)** 或 **指定群聊 (`group:<群号>`)**，并支持配置不同桥接端口对接多实例。

### 2. Antigravity 完整插件（已实测）

1. 将 `plugins/antigravity/` 复制到 `~/.gemini/config/plugins/sense-companion/`；
2. 在 `server/` 目录执行 `npm install`；
3. 在 Antigravity 插件管理器中启用插件，对话中说“进语音”即可进入零刷屏单轮语音循环。

### 3. 其他 MCP 客户端（通用薄壳 · 暂未实际测试）

发布至 npm 后，Claude Desktop、Cursor、Codex、Windsurf 等任意支持标准 MCP 的客户端均可直接通过 `npx` 一行接入（暂未实测，欢迎提交实测反馈或 PR）：

```json
{
  "mcpServers": {
    "speakdock": {
      "command": "npx",
      "args": ["-y", "speakdock-mcp@latest"],
      "env": {
        "SENSE_TARGET": "claude",
        "SENSE_GATEWAY_URL": "http://127.0.0.1:8780"
      }
    }
  }
}
```

---

## 统一配置文件（`config.yml`）

SpeakDock 将全部 35 项运行参数统一收编在 `gateway/config.yml` 中，按 6 大模块清晰分组，支持在浮窗 **「⚙️ → 🧩 全部参数」** 中搜索、修改并一键热保存，或点击右上角 **「📄 配置文件」** 直接用系统编辑器打开：

| 分组 | 核心参数示例 | 说明 |
|---|---|---|
| **1. 路由与唤醒** | `active_targets`, `callout_routing`, `dsh_session_id`, `feiyu_bridge_url`, `feiyu_session_key`, `online_grace_sec` | 多选接收角色、句首呼唤路由、DSH/SurfCore 多会话唤醒与黄灯宽限时长 |
| **2. 麦克风与 VAD** | `barge_in`, `barge_in_frames`, `vad_min_silence`, `rms_floor`, `auto_sleep_sec`, `input_device`, `output_device` | 打断灵敏度、断句停顿时间（0.3~30s）、底噪门限、静默自动休眠与声卡设备 |
| **3. 语音合成 (TTS)** | `tts_mode`, `tts_voice_by_source`, `tts_local_fallback`, `tts_max_chars`, `tts_sr` | 各角色专属音色、断网离线兜底、单次播报字数上限 |
| **4. 屏幕与陪看** | `auto_attach_screen`, `frame_default_width`, `frame_default_quality`, `watch_active_notify`, `watch_threshold` | 按需截屏开关、压缩分辨率/质量、后台画面变化监控 |
| **5. 浮窗与压图** | `window_default_topmost`, `window_default_opacity`, `close_window_shutdown_gateway`, `upload_max_dim`, `upload_jpeg_quality` | 浮窗默认置顶/透明度、关窗退网关开关、上传图片自动压图参数 |
| **6. 数据与清理** | `data_dir`, `auto_clean_enabled`, `auto_clean_days` | 自定义数据存储目录、定时自动清理过期临时文件（不动聊天记录） |

---

## 目录结构

```text
SpeakDock/
├── README.md                              # 项目说明文档（本文件）
├── API.md                                 # 完整 HTTP / SSE 接口契约文档
├── LICENSE                                # MIT 开源协议
├── .gitignore                             # 严格屏蔽个人配置、密钥与聊天缓存
├── gateway/
│   ├── gateway.py                         # SpeakDock 核心本机感官网关
│   ├── requirements.txt                   # Python 依赖清单
│   ├── config.example.json                # 示例配置参考
│   ├── ui/index.html                      # 半透明置顶跨宿主浮窗与设置页前端
│   └── scripts/
│       ├── setup.ps1                      # Windows 一键安装与创建桌面快捷方式
│       ├── open-window.ps1                # 自动拉起网关并打开浮窗
│       ├── start-gateway.ps1              # 静默启动网关
│       ├── restart-gateway.ps1            # 彻底重启网关并恢复麦克风
│       └── stop-gateway.ps1               # 停止网关
└── plugins/
    ├── universal-mcp/                     # 通用零依赖 MCP 薄壳（Claude/Cursor/Codex 等）
    ├── antigravity/                       # Antigravity 完整插件包
    ├── dsh/                               # DeepSeek Harness MCP 薄壳示例
    └── surfcore/                          # SurfCore 多会话单轮语音唤醒适配器
```

---

## 常见问题（FAQ）

**Q1：没有独立显卡（GPU）能运行吗？**
可以。Silero VAD、Paraformer int8 语音识别、Edge TTS 与系统 SAPI 均纯 CPU 运行，普通笔记本即可流畅对话。

**Q2：为什么抓屏提示受限（`frame_ok=False`）？**
Windows 限制非交互桌面会话（例如部分 IDE 后台子进程）截取桌面画面。请始终通过桌面快捷方式 **「打开陪看浮窗」** / **「重启感官网关」** 启动网关，即可确保运行在交互桌面且 `frame_ok=True`。

**Q3：语音模式怎样最省大模型额度？**
1. 保持默认关闭「开口时自动附带截屏」，需要看屏时口头说“看一下屏幕”；
2. 闲聊或语音指令时将模型思考强度调至 `Low`；
3. 开启 `auto_sleep_sec`（默认 180 秒）避免无人说话时空转，长对话记得定期压缩上下文。

**Q4：浮窗与网关的生命周期规则是什么？如何彻底关闭后台进程？**
SpeakDock 遵循 **「窗在 = 服务在」** 隐私原则：
- **点右上角 `×` 关闭浮窗**：立刻停止本机网关、麦克风与抓屏（默认 `close_window_shutdown_gateway: true`，并写入 `~/.speakdock/user-closed.json` 防打架冷却，按 `F5` 刷新不会误关）；
- **点右上角 `_` 最小化浮窗**：隐藏窗口但保留语音与陪看服务继续运行；
- **再次启用**：双击桌面 **「打开陪看浮窗」**、或在浮窗内点绿灯即可恢复；
- **手动启动提示**：请勿在 PowerShell 中直接用 `Start-Process` 裸拉 `gateway.py`（父 shell 退出时会把网关一并带走），请始终使用 `gateway\scripts\start-gateway.ps1` 或桌面快捷方式。

**Q5：首次启动 DSH 插件时 `npx -y speakdock-mcp` 较慢或卡住怎么办？**
首次运行会联网下载 `speakdock-mcp` 及其依赖。如果国内直连较慢，可配置 `HTTPS_PROXY` 环境变量，或提前将 npm 切换为国内镜像：
```powershell
npm config set registry https://registry.npmmirror.com
```

---

## 升级与维护

### 用户一键更新（按安装方式区分）

- **源码安装用户（`git clone`）**：打开浮窗右上角 **`⚙️ → 🎛️ 设备 → 🔒 本机感官网关信息`**，点击 **「🔄 检查更新」** → **「⬆️ 一键更新」**（或运行 `gateway\scripts\update.ps1`），自动拉取代码、更新依赖并重启网关（保留 `config.yml`、`volc_voices.json` 与聊天记录）。
- **DSH 插件安装用户（`dsh plugin add`）**：执行 `dsh plugin add github:gggoe/SpeakDock` 更新网关源码，再双击桌面「重启感官网关」即可（MCP 本体通过 `npx -y speakdock-mcp@latest` 自动拉取最新版）。

### 开发者一键升版发布

```powershell
# 同步更新 VERSION、package.json、speakdock-mcp、antigravity plugin.json
powershell -ExecutionPolicy Bypass -File .\scripts\bump-version.ps1 0.5.1
```

版本更新历史见 [CHANGELOG.md](./CHANGELOG.md)。

---

## 隐私与安全

- **仅限本机回环 + 严格同源 CORS 防护**：网关只绑定 `127.0.0.1:8780`，不监听公网或局域网网卡；同时严格校验 HTTP `Origin` 请求头，仅放行同源浮窗与本机非浏览器进程，直接拦截（`403 Forbidden`）任意第三方网页的跨站读屏/开麦/播报请求。
- **密钥隔离**：火山引擎声音复刻凭证独立保存在 `volc_voices.json`，永不写入 `config.yml`，也不会出现在 `/health` 或 `/config` 接口返回值中。
- **零私人数据入库**：`.gitignore` 已默认屏蔽 `config.yml`、`config.json`、`volc_voices.json`、`chat.jsonl`、`uploads/`、`frames/`、`cache/`、`*.log`。

---

## 开源协议

本项目基于 [MIT License](./LICENSE) 开源，欢迎二次开发与提交 PR。
