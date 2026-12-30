# HexChat MCP Bridge Add-on
# Compatible with Python 3.8+ (HexChat 2.16.2 Windows hcpython3.dll uses python38.dll)
# Standard library only — zero external dependencies required inside HexChat.

import collections
import datetime
import ipaddress
import json
import os
import queue
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    import hexchat
except ImportError:
    hexchat = None  # Allows syntax/unit testing outside HexChat

__module_name__ = "hexchat_mcp_bridge"
__module_version__ = "1.0.0"
__module_description__ = "Local HTTP/JSON bridge for connecting an MCP server to HexChat (channels, messages, DCC)"

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = int(os.environ.get("HEXCHAT_MCP_PORT", "47891"))
MAX_MESSAGES = 2000
MAX_DCC_EVENTS = 500
BRIDGE_TIMEOUT = 10.0

DCC_TYPE_MAP = {
    0: "send",
    1: "recv",
    2: "chatrecv",
    3: "chatsend",
}

DCC_STATUS_MAP = {
    0: "queued",
    1: "active",
    2: "failed",
    3: "done",
    4: "connecting",
    5: "aborted",
}

CHANNEL_TYPE_MAP = {
    1: "server",
    2: "channel",
    3: "dialog",
    4: "notice",
    5: "snotice",
}

MESSAGE_PRINT_EVENTS = (
    ("Channel Message", "channel_message", "in"),
    ("Channel Msg Hilight", "channel_hilight", "in"),
    ("Channel Action", "channel_action", "in"),
    ("Channel Action Hilight", "channel_action_hilight", "in"),
    ("Channel Notice", "channel_notice", "in"),
    ("Private Message", "private_message", "in"),
    ("Private Message to Dialog", "private_message", "in"),
    ("Private Action", "private_action", "in"),
    ("Private Action to Dialog", "private_action", "in"),
    ("Notice", "notice", "in"),
    ("Your Message", "your_message", "out"),
    ("Your Action", "your_action", "out"),
    ("Your Invitation", "your_invitation", "out"),
    ("Join", "join", "system"),
    ("Part", "part", "system"),
    ("Part with Reason", "part", "system"),
    ("Quit", "quit", "system"),
    ("Topic", "topic", "system"),
    ("Topic Change", "topic_change", "system"),
    ("Killed", "killed", "system"),
    ("Kick", "kick", "system"),
    ("Change Nick", "nick_change", "system"),
    ("Your Nick Changing", "nick_change", "out"),
    ("Invited", "invited", "in"),
    ("Connected", "connected", "system"),
    ("Disconnected", "disconnected", "system"),
)

DCC_PRINT_EVENTS = (
    ("DCC RECV Complete", "recv_complete"),
    ("DCC RECV Connect", "recv_connect"),
    ("DCC RECV Failed", "recv_failed"),
    ("DCC RECV Aborted", "recv_aborted"),
    ("DCC RECV File Open Error", "recv_file_open_error"),
    ("DCC SEND Offer", "send_offer"),
    ("DCC SEND Complete", "send_complete"),
    ("DCC SEND Connect", "send_connect"),
    ("DCC SEND Failed", "send_failed"),
    ("DCC SEND Aborted", "send_aborted"),
    ("DCC Malformed", "malformed"),
    ("DCC Offer", "offer"),
    ("DCC Offer Not Valid", "offer_invalid"),
    ("DCC Stall", "stall"),
    ("DCC Timeout", "timeout"),
    ("DCC Rename", "rename"),
    ("DCC Generic Offer", "generic_offer"),
    ("DCC Chat Connect", "chat_connect"),
    ("DCC Chat Abort", "chat_abort"),
    ("DCC Chat Failed", "chat_failed"),
    ("DCC Chat Offer", "chat_offer"),
    ("DCC Chat Reoffer", "chat_reoffer"),
    ("DCC Chat Offering", "chat_offering"),
    ("DCC Header", "header"),
    ("DCC Invalid CTCP", "invalid_ctcp"),
    ("DCC No Match", "no_match"),
)


def _utc_iso():
    return datetime.datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


