---
name: sense-companion
description: Use when the user wants to open the standalone voice & screen companion side pane, start a single-turn voice conversation loop (zero main-chat spam), look at their screen, speak aloud, or switch audio devices/active target on the local Sense Gateway.
---

# Sense Companion Skill

Operate the shared local Sense Gateway (`http://127.0.0.1:8780`) through the `sense-companion` MCP server.

## Standalone Voice Loop (Zero Main-Chat Spam)

1. Call `open_companion` to open the side-pane chat bubble window.
2. When entering voice mode (`[启动独立语音陪看会话]` or user request), run a single-turn loop:
   - Call `sense_wait_input` to block until the user speaks into the headset mic, types in the side-pane box, or triggers an active screen change.
   - Respond explicitly with `sense_speak` (`text`: 15–60 chars concise speech for TTS; `display_text`: up to 600 chars shown in the side-pane bubble).
   - Immediately call `sense_wait_input` again until `[语音会话已结束]` or `[退出意图]`.
   - On `[静默超时]`, stay silent (do not call `sense_speak`) and call `sense_wait_input` again if the mic is still on.

## Other Tools

- `sense_grab_screen`: Capture a single frame or 3-frame strip when needed manually.
- `sense_stop_speaking`: Immediately stop TTS playback.
- `sense_mic_control` / `sense_watch_control` / `sense_status`: Control mic, watcher, or inspect health/devices.
