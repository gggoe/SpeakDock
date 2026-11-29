# speakdock-mcp

Official MCP stdio server for **[SpeakDock](https://github.com/gggoe/SpeakDock)** — cross-host local live voice & screen companion gateway (`127.0.0.1:8780`).

## Usage

```json
{
  "mcpServers": {
    "sense": {
      "command": "npx",
      "args": ["-y", "speakdock-mcp@latest"],
      "env": {
        "SENSE_GATEWAY_URL": "http://127.0.0.1:8780",
        "SENSE_TARGET": "dsh"
      }
    }
  }
}
```

## Tools (8)

- `sense_wait` — Wait for next user voice/text message
- `sense_say` — Speak aloud via gateway TTS & sync to floating dock (`source` selectable)
- `sense_record` — Append assistant message to dock without speaking
- `sense_state` — Inspect local gateway health (mic/ASR/TTS/screen)
- `sense_open_window` — Open SpeakDock floating window
- `sense_window_style` — Adjust window topmost & opacity
- `sense_view_upload` — Secure read-only view of user-uploaded images from `/uploads/`
- `sense_frame` — Capture compressed screen frame on demand

Full setup guide: https://github.com/gggoe/SpeakDock
