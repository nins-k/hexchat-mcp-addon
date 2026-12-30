"""End-to-end smoke test for hexchat_mcp_bridge.py + hexchat_mcp_server.py using a mock hexchat module."""

import importlib.util
import json
import os
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class FakeContext:
    def __init__(self, network="Libera", server="irc.libera.chat", channel="#test", nick="tester"):
        self.network = network
        self.server = server
        self.channel = channel
        self.nick = nick
        self.commands = []

    def get_info(self, key):
        return {
            "network": self.network,
            "server": self.server,
            "channel": self.channel,
            "nick": self.nick,
            "version": "2.16.2",
        }.get(key, "")

    def command(self, cmd):
        self.commands.append(cmd)

    def get_list(self, name):
        if name == "users":
            return [types.SimpleNamespace(nick="alice", prefix="@", host="a@h", away=0, realname="Alice", account="alice")]
        return []


def install_fake_hexchat(cfgdir):
    fake_ctx = FakeContext()
    hooks_print = {}
    hooks_cmd = {}
    timers = []
    unloads = []

    fake_dcc = [
        types.SimpleNamespace(
            file="report.pdf",
            destfile=os.path.join(cfgdir, "report.pdf"),
            nick="alice",
            address32=0x7F000001,
            port=5000,
            pos=1024,
            poshigh=0,
            size=4096,
            cps=2048,
            resume=0,
            type=1,
            status=1,
        )
    ]

    mod = types.ModuleType("hexchat")
    mod.EAT_NONE = 0
    mod.EAT_ALL = 3
    mod._ctx = fake_ctx
    mod._hooks_print = hooks_print
    mod._hooks_cmd = hooks_cmd
    mod._timers = timers
    mod._unloads = unloads

    mod.get_context = lambda: fake_ctx
    mod.get_info = lambda k: cfgdir if k == "configdir" else fake_ctx.get_info(k)
    mod.get_prefs = lambda k: cfgdir if k == "dcc_dir" else (1 if k == "dcc_auto_recv" else "")
    mod.strip = lambda s, _l=-1, _f=7: s
    mod.prnt = lambda _s: None
    mod.command = fake_ctx.command
    mod.find_context = lambda server=None, channel=None: fake_ctx
    mod.get_list = lambda name: (
        [types.SimpleNamespace(network="Libera", server="irc.libera.chat", channel="#test", type=2, users=5, maxmodes=4, flags=0, context=fake_ctx)]
        if name == "channels"
        else fake_dcc if name == "dcc" else []
    )
    mod.hook_print = lambda evt, cb: hooks_print.setdefault(evt, cb)
    mod.hook_command = lambda cmd, cb, help="": hooks_cmd.setdefault(cmd, cb)
    mod.hook_timer = lambda ms, cb: (timers.append(cb) or cb)
    mod.hook_unload = lambda cb: (unloads.append(cb) or cb)
    mod.unhook = lambda _h: None

    sys.modules["hexchat"] = mod
    return mod, fake_ctx


def main():
    with tempfile.TemporaryDirectory() as tmp:
        test_file = Path(tmp) / "hello.txt"
        test_file.write_text("hello dcc", encoding="utf-8")

        os.environ["HEXCHAT_MCP_PORT"] = "0"  # ephemeral port
        os.environ["HEXCHAT_MCP_CONFIG"] = str(Path(tmp) / "mcp_bridge.json")

        fake_hc, fake_ctx = install_fake_hexchat(tmp)

        spec = importlib.util.spec_from_file_location(
            "hexchat_mcp_bridge", str(ROOT / "addon" / "hexchat_mcp_bridge.py")
        )
        bridge = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bridge)

        stop_pump = threading.Event()

        def pump():
            while not stop_pump.is_set():
                for t in fake_hc._timers:
                    t(None)
                time.sleep(0.01)

        pump_thread = threading.Thread(target=pump, daemon=True)
        pump_thread.start()

        try:
            # Simulate incoming message and DCC offer print events
            fake_hc._hooks_print["Channel Message"](["alice", "Hello world!"], ["alice Hello world!", "Hello world!"], None)
            fake_hc._hooks_print["DCC SEND Offer"](["alice", "report.pdf", "4096", "127.0.0.1"], [], None)

            # Import MCP server and call tool functions directly against the live HTTP bridge
            sys.path.insert(0, str(ROOT))
            from server import hexchat_mcp_server as srv

            status = srv.hexchat_status()
            assert status["ok"] is True and status["active_channel"] == "#test", status

            channels = srv.hexchat_list_channels()
            assert channels["channels"][0]["channel"] == "#test", channels

            users = srv.hexchat_list_users("#test")
            assert users["users"][0]["nick"] == "alice", users

            srv.hexchat_join_channel("#python")
            srv.hexchat_send_message("#python", "hi from mcp")
            srv.hexchat_part_channel("#python", reason="bye")

            msgs = srv.hexchat_get_messages()
            assert msgs["count"] == 1 and msgs["messages"][0]["text"] == "Hello world!", msgs

            dcc_list = srv.hexchat_dcc_list()
            assert dcc_list["count"] == 1 and dcc_list["transfers"][0]["ip"] == "127.0.0.1", dcc_list
            assert dcc_list["transfers"][0]["type"] == "recv", dcc_list

            send_res = srv.hexchat_dcc_send("alice", str(test_file))
            assert send_res["ok"] is True and send_res["file_size"] == 9, send_res

            recv_res = srv.hexchat_dcc_receive("alice", "report.pdf")
            assert recv_res["ok"] is True and recv_res["action"] == "get", recv_res

            close_res = srv.hexchat_dcc_close("alice", "get", "report.pdf")
            assert close_res["ok"] is True, close_res

            dcc_evts = srv.hexchat_dcc_events()
            assert dcc_evts["count"] == 1 and dcc_evts["events"][0]["event"] == "send_offer", dcc_evts

            # Verify emitted HexChat commands
            cmds = fake_ctx.commands
            assert "JOIN #python" in cmds, cmds
            assert "MSG #python hi from mcp" in cmds, cmds
            assert "PART #python bye" in cmds, cmds
            assert any(c.startswith("DCC SEND alice ") for c in cmds), cmds
            assert "DCC GET alice report.pdf" in cmds, cmds
            assert "DCC CLOSE GET alice report.pdf" in cmds, cmds

            print("ALL BRIDGE + MCP SERVER TESTS PASSED!")
            print("MCP tools registered:", len(srv.mcp._tool_manager._tools))
            print("Commands verified:", cmds)
        finally:
            stop_pump.set()
            for cb in fake_hc._unloads:
                cb(None)


if __name__ == "__main__":
    main()
