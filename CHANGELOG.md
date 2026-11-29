# Changelog

All notable changes to **SpeakDock** will be documented in this file.

## [0.5.0] - 2026-11-30

### Added
- **Cross-Host Local Gateway (`127.0.0.1:8780`)**: Silero VAD + Paraformer int8 local ASR, 20ms barge-in, multi-engine TTS (Edge Neural / SAPI local / Volcengine ICL clone / voxd 8767).
- **Floating Dock UI (`/ui`)**: Translucent always-on-top window with multi-select target routing, 3-state status dots (listening / busy / offline), SSE auto-reconnect, Ctrl+V / drag-and-drop image upload with Pillow auto-compression, and close-window auto-shutdown.
- **Unified YAML Configuration (`config.yml`)**: 35 tunable parameters organized into 6 groups, editable in-app via the "All Parameters" tree or external editor.
- **DSH Plugin & npm Package**: Added `package.json`, `cordis.patch.yml`, `icon.svg`, and standalone `speakdock-mcp` npm package (`npx -y speakdock-mcp`) with 8 MCP tools (`sense_wait`, `sense_say`, `sense_record`, `sense_state`, `sense_open_window`, `sense_window_style`, `sense_view_upload`, `sense_frame`).
- **SurfCore Multi-Session Support**: Configurable bridge URL and target session picker (default owner private / custom private / group chats).
- **Security Hardening**: Strict same-origin CORS with HTTP `403` rejection on cross-origin browser requests; isolated credentials in `volc_voices.json`.
- **Update & Release Tooling**: Added `gateway/scripts/update.ps1` for one-click user upgrades and `scripts/bump-version.ps1` for synchronized version bumps.
