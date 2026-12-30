"""MCP Server for HexChat MCP Bridge.

Connects to the local authenticated HTTP/JSON bridge running inside HexChat
(hexchat_mcp_bridge.py) and exposes tools for managing servers/channels,
sending/receiving text messages, and sending/receiving DCC file transfers.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

from mcp.server.mcpserver import MCPServer

mcp = MCPServer(
    "hexchat",
    instructions=(
        "Bridge to the user's running HexChat IRC client. "
        "Use hexchat_status first to verify connection and see active networks/channels. "
        "Use hexchat_get_messages with since_id to poll for new incoming/outgoing messages. "
        "Use hexchat_dcc_list and hexchat_dcc_events to monitor DCC file transfers."
    ),
)


def _load_bridge_config() -> tuple[str, str]:
    """Return (base_url, token) from env vars or %APPDATA%\\HexChat\\mcp_bridge.json."""
    env_url = os.environ.get("HEXCHAT_MCP_URL", "").strip().rstrip("/")
    env_token = os.environ.get("HEXCHAT_MCP_TOKEN", "").strip()
    if env_url and env_token:
        return env_url, env_token

    appdata = os.environ.get("APPDATA") or str(Path.home())
    config_candidates = [
        Path(os.environ["HEXCHAT_MCP_CONFIG"]) if os.environ.get("HEXCHAT_MCP_CONFIG") else None,
        Path(appdata) / "HexChat" / "mcp_bridge.json",
    ]
    for cfg_path in config_candidates:
        if cfg_path and cfg_path.is_file():
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            url = env_url or str(data["url"]).rstrip("/")
            token = env_token or str(data["token"])
            return url, token

    raise RuntimeError(
        "HexChat MCP bridge config not found. Make sure HexChat is running with "
        "hexchat_mcp_bridge.py loaded in %APPDATA%\\HexChat\\addons\\ "
        "(expected %APPDATA%\\HexChat\\mcp_bridge.json)."
    )


def _rpc(action: str, params: Optional[dict[str, Any]] = None, timeout: float = 15.0) -> Any:
    base_url, token = _load_bridge_config()
    url = f"{base_url}/rpc"
    body = json.dumps({"action": action, "params": params or {}}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            err_msg = json.loads(raw).get("error", raw)
        except Exception:
            err_msg = raw
        raise RuntimeError(f"HexChat bridge error ({exc.code}): {err_msg}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"Could not connect to HexChat MCP bridge at {base_url}: {exc.reason}. "
            "Ensure HexChat is running and hexchat_mcp_bridge.py is loaded."
        ) from exc

    if not payload.get("ok"):
        raise RuntimeError(f"HexChat bridge action '{action}' failed: {payload.get('error')}")
    return payload.get("result")


@mcp.tool()
def hexchat_status() -> dict[str, Any]:
    """Check connection to HexChat and return active network, channel, nick, DCC directory, and buffer stats."""
    return _rpc("status")


@mcp.tool()
def hexchat_list_channels(network: Optional[str] = None) -> dict[str, Any]:
    """List all open HexChat server tabs, channels, and private message dialogs.

    Args:
        network: Optional network or server hostname filter.
    """
    return _rpc("list_channels", {"network": network})


@mcp.tool()
def hexchat_list_users(channel: str, network: Optional[str] = None) -> dict[str, Any]:
    """List users currently in a given IRC channel.

    Args:
        channel: Channel name (e.g. '#python').
        network: Optional network or server hostname if connected to multiple networks.
    """
    return _rpc("list_users", {"channel": channel, "network": network})


@mcp.tool()
def hexchat_connect_server(
    host: str,
    port: Optional[int] = None,
    ssl: bool = True,
    password: Optional[str] = None,
    new_tab: bool = True,
) -> dict[str, Any]:
    """Connect HexChat to an IRC server.

    Args:
        host: Server hostname or address (e.g. 'irc.libera.chat').
        port: Optional port number (e.g. 6697 for SSL).
        ssl: Whether to use TLS/SSL (default True).
        password: Optional server password.
        new_tab: Open the connection in a new server tab (default True).
    """
    return _rpc(
        "connect",
        {"host": host, "port": port, "ssl": ssl, "password": password, "new_tab": new_tab},
    )


@mcp.tool()
def hexchat_join_channel(
    channel: str,
    network: Optional[str] = None,
    key: Optional[str] = None,
) -> dict[str, Any]:
    """Join an IRC channel on the specified network or currently active server.

    Args:
        channel: Channel name to join (e.g. '#hexchat').
        network: Optional network name or server hostname.
        key: Optional channel password/key.
    """
    return _rpc("join_channel", {"channel": channel, "network": network, "key": key})


@mcp.tool()
def hexchat_part_channel(
    channel: str,
    network: Optional[str] = None,
    reason: Optional[str] = None,
) -> dict[str, Any]:
    """Leave (part) an IRC channel.

    Args:
        channel: Channel name to leave.
        network: Optional network name or server hostname.
        reason: Optional part reason message.
    """
    return _rpc("part_channel", {"channel": channel, "network": network, "reason": reason})


@mcp.tool()
def hexchat_send_message(
    target: str,
    message: str,
    network: Optional[str] = None,
    action: bool = False,
    notice: bool = False,
) -> dict[str, Any]:
    """Send a text message, /me action, or notice to a channel or user nick.

    Args:
        target: Channel name (e.g. '#general') or user nickname.
        message: Text to send (multi-line messages are sent line by line).
        network: Optional network name or server hostname.
        action: If True, send as a /me CTCP ACTION.
        notice: If True, send as an IRC NOTICE.
    """
    return _rpc(
        "send_message",
        {
            "target": target,
            "message": message,
            "network": network,
            "action": action,
            "notice": notice,
        },
    )


@mcp.tool()
def hexchat_get_messages(
    since_id: int = 0,
    channel: Optional[str] = None,
    network: Optional[str] = None,
    nick: Optional[str] = None,
    event: Optional[str] = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Retrieve buffered incoming and outgoing IRC messages from HexChat.

    Returns `{messages, count, latest_id}`. Pass `latest_id` as `since_id` on subsequent calls
    to receive only new messages.

    Args:
        since_id: Return only messages with id > since_id (0 returns the most recent `limit`).
        channel: Optional exact channel/dialog filter.
        network: Optional network or server filter.
        nick: Optional sender nick filter.
        event: Optional event type filter (e.g. 'channel_message', 'private_message', 'your_message').
        limit: Maximum number of messages to return (1..500, default 50).
    """
    return _rpc(
        "get_messages",
        {
            "since_id": since_id,
            "channel": channel,
            "network": network,
            "nick": nick,
            "event": event,
            "limit": limit,
        },
    )


