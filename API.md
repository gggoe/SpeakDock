# SpeakDock Gateway API 参考文档 (v0.6.0)

> 地址：`http://127.0.0.1:8780`（仅本机回环，可通过 `SENSE_GATEWAY_PORT` 覆盖）
> 入口：[gateway/gateway.py](./gateway/gateway.py)
> 依赖：`edge-tts`（免费在线语音）、`sherpa-onnx`（Paraformer int8 + Silero VAD）、`mss` + `pillow`（截屏）、可选本机 `voxd 8767` 或火山引擎 ICL 声音复刻。

---

## 一、核心端点总览

| 能力 | 方法与路径 | 参数 / 请求体 | 说明 |
|---|---|---|---|
| 健康状态 | `GET /health` | `?probe_frame=0\|1` | 返回 `voxd_ok`、`frame_ok`、`frame_error`、`mic_running`、`asr_loaded`、`tts_speaking`、`loop_active`、`waiters_by_target`、`online_targets`（15s 宽限防思考期间闪烁）、`last_msg_seq`、`config` |
| 音频设备 | `GET /devices` | — | 枚举全部输入/输出设备 ID（支持耳机与后续 QQ 语音通话虚拟声卡热切） |
| 热改配置 | `POST /config` | `{active_target?, barge_in?, input_device?, output_device?, tts_character?, watch_threshold?, watch_cooldown_sec?}` | 立即生效，无需重启 |
| 抓屏 / 省 Token 拼图 | `GET /frame` | `?pack=single\|grid&frames=6&span=180&highlight=0\|1&stamp=1&use_region=1&w=798&h=462&region=x,y,w,h&width=798&quality=75&max_bytes=0&base64=0` | `pack=grid` 支持 1–6 帧**时间跨度 + 变化量加权选帧**（`0.5*novelty + 0.3*recency + 0.2*spread`）、零黑块自适应与少帧降尺寸、`highlight=1` 琥珀框+`★`标出最大变化帧、`region` 支持像素或 0–1 归一化比例，精确估算 token（42px 网格 + 544×544 下限 + 1024 上限） |
| 陪看元信息 | `GET /frame/meta` | — | 返回 60 帧环形缓存数量与时间跨度、当前节奏预设（`calm`/`normal`/`dense`/`game`）、已唤醒/未回应止损计数、当前锁定选区与单帧/拼图 token 估算 |
| 持久化观察选区 | `POST /region` | `{region: [rx, ry, rw, rh]}` 或 `{clear: true}` | 保存或清除 0–1 归一化观察区域 `watch_region`（写入 `config.yml`，对单帧/拼图/变化检测统一生效） |
| 播音（多引擎可打断） | `POST /tts` | `{text, display_text?, character?, interrupt?, clean_markdown?, max_chars?, record_chat?, source?, after_seq?}` | 支持 `voxd:`（火山云端/本地 Piper）、`edge:`（免费微软神经网络如 `edge:zh-CN-XiaoyiNeural`）、`sapi:`（Windows 零依赖离线）；按 `tts_voice_by_source` 分宿主发声，支持 `tts_mode="local"` 纯离线切换与自动离线兜底 |
| 音色列表 | `GET /tts/voices` | — | 返回全部可用在线 + 本地离线音色清单、当前 `tts_mode` 与分宿主音色映射 |
| 立即停播 | `POST /tts/stop` | `{reason?}` | 立即中断当前播音并清空播音队列 |
| 开/关麦 | `POST /mic/start` / `POST /mic/stop` | `{}` | 16kHz 采音 + Silero VAD + Paraformer 识别；`barge_in=true` 时连续 2 帧人声自动掐断 TTS |
| 陪看缓存 | `POST /watch/start` / `POST /watch/stop` | `{active_notify?}` | 后台低成本环形留帧；`active_notify=true` 时经差分阈值 + 20s 冷却推送 `screen_changed` |
| 独立对话流 | `GET /chat/history` / `POST /chat/send` / `POST /chat/upload` / `POST /chat/clear` | `send`: `{text, role?, kind?, target?, targets?, images?, record_only?, source?}` | 统一持久化到数据目录 `chat.jsonl`，图片存 `uploads/`。**只记气泡不念**：传 `{"role":"assistant","record_only":true,"text":"..."}` |
| 数据存储 | `GET /storage` / `POST /storage/open` / `POST /storage/clean` | `open/clean`: `{kind: "data"|"uploads"|"frames"|"cache"|"all"}` | 查看路径与体积、一键打开目录或清理临时缓存（不动 `chat.jsonl`） |
| 火山复刻 | `GET /tts/volc` / `POST /tts/volc/add` / `POST /tts/volc/delete` | `add`: `{name, appid, token, speaker_id, cluster?}` | 凭证仅存本机 `volc_voices.json`，不出现在 `/health` 或 `/config` |
| 动态多 AI 注册 | `GET /hosts` / `POST /hosts/register` | `{id, name, display_name?, icon?, color?, aliases?, voice?}` | 任意 AI Agent（Claude Code / Cursor / Codex / DSH / Antigravity）热注册后，浮窗自动渲染其头像、绿灯、气泡色与句首呼唤路由 |
| DSH 会话列表 | `GET /host/dsh/sessions` | — | 枚举本机 DSH `standard` 会话，供浮窗下拉选择一键唤醒目标 |
| 阻塞接话 | `GET /chat/wait` | `?after_seq=0&target=antigravity&timeout_sec=30&claim_all=1&client_id=...` | 单轮阻塞等待；传 `client_id` 时同宿主新会话自动顶替旧会话（旧会话收到 `status:"replaced"` 静默下麦） |
| 退出轮询 | `POST /chat/stop_loop` | `{target?, reason?}` | 传 `target`（如 `antigravity` / `dsh`）时仅让该宿主单独下麦；不传或 `all` 时停止全部宿主 |
| 一键唤醒宿主 | `POST /host/wake` | `{target, session_id?}` | `dsh` 通过本机 `@stellarie/dsh-session-bridge` 一键叫醒大鲸鱼上线进入 `sense_wait` |
| 独立浮窗 UI | `GET /ui` | — | 内置高颜值跨宿主陪看浮窗（区分 🐱 哈基米 / 🐳 大鲸鱼 / 主人 气泡，SSE 实时刷新） |
| 弹出/调样式 | `POST /window/open` / `POST /window/style` | `open`: `{width?, height?, topmost?, opacity?}`；`style`: `{topmost?, opacity?}` | 以无地址栏 Edge App 弹出并调用 Win32 API 设置始终置顶与 35%–100% 半透明透视 |
| 实时事件 | `GET /events` / `GET /events/poll` | `?since=0&wait_ms=0` | SSE 推流或增量 JSON 轮询（`transcript`/`vad`/`barge_in`/`tts_start`/`tts_end`/`screen_changed`/`chat_msg`/`loop_state`） |

