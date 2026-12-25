"""macos-bot-screen against UNMODIFIED Hermes 364f658 core: status/observe/thumbnail/ws routing/lease pause.

Replaces the add-on's test_display_transport_negotiation.py (it asserted contract fields ``transport`` /
``supported_transports`` that the official contract does not carry).
"""
import struct

import pytest
from fastapi import FastAPI
from PIL import Image
from starlette.testclient import TestClient

from hermes_cli.dashboard_auth import ws_tickets

pytestmark = [pytest.mark.platforms("macos"), pytest.mark.patched_route]


def _rpc(server, method, params):
    return server.handle_request({"jsonrpc": "2.0", "id": 7, "method": method, "params": params})


@pytest.fixture
def native_desktop(monkeypatch, mbs_seams):
    from hermes_plugins.macos_bot_screen._vendor import native
    monkeypatch.setattr(native, "enabled", lambda: True)
    monkeypatch.setattr(native, "running", lambda: True)
    monkeypatch.setattr(native, "desktop_mode", lambda: True)
    from tools.computer_use import cua_backend_driver
    monkeypatch.setattr(cua_backend_driver, "cua_driver_binary_available", lambda: True)
    return native


def test_core_status_and_observe_serve_the_native_desktop(native_desktop):
    from tui_gateway import server
    status = _rpc(server, "display.status", {})["result"]
    assert (status["supported"], status["installed"], status["running"], status["geometry"]) == (True, True, True, "1600x900")
    assert status["display"] == "macOS · main desktop"
    observed = _rpc(server, "display.observe", {})["result"]
    assert observed["path"] == "/api/display/ws" and observed["viewer_id"]
    ticket = ws_tickets.consume_ticket(observed["ticket"])
    assert ticket["provider"] == "bot-desktop" and "transport" not in ticket  # a plain core ticket


def test_core_start_and_stop_drive_the_native_screen(mbs_seams, opt_in, monkeypatch, tmp_path):
    from hermes_plugins.macos_bot_screen._vendor import native
    from bots.desktop import placement
    from tools.computer_use import cua_backend_driver
    from tui_gateway import server
    opt_in()
    monkeypatch.setattr(placement, "_terminal_backend", lambda: "local")
    monkeypatch.setattr(native, "_owner_path", lambda: tmp_path / "owner.json")
    monkeypatch.setattr(cua_backend_driver, "cua_driver_binary_available", lambda: True)
    assert "error" in _rpc(server, "display.observe", {})  # not started yet: core precondition refuses
    started = _rpc(server, "display.start", {})["result"]
    assert started["running"] is True and started["geometry"] == "1600x900"
    assert _rpc(server, "display.observe", {})["result"]["path"] == "/api/display/ws"
    stopped = _rpc(server, "display.stop", {})["result"]
    assert stopped["stopped"] is True and stopped["running"] is False


def test_native_off_keeps_core_answer_even_with_seams_applied(mbs_seams):
    from tui_gateway import server
    status = _rpc(server, "display.status", {})["result"]  # no bot_desktop config in this profile
    assert status["supported"] is False
    assert "error" in _rpc(server, "display.observe", {})
    assert _rpc(server, "display.thumbnail", {})["result"]["data_url"] is None


def test_native_off_profile_is_byte_identical_to_core(mbs, monkeypatch):
    """Wrapped vs unwrapped core answers for a profile that did not opt in."""
    from tui_gateway import server
    from hermes_plugins.macos_bot_screen import seams

    def answers():
        out = []
        for method in ("display.status", "display.observe", "display.thumbnail"):
            reply = _rpc(server, method, {})
            (reply.get("result") or {}).get("lease", {}).pop("since", None)  # a fresh agent lease stamps now()
            out.append(reply)
        return out
    before = answers()
    undo = seams.apply()
    try:
        after = answers()
    finally:
        undo()
    assert after == before


