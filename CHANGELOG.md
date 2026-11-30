# Changelog

All notable changes to **SpeakDock** will be documented in this file.

## [0.6.0] - 2026-12-01

### Added
- **Smart Time-Span & Novelty-Weighted Frame Selection (`GET /frame`)**: Expanded ring buffer to 60 frames with static keepalive (`watch_keepalive_sec=15s`) and black-screen filtering (`luma < 8`). `pack=grid` selects frames across `span` seconds by `0.5*novelty + 0.3*recency + 0.2*spread`, supports `highlight=1` (amber border + `★` peak badge), `stamp=0|1`, `max_bytes` JPEG quality step-down, adaptive static frame reduction (`adaptive=1`), smaller canvas for 1–2 frames (`672×378` / `756×420`), and exact 42px grid token estimation (`544×544` floor, `1024` cap).
- **Live Companion Pace Presets & 3 Stop-Loss Valves**: Added `calm / normal / dense / game` pace presets (`watch_pace`) and 3 anti-disturbance valves (3s post-TTS speech pacing, unacked auto-pause at 3 wakes, 30-wake session cap). Added `GET /frame/meta` endpoint.
- **Visual Region Drag-Selector (`POST /region`)**: Drag on the floating dock preview to save a normalized `[rx, ry, rw, rh]` region (`watch_region`) with one-click 「🎞️ 拼图」 and 「🎯 全屏」 controls. Persistent region is strictly opt-in (`use_region=1`).
- **Window-Bound Privacy Lifecycle & Anti-Fight Cooldown**: Restored `close_window_shutdown_gateway=true` ("window visible = service running"), shared BOM-tolerant cooldown state at `~/.speakdock/user-closed.json`, tiered backoff + 2/10min auto-open cap, explicit `open_window=1` for `/frame` popup, SSE `gateway_stopping` on window close, 10-minute headless idle auto-shutdown, and `/health` observability fields (`window_visible`, `user_closed_at`, `auto_open_count`, `asr_models_ok`).
- **MCP Bridge Upgrades (`speakdock-mcp`)**: `sense_frame` now supports `span`, `highlight`, `stamp`, `use_region`, `adaptive`, `max_bytes`, `open_window`; `sense_say` adds `leave: true` to clear the yellow status dot immediately on session exit.

### Fixed
- **Audio & Voice**: Lowered default `rms_floor` from `0.042` to `0.030` to stop dropping quiet speech; added multi-path ASR model resolution (`SENSE_ASR_MODELS` + fallback dirs) and disabled mic button with clear guidance when models are missing.
- **Status Dot Accuracy**: Distinguished `idle` timeout exits (25s reconnect grace) from active message turns (180s thinking grace) so hosts exiting voice mode no longer stay yellow for 3 minutes.
- **Frame Query Ergonomics**: Passing `frames > 1` without `pack` now automatically defaults to `pack=grid`; bootstrap first ring frame no longer sets `diff=1.0`.
- **Single-Instance Startup**: `start-gateway.ps1` now cleans up stale `gateway.py` processes before starting so only one gateway instance runs at a time.

## [0.5.0] - 2026-11-30

### Added
- **Cross-Host Local Gateway (`127.0.0.1:8780`)**: Silero VAD + Paraformer int8 local ASR, 20ms barge-in, multi-engine TTS (Edge Neural / SAPI local / Volcengine ICL clone / voxd 8767).
- **Floating Dock UI (`/ui`)**: Translucent always-on-top window with multi-select target routing, 3-state status dots (listening / busy / offline), SSE auto-reconnect, Ctrl+V / drag-and-drop image upload with Pillow auto-compression, and close-window auto-shutdown.
- **Unified YAML Configuration (`config.yml`)**: 35 tunable parameters organized into 6 groups, editable in-app via the "All Parameters" tree or external editor.
- **DSH Plugin & npm Package**: Added `package.json`, `cordis.patch.yml`, `icon.svg`, and standalone `speakdock-mcp` npm package (`npx -y speakdock-mcp`) with 8 MCP tools (`sense_wait`, `sense_say`, `sense_record`, `sense_state`, `sense_open_window`, `sense_window_style`, `sense_view_upload`, `sense_frame`).
- **SurfCore Multi-Session Support**: Configurable bridge URL and target session picker (default owner private / custom private / group chats).
- **Security Hardening**: Strict same-origin CORS with HTTP `403` rejection on cross-origin browser requests; isolated credentials in `volc_voices.json`.
- **Update & Release Tooling**: Added `gateway/scripts/update.ps1` for one-click user upgrades and `scripts/bump-version.ps1` for synchronized version bumps.
