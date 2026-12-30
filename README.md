# HexChat MCP Bridge

A two-part bridge connecting an MCP client (such as Antigravity) to a running **HexChat** instance:

1. **HexChat Add-on** (`addon/hexchat_mcp_bridge.py`)
   - Pure Python 3.8+ standard library (compatible with HexChat 2.16.2's `hcpython3.dll` on Windows).
   - Runs an authenticated localhost HTTP/JSON server on `127.0.0.1:47891`.
   - Writes connection info (URL + bearer token + PID) to `%APPDATA%\HexChat\mcp_bridge.json`.
   - Executes all `hexchat.*` API calls safely on HexChat's main thread via `hexchat.hook_timer(50, ...)`.
   - Buffers incoming/outgoing messages (2000 ring buffer) and DCC events (500 ring buffer).
   - Adds `/mcpbridge [status|token|restart]` inside HexChat.

2. **MCP Server** (`server/hexchat_mcp_server.py`)
   - Stdio MCP server built with `mcp` (`MCPServer`, v2.x).
   - Auto-discovers the running bridge from `%APPDATA%\HexChat\mcp_bridge.json`.
   - Exposes tools:
     - `hexchat_status`, `hexchat_list_channels`, `hexchat_list_users`
     - `hexchat_connect_server`, `hexchat_join_channel`, `hexchat_part_channel`
     - `hexchat_send_message`, `hexchat_get_messages`, `hexchat_send_command`
     - `hexchat_dcc_list`, `hexchat_dcc_send`, `hexchat_dcc_receive`, `hexchat_dcc_close`, `hexchat_dcc_events`

## HexChat 2.16.2 Windows Python Requirement

On Windows, HexChat 2.16.2's `hcpython3.dll` specifically links against **`python38.dll`** (64-bit Python 3.8). Ensure Python 3.8 (x64) is installed and its directory containing `python38.dll` is on `PATH` before launching HexChat.

## Installation

1. Copy `addon/hexchat_mcp_bridge.py` into `%APPDATA%\HexChat\addons\`.
2. Restart HexChat (or run `/py load hexchat_mcp_bridge.py`). On Windows, you can use `launch_hexchat.bat` to scope Python 3.8 to the HexChat process:
   ```bat
   launch_hexchat.bat [python38_dir] [hexchat_exe]
   ```
   Defaults: `%APPDATA%\uv\python\cpython-3.8-windows-x86_64-none` and `%ProgramFiles%\HexChat\hexchat.exe`.
3. Verify inside HexChat with `/mcpbridge status`.

## Antigravity MCP Config Example

Add to your MCP config (`~/.gemini/antigravity/mcp_config.json`):

```json
{
  "mcpServers": {
    "hexchat": {
      "command": "uv",
      "args": [
        "run",
        "--directory",
        "<path-to-hexchat-mcp>",
        "python",
        "-m",
        "server.hexchat_mcp_server"
      ]
    }
  }
}
```