def _strip_codes(text):
    if not isinstance(text, str):
        return ""
    if hexchat is not None:
        try:
            return hexchat.strip(text, -1, 7)
        except Exception:
            pass
    return text


def _get_config_path():
    if hexchat is not None:
        try:
            cfgdir = hexchat.get_info("configdir")
            if cfgdir:
                return os.path.join(cfgdir, "mcp_bridge.json")
        except Exception:
            pass
    appdata = os.environ.get("APPDATA", os.path.expanduser("~"))
    return os.path.join(appdata, "HexChat", "mcp_bridge.json")


def _addr32_to_ip(addr32):
    try:
        val = int(addr32) & 0xFFFFFFFF
        if val == 0:
            return ""
        return str(ipaddress.IPv4Address(val))
    except Exception:
        return ""


class BridgeState:
    def __init__(self, host, port):
        self.host = host
        self.port = port
        self.token = os.environ.get("HEXCHAT_MCP_TOKEN") or secrets.token_urlsafe(32)
        self.config_path = _get_config_path()
        self.cmd_queue = queue.Queue()
        self.messages = collections.deque(maxlen=MAX_MESSAGES)
        self.dcc_events = collections.deque(maxlen=MAX_DCC_EVENTS)
        self._msg_seq = 0
        self._dcc_seq = 0
        self.server = None
        self.server_thread = None
        self.timer_hook = None
        self.hooks = []
        self.running = False
        self.started_at = _utc_iso()

    def next_message(self, event_name, direction, word):
        self._msg_seq += 1
        ctx = hexchat.get_context()
        nick = _strip_codes(word[0]) if len(word) > 0 else ""
        text = ""
        if event_name in (
            "channel_message",
            "channel_hilight",
            "channel_action",
            "channel_action_hilight",
            "channel_notice",
            "private_message",
            "private_action",
            "notice",
            "your_message",
            "your_action",
        ):
            text = _strip_codes(word[1]) if len(word) > 1 else ""
        elif event_name in ("part", "quit"):
            text = _strip_codes(word[2]) if len(word) > 2 else ""
        elif event_name in ("topic", "topic_change"):
            text = _strip_codes(word[1]) if len(word) > 1 else ""
        elif event_name == "kick":
            kicker = _strip_codes(word[0]) if len(word) > 0 else ""
            kicked = _strip_codes(word[1]) if len(word) > 1 else ""
            chan = _strip_codes(word[2]) if len(word) > 2 else ""
            reason = _strip_codes(word[3]) if len(word) > 3 else ""
            nick = kicker
            text = "kicked {0} from {1}: {2}".format(kicked, chan, reason).strip()
        elif event_name == "nick_change":
            new_nick = _strip_codes(word[1]) if len(word) > 1 else ""
            text = "{0} -> {1}".format(nick, new_nick)
        elif event_name == "join":
            text = "{0} joined".format(nick)
        elif event_name == "invited":
            chan = _strip_codes(word[0]) if len(word) > 0 else ""
            by = _strip_codes(word[1]) if len(word) > 1 else ""
            nick = by
            text = "invited to {0} by {1}".format(chan, by)
        elif event_name == "your_invitation":
            target = _strip_codes(word[0]) if len(word) > 0 else ""
            chan = _strip_codes(word[1]) if len(word) > 1 else ""
            text = "invited {0} to {1}".format(target, chan)
        else:
            text = " ".join(_strip_codes(w) for w in word if w)

        entry = {
            "id": self._msg_seq,
            "timestamp": _utc_iso(),
            "network": ctx.get_info("network") or "",
            "server": ctx.get_info("server") or "",
            "channel": ctx.get_info("channel") or "",
            "event": event_name,
            "direction": direction,
            "nick": nick,
            "text": text,
        }
        self.messages.append(entry)

    def next_dcc_event(self, event_name, word):
        self._dcc_seq += 1
        ctx = hexchat.get_context()
        entry = {
            "id": self._dcc_seq,
            "timestamp": _utc_iso(),
            "network": ctx.get_info("network") or "",
            "server": ctx.get_info("server") or "",
            "event": event_name,
            "args": [_strip_codes(w) for w in word],
        }
        self.dcc_events.append(entry)

    def write_config(self):
        data = {
            "host": self.host,
            "port": self.port,
            "url": "http://{0}:{1}".format(self.host, self.port),
            "token": self.token,
            "pid": os.getpid(),
            "version": __module_version__,
            "started_at": self.started_at,
        }
        parent = os.path.dirname(self.config_path)
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)
        tmp = self.config_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, self.config_path)

    def remove_config(self):
        try:
            if os.path.isfile(self.config_path):
                with open(self.config_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if data.get("pid") == os.getpid():
                    os.remove(self.config_path)
        except Exception:
            pass

    def call_on_main(self, action, params, timeout=BRIDGE_TIMEOUT):
        if not self.running:
            raise RuntimeError("Bridge is shutting down")
        evt = threading.Event()
        holder = {}
        self.cmd_queue.put((action, params or {}, evt, holder))
        if not evt.wait(timeout=timeout):
            raise TimeoutError("Timed out waiting for HexChat main thread ({0})".format(action))
        if "error" in holder:
            raise holder["error"]
        return holder.get("result")


STATE = None


def _find_target_context(params):
    server = (params.get("server") or params.get("network") or "").strip() or None
    channel = (params.get("channel") or "").strip() or None

    if server or channel:
        ctx = hexchat.find_context(server=server, channel=channel)
        if ctx is not None:
            return ctx
        # Match by network name if server didn't match hostname directly
        channels = hexchat.get_list("channels") or []
        for item in channels:
            net = item.network or ""
            srv = item.server or ""
            ch = item.channel or ""
            server_ok = (not server) or (server.lower() in (net.lower(), srv.lower()))
            channel_ok = (not channel) or (channel.lower() == ch.lower())
            if server_ok and channel_ok:
                return item.context
        if server and not channel:
            for item in channels:
                net = item.network or ""
                srv = item.server or ""
                if server.lower() in (net.lower(), srv.lower()):
                    return item.context
    return hexchat.get_context()


def _serialize_dcc_item(item):
    pos_low = int(getattr(item, "pos", 0) or 0) & 0xFFFFFFFF
    pos_high = int(getattr(item, "poshigh", 0) or 0) & 0xFFFFFFFF
    pos_total = (pos_high << 32) | pos_low
    size_val = int(getattr(item, "size", 0) or 0)
    if size_val < 0:
        size_val = 0
    # HexChat 2.16.2 may expose sizehigh on some builds
    size_high = int(getattr(item, "sizehigh", 0) or 0) & 0xFFFFFFFF
    if size_high:
        size_val = (size_high << 32) | (size_val & 0xFFFFFFFF)
    dcc_type = int(getattr(item, "type", -1))
    dcc_status = int(getattr(item, "status", -1))
    return {
        "file": getattr(item, "file", "") or "",
        "destfile": getattr(item, "destfile", "") or "",
        "nick": getattr(item, "nick", "") or "",
        "ip": _addr32_to_ip(getattr(item, "address32", 0)),
        "port": int(getattr(item, "port", 0) or 0),
        "bytes_transferred": pos_total,
        "size": size_val,
        "cps": int(getattr(item, "cps", 0) or 0),
        "resume": int(getattr(item, "resume", 0) or 0),
        "type_code": dcc_type,
        "type": DCC_TYPE_MAP.get(dcc_type, "unknown"),
        "status_code": dcc_status,
        "status": DCC_STATUS_MAP.get(dcc_status, "unknown"),
    }


def _quote_irc_arg(value):
    s = str(value)
    if any(ch.isspace() for ch in s) and not (s.startswith('"') and s.endswith('"')):
        return '"{0}"'.format(s.replace('"', '\\"'))
    return s


def _handle_action_on_main(action, params):
    if action == "status":
        ctx = hexchat.get_context()
        channels = hexchat.get_list("channels") or []
        networks = sorted(set((c.network or c.server or "") for c in channels if (c.network or c.server)))
        return {
            "ok": True,
            "bridge_version": __module_version__,
            "hexchat_version": hexchat.get_info("version") or "",
            "host": STATE.host,
            "port": STATE.port,
            "started_at": STATE.started_at,
            "active_network": ctx.get_info("network") or "",
            "active_server": ctx.get_info("server") or "",
            "active_channel": ctx.get_info("channel") or "",
            "active_nick": ctx.get_info("nick") or "",
            "open_contexts": len(channels),
            "networks": networks,
            "buffered_messages": len(STATE.messages),
            "latest_message_id": STATE._msg_seq,
            "buffered_dcc_events": len(STATE.dcc_events),
            "latest_dcc_event_id": STATE._dcc_seq,
            "dcc_dir": hexchat.get_prefs("dcc_dir") or "",
            "dcc_completed_dir": hexchat.get_prefs("dcc_completed_dir") or "",
            "dcc_auto_recv": hexchat.get_prefs("dcc_auto_recv"),
        }

    if action == "list_channels":
        filter_server = (params.get("server") or params.get("network") or "").strip().lower()
        result = []
        for idx, item in enumerate(hexchat.get_list("channels") or []):
            net = item.network or ""
            srv = item.server or ""
            if filter_server and filter_server not in (net.lower(), srv.lower()):
                continue
            ctype = int(getattr(item, "type", 0) or 0)
            result.append({
                "index": idx,
                "network": net,
                "server": srv,
                "channel": item.channel or "",
                "type_code": ctype,
                "type": CHANNEL_TYPE_MAP.get(ctype, "other"),
                "users": int(getattr(item, "users", 0) or 0),
                "maxmodes": int(getattr(item, "maxmodes", 0) or 0),
                "flags": int(getattr(item, "flags", 0) or 0),
            })
        return {"channels": result}

    if action == "list_users":
        ctx = _find_target_context(params)
        if ctx is None:
            raise ValueError("Target context not found")
        users = []
        for item in ctx.get_list("users") or []:
            users.append({
                "nick": item.nick or "",
                "prefix": item.prefix or "",
                "host": item.host or "",
                "away": bool(getattr(item, "away", 0)),
                "realname": getattr(item, "realname", "") or "",
                "account": getattr(item, "account", "") or "",
            })
        return {
            "network": ctx.get_info("network") or "",
            "server": ctx.get_info("server") or "",
            "channel": ctx.get_info("channel") or "",
            "users": users,
        }

    if action == "connect":
        host = (params.get("host") or "").strip()
        if not host:
            raise ValueError("Missing required parameter: host")
        port = params.get("port")
        use_ssl = bool(params.get("ssl", True))
        password = params.get("password") or ""
        new_tab = bool(params.get("new_tab", True))
        cmd = "newserver" if new_tab else "server"
        parts = [cmd]
        if use_ssl:
            parts.append("-ssl")
        parts.append(host)
        if port:
            parts.append(str(int(port)))
        if password:
            parts.append(password)
        hexchat.command(" ".join(parts))
        return {"ok": True, "command": " ".join(parts[:3]) + (" ..." if password else "")}

    if action == "join_channel":
        channel = (params.get("channel") or "").strip()
        if not channel:
            raise ValueError("Missing required parameter: channel")
        key = (params.get("key") or "").strip()
        ctx = _find_target_context({"server": params.get("server"), "network": params.get("network")})
        if ctx is None:
            ctx = hexchat.get_context()
        cmd = "JOIN {0}".format(channel)
        if key:
            cmd += " {0}".format(key)
        ctx.command(cmd)
        return {
            "ok": True,
            "network": ctx.get_info("network") or "",
            "server": ctx.get_info("server") or "",
            "channel": channel,
        }

    if action == "part_channel":
        channel = (params.get("channel") or "").strip()
        if not channel:
            raise ValueError("Missing required parameter: channel")
        reason = (params.get("reason") or "").strip()
        ctx = _find_target_context({
            "server": params.get("server"),
            "network": params.get("network"),
            "channel": channel,
        })
        if ctx is None:
            raise ValueError("Channel context not found: {0}".format(channel))
        cmd = "PART {0}".format(channel)
        if reason:
            cmd += " {0}".format(reason)
        ctx.command(cmd)
        return {"ok": True, "channel": channel}

    if action == "send_message":
        target = (params.get("target") or params.get("channel") or "").strip()
        text = params.get("message")
        if text is None:
            text = params.get("text")
        if not target:
            raise ValueError("Missing required parameter: target")
        if text is None or str(text) == "":
            raise ValueError("Missing required parameter: message")
        text = str(text)
        is_action = bool(params.get("action", False))
        is_notice = bool(params.get("notice", False))
        ctx = _find_target_context({
            "server": params.get("server"),
            "network": params.get("network"),
            "channel": target,
        })
        if ctx is None:
            ctx = _find_target_context({"server": params.get("server"), "network": params.get("network")})
        if ctx is None:
            ctx = hexchat.get_context()

        lines = text.splitlines() or [text]
        sent_count = 0
        for line in lines:
            if not line:
                continue
            if is_action:
                if (ctx.get_info("channel") or "").lower() == target.lower():
                    ctx.command("ME {0}".format(line))
                else:
                    ctx.command("QUOTE PRIVMSG {0} :\x01ACTION {1}\x01".format(target, line))
            elif is_notice:
                ctx.command("NOTICE {0} {1}".format(target, line))
            else:
                ctx.command("MSG {0} {1}".format(target, line))
            sent_count += 1
        return {
            "ok": True,
            "network": ctx.get_info("network") or "",
            "server": ctx.get_info("server") or "",
            "target": target,
            "lines_sent": sent_count,
        }

    if action == "send_command":
        command = (params.get("command") or "").strip()
        if not command:
            raise ValueError("Missing required parameter: command")
        if command.startswith("/"):
            command = command[1:]
        ctx = _find_target_context({
            "server": params.get("server"),
            "network": params.get("network"),
            "channel": params.get("channel"),
        })
        if ctx is None:
            ctx = hexchat.get_context()
        ctx.command(command)
        return {
            "ok": True,
            "network": ctx.get_info("network") or "",
            "server": ctx.get_info("server") or "",
            "channel": ctx.get_info("channel") or "",
            "command": command,
        }

    if action == "get_messages":
        since_id = int(params.get("since_id", 0) or 0)
        limit = max(1, min(int(params.get("limit", 50) or 50), 500))
        channel_f = (params.get("channel") or "").strip().lower()
        net_f = (params.get("network") or params.get("server") or "").strip().lower()
        nick_f = (params.get("nick") or "").strip().lower()
        event_f = (params.get("event") or "").strip().lower()

        matched = []
        for msg in STATE.messages:
            if msg["id"] <= since_id:
                continue
            if channel_f and msg["channel"].lower() != channel_f:
                continue
            if net_f and net_f not in (msg["network"].lower(), msg["server"].lower()):
                continue
            if nick_f and msg["nick"].lower() != nick_f:
                continue
            if event_f and msg["event"].lower() != event_f:
                continue
            matched.append(msg)

        if since_id > 0:
            items = matched[:limit]
        else:
            items = matched[-limit:]
        return {
            "messages": items,
            "count": len(items),
            "latest_id": STATE._msg_seq,
        }

    if action == "dcc_list":
        transfers = [_serialize_dcc_item(item) for item in (hexchat.get_list("dcc") or [])]
        return {
            "transfers": transfers,
            "count": len(transfers),
            "dcc_dir": hexchat.get_prefs("dcc_dir") or "",
        }

    if action == "dcc_send":
        nick = (params.get("nick") or "").strip()
        file_path = (params.get("file_path") or "").strip()
        passive = bool(params.get("passive", False))
        if not nick:
            raise ValueError("Missing required parameter: nick")
        if not file_path:
            raise ValueError("Missing required parameter: file_path")
        abs_path = os.path.abspath(os.path.expanduser(file_path))
        if not os.path.isfile(abs_path):
            raise FileNotFoundError("File not found: {0}".format(abs_path))
        ctx = _find_target_context({
            "server": params.get("server"),
            "network": params.get("network"),
            "channel": params.get("channel"),
        })
        if ctx is None:
            ctx = hexchat.get_context()
        if passive:
            cmd = "DCC PSEND {0} {1}".format(nick, _quote_irc_arg(abs_path))
        else:
            cmd = "DCC SEND {0} {1}".format(nick, _quote_irc_arg(abs_path))
        ctx.command(cmd)
        return {
            "ok": True,
            "nick": nick,
            "file_path": abs_path,
            "file_size": os.path.getsize(abs_path),
            "passive": passive,
            "network": ctx.get_info("network") or "",
            "server": ctx.get_info("server") or "",
        }

    if action == "dcc_get":
        nick = (params.get("nick") or "").strip()
        filename = (params.get("filename") or "").strip()
        resume = bool(params.get("resume", False))
        if not nick:
            raise ValueError("Missing required parameter: nick")
        ctx = _find_target_context({
            "server": params.get("server"),
            "network": params.get("network"),
        })
        if ctx is None:
            ctx = hexchat.get_context()
        verb = "RESUME" if resume else "GET"
        cmd = "DCC {0} {1}".format(verb, nick)
        if filename:
            cmd += " {0}".format(_quote_irc_arg(filename))
        ctx.command(cmd)
        return {
            "ok": True,
            "action": verb.lower(),
            "nick": nick,
            "filename": filename,
            "dcc_dir": hexchat.get_prefs("dcc_dir") or "",
        }

    if action == "dcc_close":
        dcc_type = (params.get("type") or "get").strip().lower()
        nick = (params.get("nick") or "").strip()
        filename = (params.get("filename") or "").strip()
        if dcc_type not in ("get", "recv", "send", "chat"):
            raise ValueError("type must be one of: get, recv, send, chat")
        if dcc_type == "recv":
            dcc_type = "get"
        if not nick:
            raise ValueError("Missing required parameter: nick")
        ctx = _find_target_context({
            "server": params.get("server"),
            "network": params.get("network"),
        })
        if ctx is None:
            ctx = hexchat.get_context()
        cmd = "DCC CLOSE {0} {1}".format(dcc_type.upper(), nick)
        if filename:
            cmd += " {0}".format(_quote_irc_arg(filename))
        ctx.command(cmd)
        return {"ok": True, "type": dcc_type, "nick": nick, "filename": filename}

    if action == "dcc_events":
        since_id = int(params.get("since_id", 0) or 0)
        limit = max(1, min(int(params.get("limit", 50) or 50), 200))
        matched = [e for e in STATE.dcc_events if e["id"] > since_id]
        items = matched[:limit] if since_id > 0 else matched[-limit:]
        return {
            "events": items,
            "count": len(items),
            "latest_id": STATE._dcc_seq,
        }

    raise ValueError("Unknown action: {0}".format(action))


def _drain_queue(_userdata):
    if STATE is None:
        return False
    # Drain up to 25 queued commands per 50ms tick
    for _ in range(25):
        try:
            action, params, evt, holder = STATE.cmd_queue.get_nowait()
        except queue.Empty:
            break
        try:
            holder["result"] = _handle_action_on_main(action, params)
        except Exception as exc:
            holder["error"] = exc
        finally:
            evt.set()
    return True


class _BridgeHTTPHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        # Suppress stderr logging inside HexChat
        pass

    def _send_json(self, status_code, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _check_auth(self):
        auth = self.headers.get("Authorization", "")
        expected = "Bearer {0}".format(STATE.token)
        if not auth or not secrets.compare_digest(auth, expected):
            self._send_json(401, {"error": "Unauthorized"})
            return False
        return True

    def do_GET(self):
        if self.path == "/health":
            if not self._check_auth():
                return
            try:
                res = STATE.call_on_main("status", {})
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(500, {"error": str(exc)})
            return
        self._send_json(404, {"error": "Not found"})

    def do_POST(self):
        if self.path != "/rpc":
            self._send_json(404, {"error": "Not found"})
            return
        if not self._check_auth():
            return
        try:
            content_length = int(self.headers.get("Content-Length", "0"))
            if content_length < 0 or content_length > 2 * 1024 * 1024:
                self._send_json(400, {"error": "Invalid Content-Length"})
                return
            raw = self.rfile.read(content_length) if content_length else b"{}"
            req = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            self._send_json(400, {"error": "Invalid JSON: {0}".format(exc)})
            return

        action = req.get("action")
        params = req.get("params") or {}
        if not isinstance(action, str) or not action:
            self._send_json(400, {"error": "Missing action"})
            return
        if not isinstance(params, dict):
            self._send_json(400, {"error": "params must be an object"})
            return

        try:
            result = STATE.call_on_main(action, params)
            self._send_json(200, {"ok": True, "result": result})
        except (ValueError, FileNotFoundError) as exc:
            self._send_json(400, {"ok": False, "error": str(exc)})
        except TimeoutError as exc:
            self._send_json(504, {"ok": False, "error": str(exc)})
        except Exception as exc:
            self._send_json(500, {"ok": False, "error": str(exc)})


class _ReusableHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def _make_message_cb(event_name, direction):
    def _cb(word, _word_eol, _userdata):
        if STATE is not None:
            try:
                STATE.next_message(event_name, direction, word)
            except Exception:
                pass
        return hexchat.EAT_NONE
    return _cb


def _make_dcc_cb(event_name):
    def _cb(word, _word_eol, _userdata):
        if STATE is not None:
            try:
                STATE.next_dcc_event(event_name, word)
            except Exception:
                pass
        return hexchat.EAT_NONE
    return _cb


def _start_http_server(state):
    httpd = _ReusableHTTPServer((state.host, state.port), _BridgeHTTPHandler)
    state.port = httpd.server_address[1]
    state.server = httpd
    state.write_config()
    t = threading.Thread(target=httpd.serve_forever, name="hexchat-mcp-http", daemon=True)
    t.start()
    state.server_thread = t
    state.running = True


def _stop_http_server(state):
    state.running = False
    if state.server is not None:
        try:
            state.server.shutdown()
        except Exception:
            pass
        try:
            state.server.server_close()
        except Exception:
            pass
        state.server = None
    state.remove_config()


def _mcpbridge_cmd(word, _word_eol, _userdata):
    sub = word[1].lower() if len(word) > 1 else "status"
    if sub == "status":
        hexchat.prnt(
            "[MCP Bridge] Running={0} URL=http://{1}:{2} Config={3} Msgs={4} DCCEvents={5}".format(
                STATE.running, STATE.host, STATE.port, STATE.config_path,
                len(STATE.messages), len(STATE.dcc_events),
            )
        )
    elif sub == "token":
        hexchat.prnt("[MCP Bridge] Token: {0}".format(STATE.token))
    elif sub == "restart":
        _stop_http_server(STATE)
        _start_http_server(STATE)
        hexchat.prnt("[MCP Bridge] Restarted on http://{0}:{1}".format(STATE.host, STATE.port))
    else:
        hexchat.prnt("[MCP Bridge] Usage: /mcpbridge [status|token|restart]")
    return hexchat.EAT_ALL


def _on_unload(_userdata):
    global STATE
    if STATE is not None:
        _stop_http_server(STATE)
        if STATE.timer_hook is not None:
            try:
                hexchat.unhook(STATE.timer_hook)
            except Exception:
                pass
        STATE = None
    if hexchat is not None:
        hexchat.prnt("[MCP Bridge] Unloaded.")


def _init():
    global STATE
    STATE = BridgeState(DEFAULT_HOST, DEFAULT_PORT)

    for hc_event, norm_event, direction in MESSAGE_PRINT_EVENTS:
        h = hexchat.hook_print(hc_event, _make_message_cb(norm_event, direction))
        STATE.hooks.append(h)

    for hc_event, norm_event in DCC_PRINT_EVENTS:
        h = hexchat.hook_print(hc_event, _make_dcc_cb(norm_event))
        STATE.hooks.append(h)

    STATE.timer_hook = hexchat.hook_timer(50, _drain_queue)
    hexchat.hook_command(
        "mcpbridge",
        _mcpbridge_cmd,
        help="Usage: /mcpbridge [status|token|restart] — manage the MCP bridge server",
    )
    hexchat.hook_unload(_on_unload)

    try:
        _start_http_server(STATE)
        hexchat.prnt(
            "[MCP Bridge] v{0} listening on http://{1}:{2} (config: {3})".format(
                __module_version__, STATE.host, STATE.port, STATE.config_path
            )
        )
    except Exception as exc:
        hexchat.prnt("[MCP Bridge] ERROR starting server on {0}:{1}: {2}".format(
            STATE.host, STATE.port, exc
        ))


if hexchat is not None:
    _init()
