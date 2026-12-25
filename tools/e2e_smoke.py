"""Offline smoke + real loopback E2E for macos-bot-screen on a pristine Hermes 364f658 clone.

Run it through ``tools/run_tests.py --e2e`` (fake HOME, bundled interpreter, pristine core clone).
Runs in ONE throwaway process with a temp HERMES_HOME (never ~/.hermes):
  A. the real plugin discovery (hermes_cli.plugins.discover_plugins) loads the plugin from
     $HERMES_HOME/plugins/macos-bot-screen and it takes the route this Hermes calls for: registered with the
     screen provider hook, or 6 seams active;
  B. an in-process display server (core hermes_cli.web_routers.display.router under uvicorn) bound to
     127.0.0.1 only; core display.status/start/observe RPCs; a raw RFB client over ws://127.0.0.1 with the
     core single-use ticket: handshake + ServerInit, ticket reuse / missing ticket refused (4401);
  C. (--frame) ONE real framebuffer update of the Mac's display via the bundled cua-driver, view-only
     (no lease, no input of any kind), kept in memory only;
  D. display.stop, plugin unload -> provider gone / seams restored.
No HID input is ever sent. Prints one JSON report.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time
from pathlib import Path

AP = Path(os.environ.get("MBS_AGENT_PAYLOAD", "/Applications/Hermes Agent.app/Contents/Resources/agent-payload"))
PLUGIN = Path(os.environ.get("MBS_PLUGIN_DIR") or Path(__file__).resolve().parents[1] / "macos-bot-screen")
report: dict = {"steps": []}
LOG_LINES: list[str] = []


def step(name, ok, **info):
    report["steps"].append({"step": name, "ok": bool(ok), **info})
    print(("PASS " if ok else "FAIL ") + name, json.dumps(info, default=str)[:400], flush=True)


class Capture(logging.Handler):
    def emit(self, record):
        if record.name.startswith("hermes_plugins") or "native" in record.name or record.levelno >= logging.WARNING:
            text = f"{record.levelname} {record.name}: {record.getMessage()}"
            if record.exc_info:
                import traceback
                text += " | " + "".join(traceback.format_exception(*record.exc_info))[-8000:]
            LOG_LINES.append(text)


def setup_home() -> Path:
    home = Path(tempfile.mkdtemp(prefix="mbs-e2e-home-"))
    (home / "config.yaml").write_text(
        "plugins:\n  enabled:\n    - macos-bot-screen\n"
        "bot_desktop:\n  native_macos: true\n  native_mode: desktop\n"
        "computer_use:\n  no_overlay: true\n"
        "security:\n  allow_lazy_installs: false\n", encoding="utf-8")
    shutil.copytree(PLUGIN, home / "plugins" / "macos-bot-screen")
    return home


async def recv_exact(ws, buf: bytearray, n: int, timeout=30.0) -> bytes:
    while len(buf) < n:
        msg = await asyncio.wait_for(ws.recv(), timeout)
        if isinstance(msg, str):
            raise AssertionError(f"text frame on RFB socket: {msg[:80]}")
        buf.extend(msg)
    out = bytes(buf[:n])
    del buf[:n]
    return out


async def rfb_session(url: str, *, frame: bool, out: dict) -> dict:
    import websockets
    async with websockets.connect(url, max_size=None, open_timeout=10) as ws:
        buf = bytearray()
        version = await recv_exact(ws, buf, 12)
        out["server_version"] = version.decode().strip()
        await ws.send(b"RFB 003.008\n")
        n = (await recv_exact(ws, buf, 1))[0]
        types = list(await recv_exact(ws, buf, n))
        out["security_types"] = types
        await ws.send(b"\x01")  # None: auth already happened via core ticket on the authenticated socket
        out["security_result"] = struct.unpack(">I", await recv_exact(ws, buf, 4))[0]
        await ws.send(b"\x01")  # ClientInit shared
        head = await recv_exact(ws, buf, 24)
        w, h = struct.unpack(">HH", head[:4])
        name_len = struct.unpack(">I", head[20:24])[0]
        out["server_init"] = {"width": w, "height": h, "name": (await recv_exact(ws, buf, name_len)).decode("latin-1")}
        if frame:
            # SetEncodings [Raw]; FramebufferUpdateRequest (non-incremental, full screen). View-only: no input.
            await ws.send(struct.pack(">BBHi", 2, 0, 1, 0))
            await ws.send(struct.pack(">BB4H", 3, 0, 0, 0, w, h))
            t0 = time.monotonic()
            msg_type, _, nrects = struct.unpack(">BBH", await recv_exact(ws, buf, 4, timeout=90))
            rects = []
            sample = set()
            for _ in range(nrects):
                x, y, rw, rh, enc = struct.unpack(">HHHHi", await recv_exact(ws, buf, 12, timeout=90))
                if enc != 0:
                    rects.append({"enc": enc})
                    break
                data = await recv_exact(ws, buf, rw * rh * 4, timeout=90)
                for i in range(0, len(data), 4 * 997):  # sparse colour sample, nothing stored
                    sample.add(data[i:i + 3])
                rects.append({"x": x, "y": y, "w": rw, "h": rh, "bytes": len(data)})
            out["frame"] = {"msg_type": msg_type, "rects": rects, "distinct_sampled_colours": len(sample),
                            "seconds": round(time.monotonic() - t0, 2)}
        await ws.close(code=1000)
    return out


async def expect_close(url: str) -> int | None:
    import websockets
    try:
        async with websockets.connect(url, open_timeout=10) as ws:
            await asyncio.wait_for(ws.recv(), 10)
    except websockets.ConnectionClosed as exc:
        return exc.rcvd.code if exc.rcvd else None
    except Exception as exc:  # noqa: BLE001
        return f"{type(exc).__name__}: {exc}"
    return None


def main() -> int:
    want_frame = "--frame" in sys.argv
    home = setup_home()
    os.environ["HERMES_HOME"] = str(home)
    # Host-wide rendezvous (native-macos-screen.json owner file) must not be the live one.
    os.environ["HERMES_GATEWAY_LOCK_DIR"] = str(home / "locks")
    assert os.environ.get("MBS_ISOLATED") == "1", "run via tools/run_tests.py --e2e (fake HOME)"
    drivers = sorted(AP.glob("tools/cua-driver-*/CuaDriver.app/Contents/MacOS/cua-driver"))
    if drivers:
        os.environ["HERMES_CUA_DRIVER_CMD"] = str(drivers[-1])
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(Capture())
    report["hermes_home"] = str(home)
    try:
        # ── A. real discovery ────────────────────────────────────────────────────────────────────
        from hermes_cli.plugins import discover_plugins, get_plugin_manager
        discover_plugins()
        manager = get_plugin_manager()
        hits = {k: p for k, p in manager._plugins.items() if "macos-bot-screen" in k}
        plugin = next(iter(hits.values()), None)
        mod = sys.modules.get("hermes_plugins.macos_bot_screen")
        seams = getattr(mod, "seams", None) if mod else None
        active = seams.active() if seams else []
        step("discovery: plugin registered", plugin is not None and plugin.enabled and not plugin.error,
             key=list(hits), source=getattr(getattr(plugin, "manifest", None), "source", None),
             error=getattr(plugin, "error", None), module=getattr(mod, "__name__", None))
        from hermes_cli.plugins import PluginContext
        official = hasattr(PluginContext, "register_screen_provider")
        report["route"] = "official" if official else "patched"
        if official:
            from bots.desktop import screen_registry
            names = [p.name for p in screen_registry.list_providers()]
            step("discovery: registered with the hook, no core function patched",
                 names == ["macos-bot-screen"] and active == [], providers=names, active=active)
        else:
            step("discovery: preflight passed, 6 seams active", len(active) == 6, active=active,
                 preflight=seams.preflight() if seams else "no module")
        mbs_logs = [l for l in LOG_LINES if "macos-bot-screen" in l or "macos_bot_screen" in l]
        step("discovery: gateway log line emitted", any("macos-bot-screen active" in l for l in mbs_logs),
             lines=mbs_logs)

        # ── B. loopback display server + RPC + RFB handshake ─────────────────────────────────────
        import uvicorn
        from fastapi import FastAPI
        from hermes_cli.web_routers import display
        from tui_gateway import server as rpc

        def call(method, params=None):
            return rpc.handle_request({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})

        st = call("display.status").get("result") or {}
        step("rpc display.status (core) answers native desktop", st.get("supported") is True
             and st.get("geometry") == "1600x900" and st.get("display") == "macOS · main desktop",
             status={k: st.get(k) for k in ("supported", "installed", "running", "geometry", "display", "blocker")})
        started = call("display.start")
        step("rpc display.start (core) starts the native screen", (started.get("result") or {}).get("running") is True,
             reply=started.get("result", started.get("error")))

        app = FastAPI()
        app.include_router(display.router)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", ws="websockets")
        srv = uvicorn.Server(config)
        threading.Thread(target=srv.run, daemon=True).start()
        for _ in range(100):
            if srv.started:
                break
            time.sleep(0.05)
        import psutil
        listeners = [c.laddr for c in psutil.Process().net_connections("inet") if c.status == "LISTEN"]
        step("display server bound to loopback only", srv.started and all(a.ip in ("127.0.0.1", "::1") for a in listeners),
             listeners=[f"{a.ip}:{a.port}" for a in listeners])

        observed = call("display.observe").get("result") or {}
        ticket = observed.get("ticket")
        step("rpc display.observe (core) mints a single-use ticket", bool(ticket) and observed.get("path") == "/api/display/ws",
             viewer_id=observed.get("viewer_id"))
        base = f"ws://127.0.0.1:{port}/api/display/ws"
        try:
            result = {}
            asyncio.run(rfb_session(f"{base}?display_ticket={ticket}", frame=want_frame, out=result))
        except Exception as exc:  # noqa: BLE001 - recorded; the rest of the run (stop/unload) must still happen
            result["error"] = f"{type(exc).__name__}: {exc}"
            step("RFB session raised", False, error=result["error"])
        si = result.get("server_init", {})
        step("RFB handshake over 127.0.0.1 via core ticket", result.get("server_version") == "RFB 003.008"
             and result.get("security_types") == [1] and result.get("security_result") == 0
             and (si.get("width"), si.get("height")) == (1600, 900), **{k: v for k, v in result.items() if k != "frame"})
        if want_frame:
            fr = result.get("frame") or {}
            rects = fr.get("rects") or []
            step("ONE real frame of the Mac display (view-only, in memory only)",
                 fr.get("msg_type") == 0 and rects and rects[0].get("bytes") == 1600 * 900 * 4
                 and fr.get("distinct_sampled_colours", 0) > 1, frame=fr)
        reuse = asyncio.run(expect_close(f"{base}?display_ticket={ticket}"))
        step("reused ticket refused (core 4401)", reuse == 4401, close_code=reuse)
        missing = asyncio.run(expect_close(base))
        step("missing ticket refused (core 4401)", missing == 4401, close_code=missing)
        from bots.desktop import lease
        held = lease.get()
        step("lease untouched (agent holds; no takeover, no input sent)", held.holder == lease.AGENT,
             holder=held.holder, viewer=held.viewer_id)

        # ── D. stop + unload ─────────────────────────────────────────────────────────────────────
        stopped = call("display.stop").get("result") or {}
        step("rpc display.stop (core) stops the native screen", stopped.get("stopped") is True
             and stopped.get("running") is False, reply={k: stopped.get(k) for k in ("stopped", "running")})
        srv.should_exit = True
        manager.unload()
        if official:
            left = [p.name for p in screen_registry.list_providers()]
            step("plugin unload removes the provider", left == [] and seams.active() == [], providers=left)
        else:
            step("plugin unload restores every core seam", seams.active() == [], active=seams.active())
        after = call("display.status").get("result") or {}
        step("after unload core answers again (Linux-only Bot Desktop)", after.get("supported") is False,
             supported=after.get("supported"))
    except Exception as exc:  # noqa: BLE001
        import traceback
        step("unexpected exception", False, error=f"{type(exc).__name__}: {exc}", tb=traceback.format_exc()[-1500:])
    finally:
        report["log_lines"] = [l for l in LOG_LINES if "native" in l.lower()][:40]
        report["warnings_errors"] = [l for l in LOG_LINES if l.startswith(("WARNING", "ERROR", "CRITICAL"))][:40]
        shutil.rmtree(home, ignore_errors=True)
    report["passed"] = sum(s["ok"] for s in report["steps"])
    report["failed"] = sum(not s["ok"] for s in report["steps"])
    print("REPORT " + json.dumps(report, default=str))
    return 0 if report["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