@mcp.tool()
def hexchat_send_command(
    command: str,
    channel: Optional[str] = None,
    network: Optional[str] = None,
) -> dict[str, Any]:
    """Execute a raw HexChat command (with or without leading '/') in a target context.

    Args:
        command: HexChat command string (e.g. 'WHOIS someuser' or 'NICK newnick').
        channel: Optional channel context.
        network: Optional network or server context.
    """
    return _rpc("send_command", {"command": command, "channel": channel, "network": network})


@mcp.tool()
def hexchat_dcc_list() -> dict[str, Any]:
    """List current DCC file transfers and chats with status, speed (bytes/sec), progress, and paths."""
    return _rpc("dcc_list")


@mcp.tool()
def hexchat_dcc_send(
    nick: str,
    file_path: str,
    network: Optional[str] = None,
    passive: bool = False,
) -> dict[str, Any]:
    """Initiate a DCC SEND file transfer to an IRC user.

    Args:
        nick: Target user's nickname.
        file_path: Path to an existing local file to send.
        network: Optional network name or server hostname.
        passive: If True, use passive/reverse DCC (DCC PSEND), useful behind NAT/firewalls.
    """
    return _rpc(
        "dcc_send",
        {"nick": nick, "file_path": file_path, "network": network, "passive": passive},
    )


@mcp.tool()
def hexchat_dcc_receive(
    nick: str,
    filename: Optional[str] = None,
    network: Optional[str] = None,
    resume: bool = False,
) -> dict[str, Any]:
    """Accept (or resume) an incoming DCC file transfer offer.

    Args:
        nick: Nickname of the user offering the file.
        filename: Optional filename to accept (omit to accept the first pending offer from nick).
        network: Optional network name or server hostname.
        resume: If True, send DCC RESUME instead of starting from byte 0.
    """
    return _rpc(
        "dcc_get",
        {"nick": nick, "filename": filename, "network": network, "resume": resume},
    )


@mcp.tool()
def hexchat_dcc_close(
    nick: str,
    transfer_type: str = "get",
    filename: Optional[str] = None,
    network: Optional[str] = None,
) -> dict[str, Any]:
    """Close or abort a DCC file transfer or chat session.

    Args:
        nick: Nickname associated with the transfer.
        transfer_type: One of 'get', 'recv', 'send', or 'chat'.
        filename: Optional filename if multiple transfers exist with the same nick.
        network: Optional network name or server hostname.
    """
    return _rpc(
        "dcc_close",
        {"type": transfer_type, "nick": nick, "filename": filename, "network": network},
    )


@mcp.tool()
def hexchat_dcc_events(since_id: int = 0, limit: int = 50) -> dict[str, Any]:
    """Retrieve buffered DCC lifecycle events (offers, connects, completions, failures, aborts).

    Args:
        since_id: Return only events with id > since_id (0 returns the most recent `limit`).
        limit: Maximum number of events to return (1..200, default 50).
    """
    return _rpc("dcc_events", {"since_id": since_id, "limit": limit})


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