def test_core_ticket_is_bridged_to_native_rfb_and_lease_gates_agent(native_desktop, monkeypatch):
    from bots.desktop import lease
    from hermes_plugins.macos_bot_screen._vendor import native_rfb
    from hermes_cli.web_routers import display
    from hermes_constants import get_hermes_home

    class Desktop:
        def __init__(self, viewer): self.viewer = viewer
        def _lease(self): return lease.get()
        def frame(self): return Image.new("RGB", (1600, 900), "red"), lease.get().epoch
        def may_publish(self, epoch): return lease.get().epoch == epoch
        def key(self, *a): pass
        def pointer(self, *a): pass
        def paste(self, *a): pass
        def close(self): pass
    monkeypatch.setattr(native_rfb, "RfbDesktop", Desktop)
    monkeypatch.setattr(display, "_ws_request_is_allowed", lambda _: True)
    app = FastAPI()
    app.include_router(display.router)
    ticket = ws_tickets.mint_ticket(user_id="display:v1", provider="bot-desktop",
                                    extra={"hermes_home": str(get_hermes_home()), "viewer_id": "v1"})
    with TestClient(app).websocket_connect("/api/display/ws?display_ticket=" + ticket) as ws:
        assert ws.receive_bytes() == b"RFB 003.008\n"  # native RFB server, not the Xvnc unix-socket splice
        ws.send_bytes(b"RFB 003.008\n")
        assert ws.receive_bytes() == b"\x01\x01"
        ws.send_bytes(b"\x01")
        assert ws.receive_bytes() == b"\x00" * 4
        ws.send_bytes(b"\x00")
        assert struct.unpack(">HH", ws.receive_bytes()[:4]) == (1600, 900)
        # Take over through the core lease: computer_use's own gate now refuses the agent.
        lease.acquire("v1")
        from tools.computer_use.tool import handle_computer_use
        assert "human_has_control" in handle_computer_use({"action": "capture"})
        lease.release("v1")
        ws.close()


def test_bad_or_reused_ticket_never_reaches_native_rfb(native_desktop, monkeypatch):
    """Auth stays core's: the wrapper sits behind ticket consumption, so a used ticket closes 4401."""
    from hermes_plugins.macos_bot_screen._vendor import display_native_rfb
    from hermes_cli.web_routers import display
    from hermes_constants import get_hermes_home
    from starlette.websockets import WebSocketDisconnect
    reached = []

    async def spy(ws, info):
        reached.append(info)
        await ws.close(code=1000)
    monkeypatch.setattr(display_native_rfb, "bridge_native_rfb", spy)
    monkeypatch.setattr(display, "_ws_request_is_allowed", lambda _: True)
    app = FastAPI()
    app.include_router(display.router)
    client = TestClient(app)
    for bad in ("", "not-a-ticket"):
        with client.websocket_connect("/api/display/ws?display_ticket=" + bad) as ws:
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_bytes()
            assert exc.value.code == 4401
    ticket = ws_tickets.mint_ticket(user_id="display:v2", provider="bot-desktop",
                                    extra={"hermes_home": str(get_hermes_home()), "viewer_id": "v2"})
    with client.websocket_connect("/api/display/ws?display_ticket=" + ticket) as ws:
        with pytest.raises(WebSocketDisconnect):
            ws.receive_bytes()
    with client.websocket_connect("/api/display/ws?display_ticket=" + ticket) as ws:  # single use
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_bytes()
        assert exc.value.code == 4401
    assert len(reached) == 1


def test_disallowed_origin_is_refused_before_accept(native_desktop, monkeypatch):
    from hermes_plugins.macos_bot_screen._vendor import display_native_rfb
    from hermes_cli.web_routers import display
    from starlette.websockets import WebSocketDisconnect
    monkeypatch.setattr(display_native_rfb, "bridge_native_rfb", lambda *a: pytest.fail("must not bridge"))
    monkeypatch.setattr(display, "_ws_request_is_allowed", lambda _: False)
    app = FastAPI()
    app.include_router(display.router)
    with pytest.raises(WebSocketDisconnect):
        with TestClient(app).websocket_connect("/api/display/ws?display_ticket=x") as ws:
            ws.receive_bytes()