---

## 二、`/chat/wait` 契约与多宿主消费语义

### 1. 参数与超时上限
- `after_seq`：已消费的最大 `msg_seq`，只返回 `msg_seq > after_seq` 的新消息（严格去重）。
- `target`：宿主标识（`antigravity` / `dsh` / `feiyu_qq` / `all`）。
- `timeout_sec`：单次阻塞等待时长，推荐客户端传 `<= 30`（网关硬上限 `110` 秒）。
- `claim_all`（默认 `1`）：防双响开关。

### 2. 喊名字自动路由与 `target=all` 消费语义（三人语音模式）
- **喊名字自动切焦点（`callout_routing=true`，默认开）**：
  - 语音或侧边栏文字中含 `大鲸鱼 / 大金鱼 / 大监宇 / 肥鱼 / DSH` → 自动路由至 `dsh` 并切换 `active_target=dsh`；
  - 含 `哈基米 / 哈吉米 / 猫猫 / 反重力 / Gemini` → 自动路由至 `antigravity` 并切换 `active_target=antigravity`；
  - 含 `你们俩 / 都说说 / 一起说` 或同时点名双方 → 标记 `broadcast=true`（双方均会收到）。
- **跨宿主排播不互掐**：不同 `source`（如 `antigravity` 与 `dsh`）同时调用 `/tts` 时自动排队轮流播报（支持按 `config.tts_voice_by_source` 分配不同音色）；只要用户耳机开口触发 `barge_in` 或调用 `/tts/stop`，立刻清空全部队列并停播。
- **非显式广播的 `target=all`**：
  - `claim_all=1`（默认，竞争消费）：**第一个调用 `/chat/wait` 取走该消息的客户端独占消费**，防止双响抢答；
  - `claim_all=0`（显式广播）：所有订阅者都会收到一份（仅用于只读监听/日志镜像）。

### 3. 返回形状（按 `status` 区分）
- **收到用户语音/文字**：
  `{"ok":true,"status":"message","next_seq":12,"messages":[{"msg_seq":12,"role":"user","kind":"voice","text":"...","target":"dsh","ts":...}],"unreplied_reminder":null}`
- **主动陪看画面变化**：
  `{"ok":true,"status":"screen_changed","next_seq":12,"screen":{"path":"...","latest_path":"...","diff":0.14,"target":"dsh","ts":...},"unreplied_reminder":null}`
- **漏回执单次提醒（3 分钟内且 `REMIND_MAX=1`）**：
  `{"ok":true,"status":"reminder","next_seq":12,"unreplied_reminder":"上一条用户消息尚未通过 sense_speak 回复..."}`
- **被 `/chat/stop_loop` 主动结束**：
  `{"ok":true,"status":"stop","next_seq":12,"reason":"stop_requested"}`
- **静默超时**：
  `{"ok":true,"status":"idle","next_seq":12}`
