# Universal Sense MCP Shell（任意 AI Agent 5 分钟接入语音陪看）

零 npm 依赖（仅需 Node.js >= 20），适用于 **Claude Code / Cursor / Codex / Windsurf / DSH / Antigravity** 等任何支持标准 MCP 的 AI 系统。

## 接入方式（示例：给 Claude Code / Cursor 接入）

在宿主的 MCP 配置中加入 1 段即可（修改 `SENSE_HOST_*` 环境变量即可自定义名字、头像、颜色与句首呼唤别名）：

```json
{
  "mcpServers": {
    "sense-voice": {
      "command": "node",
      "args": ["/path/to/live-voice-mcp/plugins/universal-mcp/sense-mcp.mjs"],
      "env": {
        "SENSE_GATEWAY_URL": "http://127.0.0.1:8780",
        "SENSE_HOST_ID": "claude",
        "SENSE_HOST_NAME": "Claude",
        "SENSE_HOST_ICON": "🧡",
        "SENSE_HOST_COLOR": "#f97316",
        "SENSE_HOST_ALIASES": "claude,克劳德,小克"
      }
    }
  }
}
```

启动后自动向本机 `http://127.0.0.1:8780/hosts/register` 注册：
- 半透明陪看浮窗自动长出 `● 🧡 Claude` 独立按钮、在麦绿灯与专属气泡颜色；
- 句首喊「克劳德 / Claude」自动把麦克风切过去，喊「你们俩 / 全员」多 AI 自动排播不互掐；
- 同一个宿主开新会话时自动通过 `client_id` 让旧会话静默下麦，杜绝抢麦；
- 默认严格锁定本机 `127.0.0.1`，不向局域网暴露。
