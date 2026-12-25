"""The official route: Hermes builds that have ``ctx.register_screen_provider``.

Everything here goes through core's own RPCs, ticket, bridge, input filter and lease. Only the Mac itself is
faked (capture and pointer), so no test looks at or moves the real desktop.
"""
import asyncio
import base64
import contextlib
import importlib
import io
import logging
import struct
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

pytestmark = [pytest.mark.platforms("macos"), pytest.mark.official_route]
LOGGER = "hermes_plugins.macos_bot_screen"


def _rpc(method, params=None):
    from tui_gateway import server
    return server.handle_request({"jsonrpc": "2.0", "id": 7, "method": method, "params": params or {}})


def _until(check, what, seconds=8.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return
        time.sleep(0.02)
    pytest.fail(f"timed out waiting for {what}")


@pytest.fixture
def seams(mbs):
    from hermes_plugins.macos_bot_screen import seams
    return seams


@pytest.fixture
def ctx(monkeypatch, tmp_path):
    """A real PluginContext, so registration takes the path a plugin's ``register(ctx)`` takes."""
    from bots.desktop import screen_registry
    from hermes_cli.plugins import PluginContext, PluginManager, PluginManifest
    monkeypatch.setenv("HERMES_GATEWAY_LOCK_DIR", str(tmp_path / "locks"))
    screen_registry._reset_for_tests()
    yield PluginContext(PluginManifest(name="macos-bot-screen", source="user"), PluginManager())
    screen_registry._reset_for_tests()


class Mac:
    """The faked machine: what a capture returns, and every input that would have reached macOS."""

    def __init__(self):
        self.colour, self.inputs, self.backends, self.captures, self.during_capture = "red", [], 0, 0, None

    def capture(self, _backend):
        self.captures += 1
        hook, self.during_capture = self.during_capture, None
        if hook:
            hook()
        png = io.BytesIO()
        Image.new("RGB", (320, 180), self.colour).save(png, "PNG")
        return SimpleNamespace(png_b64=base64.b64encode(png.getvalue()).decode(), width=320, height=180,
                               image_mime_type="image/png", elements=[])


@pytest.fixture
def mac(mbs, monkeypatch, opt_in):
    from bots.desktop import placement
    from hermes_plugins.macos_bot_screen._vendor import native, native_desktop, native_hid
    from tools.computer_use import cua_backend_driver
    fake = Mac()

    class Backend:
        _session = SimpleNamespace(supports_input_property=lambda *a: True)

        def stop(self):
            fake.backends -= 1

    def backend(viewer):
        if viewer.backend is None:
            viewer.backend, fake.backends = Backend(), fake.backends + 1
        return viewer.backend

    class Pointer:
        mask = 0

        def update(self, mask, at):
            fake.inputs.append(("pointer", mask))
            self.mask = mask

        def reset(self):
            if self.mask:
                self.update(0, None)
    opt_in()
    monkeypatch.setattr(placement, "_terminal_backend", lambda: "local")
    monkeypatch.setattr(cua_backend_driver, "cua_driver_binary_available", lambda: True)
    monkeypatch.setattr(native.NativeViewer, "_backend", backend)
    monkeypatch.setattr(native_desktop, "capture", fake.capture)
    monkeypatch.setattr(native_desktop, "pointer_position", lambda: None)
    monkeypatch.setattr(native_desktop, "send_input",
                        lambda _b, message, _s: fake.inputs.append((message["type"], message.get("text") or message.get("key")))
                        or SimpleNamespace(ok=True))
    monkeypatch.setattr(native_hid, "available", lambda: True)
    monkeypatch.setattr(native_hid, "Pointer", Pointer)
    monkeypatch.setattr(native_hid, "screen_point", lambda x, y: (x, y))
    monkeypatch.setattr(native_hid, "scroll", lambda *a: None)
    return fake


@pytest.fixture
def screen(mbs, ctx, mac):
    mbs.register(ctx)
    assert "error" not in _rpc("display.start")
    yield mac
    from bots.desktop import lease
    lease.release(None)
    _rpc("display.stop")


# -- which route -----------------------------------------------------------------------------------

def test_the_hook_is_used_and_no_core_function_is_patched(mbs, seams, ctx, mac, caplog):
    from bots.desktop import screen_registry
    originals = {s.name: getattr(importlib.import_module(s.module), s.attr) for s in seams.SEAMS}
    with caplog.at_level(logging.INFO, logger=LOGGER):
        mbs.register(ctx)
    provider = screen_registry.active()
    assert provider is not None and provider.name == "macos-bot-screen"
    assert seams.active() == []
    assert all(getattr(importlib.import_module(s.module), s.attr) is originals[s.name] for s in seams.SEAMS)
    assert any("active: serving through Hermes' screen provider hook" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("failure", ["refused", "raises", "preflight"])
def test_a_hook_that_fails_never_falls_back_to_patching(mbs, seams, ctx, mac, monkeypatch, caplog, failure):
    from hermes_plugins.macos_bot_screen import provider
    if failure == "preflight":
        monkeypatch.setattr(provider, "preflight", lambda: "something moved")
        fake = ctx
    else:
        def register_screen_provider(_provider):
            if failure == "raises":
                raise RuntimeError("boom")
        fake = SimpleNamespace(register_screen_provider=register_screen_provider, on_unload=lambda cb: None)
    with caplog.at_level(logging.INFO, logger=LOGGER):
        mbs.register(fake)
    assert seams.active() == []
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1 and "NOT active" in warnings[0], warnings


def test_a_build_that_never_ends_an_abandoned_takeover_is_named_in_the_log(mbs, ctx, mac, monkeypatch, caplog):
    from bots.desktop import lease
    monkeypatch.delattr(lease, "release_abandoned", raising=False)
    with caplog.at_level(logging.INFO, logger=LOGGER):
        mbs.register(ctx)
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1 and "abandoned" in warnings[0] and "Hand Back" in warnings[0]


def test_a_profile_that_did_not_opt_in_keeps_cores_answer(mbs, ctx, mac, opt_in):
    opt_in(native_macos=False)
    before = _rpc("display.status")["result"]
    mbs.register(ctx)
    after = _rpc("display.status")["result"]
    before["lease"].pop("since"), after["lease"].pop("since")
    assert after == before and after["supported"] is False


def test_opting_out_later_hands_the_profile_back_to_core(screen, opt_in):
    from bots.desktop import lease
    _rpc("display.status")
    assert lease.binding().screen == lease.HOST_SCREEN
    opt_in(native_macos=False)
    assert _rpc("display.status")["result"]["supported"] is False
    assert lease.binding() is None


# -- the screen, through core's RPCs ---------------------------------------------------------------

def test_status_start_observe_and_stop(mbs, ctx, mac):
    from bots.desktop.screen_provider import STATUS_FIELDS
    mbs.register(ctx)
    status = _rpc("display.status")["result"]
    assert (status["supported"], status["installed"], status["running"]) == (True, True, False)
    assert (status["display"], status["geometry"]) == ("macOS · main desktop", "1600x900")
    if "platform" in STATUS_FIELDS:
        assert status["platform"] == "macos"
    assert "error" in _rpc("display.observe")
    assert _rpc("display.start")["result"]["running"] is True
    assert _rpc("display.observe")["result"]["path"] == "/api/display/ws"
    stopped = _rpc("display.stop")["result"]
    assert (stopped["stopped"], stopped["running"]) == (True, False)


def test_the_provider_says_it_is_a_mac(mbs, mac):
    from hermes_plugins.macos_bot_screen import provider
    assert provider.MacScreen().status("x")["platform"] == "macos"


def test_a_missing_driver_is_the_blocker(mbs, ctx, mac, monkeypatch):
    from tools.computer_use import cua_backend_driver
    monkeypatch.setattr(cua_backend_driver, "cua_driver_binary_available", lambda: False)
    mbs.register(ctx)
    assert "computer-use install" in _rpc("display.status")["result"]["blocker"]
    assert "computer-use install" in _rpc("display.start")["error"]["message"]


def test_the_preview_is_the_mac_and_stops_during_a_takeover(screen):
    from bots.desktop import lease
    assert _rpc("display.thumbnail")["result"]["data_url"].startswith("data:image/jpeg;base64,")
    lease.acquire("human")
    assert _rpc("display.thumbnail")["result"]["data_url"] is None


# -- take over -------------------------------------------------------------------------------------

def test_a_takeover_pauses_every_profile_that_drives_this_mac(screen, tmp_path):
    from bots.desktop import lease, runtime
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override
    from tools.computer_use.tool import handle_computer_use
    other = tmp_path / "another-bot"  # never opted in, never opened a Screen pane
    other.mkdir()
    lease.acquire("phone")
    assert "human_has_control" in handle_computer_use({"action": "capture"})
    token = set_hermes_home_override(other)
    try:
        assert "human_has_control" in handle_computer_use({"action": "capture"})
    finally:
        reset_hermes_home_override(token)
    lease.release("phone")
    runtime.agent_admission()
    token = set_hermes_home_override(other)
    try:
        runtime.agent_admission()
    finally:
        reset_hermes_home_override(token)


class Viewer:
    """An RFB client on core's real /api/display/ws, sending what noVNC sends."""

    def __init__(self, ws):
        self.ws, self.buf = ws, bytearray()

    def read(self, n):
        while len(self.buf) < n:
            self.buf += self.ws.receive_bytes()
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def handshake(self):
        assert self.read(12) == b"RFB 003.008\n"
        self.ws.send_bytes(b"RFB 003.008\n")
        assert self.read(2) == b"\x01\x01"
        self.ws.send_bytes(b"\x01")
        assert self.read(4) == b"\x00" * 4
        self.ws.send_bytes(b"\x00")
        head = self.read(24)
        self.read(struct.unpack(">I", head[20:24])[0])
        return struct.unpack(">HH", head[:4])

    def frame(self):
        """The middle pixel (r, g, b) of one full raw frame; None for an empty update."""
        self.ws.send_bytes(struct.pack(">BB4H", 3, 0, 800, 450, 1, 1))
        kind, _, rects = struct.unpack(">BBH", self.read(4))
        assert kind == 0
        if not rects:
            return None
        assert struct.unpack(">4Hi", self.read(12)) == (800, 450, 1, 1, 0)
        b, g, r, _ = self.read(4)
        return r, g, b

    def key(self, symbol):
        for down in (1, 0):
            self.ws.send_bytes(struct.pack(">BBHI", 4, down, 0, symbol))

    def chord(self, modifier, symbol):
        self.ws.send_bytes(struct.pack(">BBHI", 4, 1, 0, modifier))
        self.key(symbol)
        self.ws.send_bytes(struct.pack(">BBHI", 4, 0, 0, modifier))

    def pointer(self, mask):
        self.ws.send_bytes(struct.pack(">BBHH", 5, mask, 800, 450))


@pytest.fixture
def client(monkeypatch):
    from fastapi import FastAPI
    from hermes_cli.web_routers import display
    from starlette.testclient import TestClient
    monkeypatch.setattr(display, "_ws_request_is_allowed", lambda _: True)
    app = FastAPI()
    app.include_router(display.router)
    with TestClient(app) as test_client:
        yield test_client


@contextlib.contextmanager
def _viewer(client, viewer_id="v1", home=None):
    from hermes_cli.dashboard_auth import ws_tickets
    from hermes_constants import get_hermes_home
    ticket = ws_tickets.mint_ticket(user_id=f"display:{viewer_id}", provider="bot-desktop",
                                    extra={"hermes_home": str(home or get_hermes_home()), "viewer_id": viewer_id})
    with client.websocket_connect("/api/display/ws?display_ticket=" + ticket) as ws:
        yield Viewer(ws)


def _red(pixel):
    return pixel is not None and pixel[0] > 200 and pixel[1] < 60


def test_watch_take_over_and_hand_back_on_one_connection(screen, client):
    from bots.desktop import lease
    with _viewer(client) as viewer:
        assert viewer.handshake() == (1600, 900)
        assert _red(viewer.frame())
        viewer.key(ord("a"))  # watching: core's filter drops it
        assert _red(viewer.frame()) and screen.inputs == []

        lease.acquire("v1")
        assert _red(viewer.frame())
        viewer.key(ord("b"))
        viewer.pointer(1)
        viewer.pointer(0)
        assert _red(viewer.frame())
        assert screen.inputs == [("text", "b"), ("pointer", 1), ("pointer", 0)]

        lease.release("v1")
        viewer.key(ord("c"))
        assert _red(viewer.frame())  # still watching on the same connection
        assert ("text", "c") not in screen.inputs


def test_a_control_change_in_the_middle_of_a_capture_does_not_drop_the_viewer(screen, client):
    from bots.desktop import lease
    with _viewer(client) as viewer:
        viewer.handshake()
        assert _red(viewer.frame())
        screen.during_capture = lambda: lease.acquire("v1")
        viewer.frame()
        assert _red(viewer.frame())


def test_a_control_change_after_the_capture_does_not_drop_the_viewer_either(screen, client, monkeypatch):
    """The last check of a frame. The patched route ended the stream here."""
    from bots.desktop import lease
    from hermes_plugins.macos_bot_screen._vendor import native_desktop
    changes = [lambda: lease.acquire("v1")]
    monkeypatch.setattr(native_desktop, "pointer_position", lambda: changes.pop()() and None if changes else None)
    with _viewer(client) as viewer:
        viewer.handshake()
        assert viewer.frame() is None and not changes
        assert _red(viewer.frame())


def test_a_button_held_when_the_viewer_disappears_is_released(screen, client):
    from bots.desktop import lease
    with _viewer(client) as viewer:
        viewer.handshake()
        lease.acquire("v1")
        viewer.frame()
        viewer.pointer(1)
        viewer.frame()
        assert screen.inputs == [("pointer", 1)]
    _until(lambda: screen.inputs[-1:] == [("pointer", 0)], "the button to be released")
    _until(lambda: screen.backends == 0, "the capture session to end")


@pytest.mark.parametrize(("setting", "chord"), [("", "cmd+c"), ("  native_alt_key: option\n", "alt+c")])
def test_the_left_alt_key_is_command_unless_configured(screen, client, opt_in, setting, chord):
    """Mac and iPhone browsers send Command as Alt_L, and a provider is not told which device is watching."""
    from bots.desktop import lease
    opt_in(extra=setting)
    with _viewer(client) as viewer:
        viewer.handshake()
        lease.acquire("v1")
        viewer.frame()
        viewer.chord(0xFFE9, ord("c"))
        viewer.frame()
        assert screen.inputs == [("key", chord)]


def test_stop_ends_the_stream(screen, client):
    from starlette.websockets import WebSocketDisconnect
    with _viewer(client) as viewer:
        viewer.handshake()
        viewer.frame()
        _rpc("display.stop")
        with pytest.raises(WebSocketDisconnect):
            for _ in range(5):
                viewer.frame()
    _until(lambda: screen.backends == 0, "the capture session to end")


def test_stop_ends_the_stream_of_a_viewer_that_asks_for_nothing(screen, client):
    from starlette.websockets import WebSocketDisconnect
    with _viewer(client) as viewer:
        viewer.handshake()
        viewer.frame()
        _rpc("display.stop")
        began = time.monotonic()
        with pytest.raises(WebSocketDisconnect):
            viewer.read(1)
        assert time.monotonic() - began < 10  # not the 60 s silence limit


def test_viewers_per_profile_are_bounded_and_slots_come_back(screen, client):
    from hermes_plugins.macos_bot_screen._vendor import display_native
    from starlette.websockets import WebSocketDisconnect
    with contextlib.ExitStack() as stack:
        for n in range(display_native.MAX_VIEWERS):
            stack.enter_context(_viewer(client, f"v{n}")).handshake()
        with _viewer(client, "one-too-many") as extra:
            with pytest.raises(WebSocketDisconnect):
                extra.read(12)
    _until(lambda: not display_native._live, "every viewer slot to be returned")
    with _viewer(client) as viewer:
        assert viewer.handshake() == (1600, 900)


def test_unload_ends_the_streams(mbs, ctx, mac, client, monkeypatch):
    from starlette.websockets import WebSocketDisconnect
    unload = []
    monkeypatch.setattr(ctx, "on_unload", unload.append)
    mbs.register(ctx)
    _rpc("display.start")
    with _viewer(client) as viewer:
        viewer.handshake()
        viewer.frame()
        (end,) = unload
        end()
        with pytest.raises(WebSocketDisconnect):
            for _ in range(5):
                viewer.frame()
    _until(lambda: mac.backends == 0, "the capture session to end")


# -- input is only ever the person's who holds control ---------------------------------------------

@pytest.fixture
def desktop(screen):
    from bots.desktop import lease
    from hermes_plugins.macos_bot_screen import provider

    class InputArrivesNow(provider.SharedDesktop):
        arrived = property(lambda self: lease.get().epoch, lambda self, value: None)
    made = InputArrivesNow()
    yield made
    made.close()


def test_a_displaced_persons_late_input_never_reaches_the_mac(desktop, screen):
    """Core's filter admits per message, but a message already past it can wait here behind a capture."""
    from bots.desktop import lease
    lease.acquire("first")
    desktop.frame()
    desktop.key(True, ord("a"))
    assert screen.inputs == [("text", "a")]
    lease.acquire("second")
    desktop.frame()  # a request that was already queued: the picture is current again
    desktop.key(True, ord("b"))
    desktop.pointer(1, 800, 450)
    assert screen.inputs == [("text", "a")]


def test_a_first_key_that_waited_through_a_takeover_is_dropped(mbs, screen):
    """The connection has no owner yet, so only the moment the key arrived tells whose it is."""
    from bots.desktop import lease
    from hermes_plugins.macos_bot_screen import provider
    ask = struct.pack(">BB4H", 3, 0, 800, 450, 1, 1)

    def press(text):
        return struct.pack(">BBHI", 4, 1, 0, ord(text)) + struct.pack(">BBHI", 4, 0, 0, ord(text))

    async def run():
        reader, writer = await provider.MacScreen().open_rfb()
        drain = asyncio.create_task(reader.read(-1))

        async def send(data, captures):
            goal = screen.captures + captures
            writer.write(data)
            async with asyncio.timeout(10):
                while screen.captures < goal:
                    await asyncio.sleep(0.02)
        lease.acquire("first")
        screen.during_capture = lambda: lease.acquire("second")
        await send(b"RFB 003.008\n\x01\x01" + ask + ask + press("a") + ask, 3)
        assert screen.inputs == []
        await send(press("b") + ask, 1)  # arrived under the control that still holds
        assert screen.inputs[0] == ("text", "b")
        writer.close()
        await drain
        for task in [t for t in asyncio.all_tasks() if t.get_name() == "macos-bot-screen"]:
            await asyncio.wait([task])
    asyncio.run(run())


def test_the_same_person_may_take_over_again(desktop, screen):
    from bots.desktop import lease
    for text in "ab":
        lease.acquire("first")
        desktop.frame()
        desktop.key(True, ord(text))
        lease.release("first")
        desktop.frame()
        desktop.key(True, ord("x"))
    assert screen.inputs == [("text", "a"), ("text", "b")]


def test_input_needs_a_picture_drawn_under_the_current_control(desktop, screen):
    from bots.desktop import lease
    desktop.frame()
    lease.acquire("first")
    desktop.key(True, ord("a"))
    assert screen.inputs == []


def test_a_viewer_that_stops_talking_or_reading_is_let_go(mbs, screen, monkeypatch):
    """A frozen phone behind a proxy that keeps its socket open must not hold a capture session for ever."""
    from hermes_plugins.macos_bot_screen import provider
    from hermes_plugins.macos_bot_screen._vendor import display_native
    monkeypatch.setattr(provider, "SILENCE_S", 0.2)

    async def silent():
        reader, writer = await provider.MacScreen().open_rfb()
        assert await reader.readexactly(12) == b"RFB 003.008\n"
        assert await asyncio.wait_for(reader.read(), 5) == b""
        writer.close()

    async def not_reading():
        reader, writer = await provider.MacScreen().open_rfb()
        writer.write(b"RFB 003.008\n\x01\x01" + struct.pack(">BB4H", 3, 0, 0, 0, 1600, 900) * 40)
        end = time.monotonic() + 15
        while display_native._live and time.monotonic() < end:
            await asyncio.sleep(0.05)
        writer.close()
        assert not display_native._live
    asyncio.run(silent())
    asyncio.run(not_reading())


def test_a_shutdown_in_the_middle_of_the_cleanup_still_releases_everything(mbs, screen, monkeypatch):
    """Otherwise a button stays pressed on the Mac, or a viewer slot is lost until the gateway restarts."""
    import threading
    from hermes_plugins.macos_bot_screen import provider
    from hermes_plugins.macos_bot_screen._vendor import display_native
    closing, closed = threading.Event(), []
    real = provider.SharedDesktop.close

    def slow_close(desktop):
        closing.set()
        time.sleep(0.2)
        real(desktop)
        closed.append(desktop)
    monkeypatch.setattr(provider.SharedDesktop, "close", slow_close)

    async def run(when):
        _, writer = await provider.MacScreen().open_rfb()
        (task,) = [t for t in asyncio.all_tasks() if t.get_name() == "macos-bot-screen"]
        writer.close()
        if when == "closing":
            await asyncio.to_thread(closing.wait, 5)
        elif when == "ending":
            await asyncio.sleep(0.05)
            task.cancel()
            await asyncio.sleep(0)
        task.cancel()
        await asyncio.wait([task])
        await asyncio.sleep(0)
    for when, desktops_closed in (("closing", 1), ("ending", 2), ("before its first step", 2)):
        asyncio.run(run(when))
        assert len(closed) == desktops_closed and not display_native._live, when


@pytest.mark.parametrize("case", ["linux", "host_child", "missing_symbol"])
def test_the_official_route_keeps_the_same_gates(seams, monkeypatch, case):
    from hermes_plugins.macos_bot_screen import provider
    assert provider.preflight() is None
    if case == "linux":
        monkeypatch.setattr(seams.sys, "platform", "linux")
        assert provider.preflight() == "macOS only"
    elif case == "host_child":
        monkeypatch.setenv("HERMES_PLUGIN_HOST_PROCESS", "1")
        assert "plugin-host child" in provider.preflight()
    else:
        from bots.desktop import lease
        monkeypatch.delattr(lease, "viewer_may_send_input")
        assert "bots.desktop.lease.viewer_may_send_input" in provider.preflight()


def test_open_rfb_refuses_while_the_screen_is_stopped(mbs, ctx, mac):
    from hermes_plugins.macos_bot_screen import provider
    from hermes_plugins.macos_bot_screen._vendor import display_native
    with pytest.raises(OSError):
        asyncio.run(provider.MacScreen().open_rfb())
    assert not display_native._live


def test_an_unreadable_opt_in_is_an_error_never_a_no(mbs, mac, monkeypatch):
    """False would tell core to release the profile from the Mac's shared control record."""
    from hermes_plugins.macos_bot_screen import provider
    from hermes_plugins.macos_bot_screen._vendor import native

    def broken():
        raise OSError("config unreadable")
    monkeypatch.setattr(native, "desktop_mode", broken)
    with pytest.raises(OSError):
        provider.MacScreen().serves("x")


def test_the_real_loader_registers_and_unloads_the_provider(mbs, mac, opt_in, monkeypatch, tmp_path):
    import shutil
    from bots.desktop import screen_registry
    from hermes_cli import plugins as hp, plugins_loader
    from hermes_constants import get_hermes_home
    from mbs_pytest_plugin import plugin_dir
    opt_in(extra="plugins:\n  enabled:\n    - macos-bot-screen\n")
    monkeypatch.setenv("HERMES_GATEWAY_LOCK_DIR", str(tmp_path / "locks"))
    shutil.copytree(plugin_dir(), Path(get_hermes_home()) / "plugins" / "macos-bot-screen",
                    ignore=shutil.ignore_patterns("tests", "__pycache__"))
    monkeypatch.setitem(plugins_loader._BARE_MODULE_SCOPE, "hermes_plugins.macos_bot_screen", "/elsewhere")
    manager = hp.PluginManager()
    manager.discover_and_load()
    try:
        (plugin,) = [p for k, p in manager._plugins.items() if "macos-bot-screen" in k]
        assert plugin.enabled and not plugin.error, plugin.error
        assert _rpc("display.status")["result"]["display"] == "macOS · main desktop"
    finally:
        manager.unload()
    assert screen_registry.list_providers() == []
