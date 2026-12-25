"""The official route: this Mac's main desktop behind Hermes' Bot Screen provider hook.

Used when Hermes has ``ctx.register_screen_provider``. Nothing in core is patched: core keeps the ticket,
the viewer's sign-in, the input filter and the control record, and asks :class:`MacScreen` only for state,
start/stop, a preview and an RFB byte stream.

The screen is ``"host"``, the machine Hermes runs on, so one takeover pauses every agent that drives this
Mac, not just the profile whose pane is open.

Core does not tell a provider who is watching or on what device. Two things follow:

* a connection belongs to the first person whose input reaches it (:class:`SharedDesktop`), on top of core's
  own filter, because a message core already let through can wait here behind a slow capture. Until then each
  message counts only under the control it arrived in (:class:`_StampedReader`);
* the left Alt key means Command, which is what noVNC sends for it from a Mac or an iPhone. Set
  ``bot_desktop.native_alt_key: option`` when you watch from Windows or Linux.
"""
from __future__ import annotations

import asyncio
import collections
import logging
import socket
import threading
from typing import Any, Callable, Mapping, Optional

from bots.desktop.screen_provider import BotScreenProvider

from . import seams
from ._vendor import display_native, native, native_preview
from ._vendor.display_native_rfb import RfbConnection
from ._vendor.native_rfb import RfbDesktop
from ._vendor.native_rfb_protocol import Encoder, GEOMETRY

log = logging.getLogger(__name__)

NAME = "macos-bot-screen"
#: A viewer that sends nothing, or takes nothing, for this long is let go (a live one asks for frames all the time).
SILENCE_S = 60.0
#: How often a stream notices that its screen was stopped or its profile opted out.
_WATCH_S = 0.5


def preflight() -> Optional[str]:
    """None when this process can serve the Mac through the hook, else why not."""
    return seams.environment_reason() or seams.dependency_reason(bridge=False)


def _alt_is_command() -> bool:
    from hermes_cli.config import load_config_readonly
    setting = (load_config_readonly().get("bot_desktop") or {}).get("native_alt_key", "command")
    return str(setting).lower() not in ("option", "alt")


class _Viewer(native.NativeViewer):
    def _visible_to_me(self, held) -> bool:
        # Until its first input a connection belongs to nobody in particular, and the person who just took
        # over needs a picture before they can send any.
        return self.viewer_id is None or super()._visible_to_me(held)


class SharedDesktop(RfbDesktop):
    """The desktop behind one stream whose viewer core does not name."""

    def __init__(self):
        super().__init__(None)
        self.viewer = _Viewer(None)
        self.arrived: Optional[int] = None  # the control epoch the current input arrived under
        self.mac_browser_keyboard = _alt_is_command()

    def _allowed(self) -> bool:
        if self.viewer.viewer_id is None:
            from bots.desktop import lease
            held = self._lease()
            if held.holder == lease.HUMAN and held.epoch == self.visible_epoch == self.arrived:
                self.viewer.viewer_id = held.viewer_id
        return super()._allowed()

    def frame(self):
        """As the base, but a change of control during a capture costs that one frame, not the viewer."""
        epoch = self._lease().epoch
        try:
            return super().frame()
        except ValueError:
            if self._lease().epoch == epoch:
                raise
            from PIL import Image
            self.visible_epoch = None
            return Image.new("RGB", GEOMETRY), epoch  # may_publish() refuses it: the epoch has passed


class _StampedReader(asyncio.StreamReader):
    """Remembers the control epoch each byte arrived under, while :attr:`epoch_now` is set.

    Core filters a message just before it arrives, so a message whose epoch is still current was sent by
    whoever holds control. One that waited here through a takeover was not.
    """

    def __init__(self, epoch_now: Callable[[], int]):
        super().__init__()
        self.epoch_now: Optional[Callable[[], int]] = epoch_now
        self._fed = self._taken = 0
        self._stamps: collections.deque = collections.deque()

    def feed_data(self, data):
        self._fed += len(data)
        if self.epoch_now is not None:
            self._stamps.append((self._fed, self.epoch_now()))
        super().feed_data(data)

    async def readexactly(self, n):
        data = await super().readexactly(n)
        self._taken += n
        while self._stamps and self._stamps[0][0] < self._taken:
            self._stamps.popleft()
        return data

    @property
    def epoch(self) -> Optional[int]:
        """The epoch the last byte read arrived under."""
        return self._stamps[0][1] if self._stamps else None


class _Stream(RfbConnection):
    """The plugin's RFB server on a byte stream. Core already checked the viewer, so nothing here does."""

    def __init__(self, reader, writer, desktop):  # not the base's: that one reads a WebSocket's headers
        self.reader, self.writer, self.desktop = reader, writer, desktop
        self.encoder = Encoder()
        self.last_update, self.phase, self.frames_sent, self.last_message = 0.0, "version", 0, None

    async def scoped(self, call, *args):
        # The context core opened this stream in carries the profile's scope; to_thread copies it.
        task = asyncio.create_task(asyncio.to_thread(call, *args))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await asyncio.wait([task])  # a thread cannot be cancelled: let it finish before the backend closes
            raise

    async def read(self, length):
        return await asyncio.wait_for(self.reader.readexactly(length), SILENCE_S)

    async def send(self, data):
        for offset in range(0, len(data), 64 * 1024):
            self.writer.write(data[offset:offset + 64 * 1024])
            await asyncio.wait_for(self.writer.drain(), SILENCE_S)

    async def input(self, call, *args):
        self.desktop.arrived = self.reader.epoch
        await super().input(call, *args)
        if self.desktop.viewer.viewer_id is not None:  # it has an owner now, and that is checked every time
            self.reader.epoch_now = None

    async def watch(self):
        """Return once the screen is stopped, even while the viewer asks for nothing."""
        while await self.scoped(_serving):
            await asyncio.sleep(_WATCH_S)


def _serving() -> bool:
    return native.desktop_mode() and native.running()


class MacScreen(BotScreenProvider):
    def __init__(self):
        self._streams: dict[asyncio.Task, asyncio.AbstractEventLoop] = {}
        self._lock = threading.Lock()  # streams live on the server's loop, unload may run on another thread
        self._closed = False

    @property
    def name(self) -> str:
        return NAME

    @property
    def display_name(self) -> str:
        return "macOS Bot Screen"

    def serves(self, profile_key: str) -> bool:
        # Raises when the settings cannot be read. False would hand the profile back to core.
        return native.desktop_mode()

    def screen_id(self, profile_key: str) -> str:
        return "host"

    def status(self, profile_key: str) -> Mapping[str, Any]:
        state = native.status(profile_key)
        return {"running": state.running, "display": state.display, "geometry": state.geometry,
                "blocker": state.blocker, "platform": "macos"}  # core ignores a key it does not know yet

    def start(self, *, wait_seconds: float) -> None:
        native.start()

    def stop(self) -> bool:
        return native.stop()

    def socket_path(self) -> None:
        return None  # frames come from this process: see open_rfb()

    def thumbnail(self, max_size, quality) -> Optional[str]:
        return native_preview.thumbnail(max_size, quality)

    async def open_rfb(self):
        from hermes_constants import get_hermes_home
        if self._closed or not await asyncio.to_thread(_serving):
            raise OSError("the Mac screen is not running")
        home = str(get_hermes_home())
        if not display_native.claim_viewer(home):
            raise OSError(f"{display_native.MAX_VIEWERS} viewers are already watching this bot's screen; close one")
        ours, theirs = socket.socketpair()
        try:
            desktop = await asyncio.to_thread(SharedDesktop)
            from bots.desktop import lease
            loop = asyncio.get_running_loop()
            reader = _StampedReader(lambda: lease.get(profile_key=home).epoch)
            transport, protocol = await loop.create_connection(
                lambda: asyncio.StreamReaderProtocol(reader, loop=loop), sock=ours)
            writer = asyncio.StreamWriter(transport, protocol, reader, loop)
            viewer_end = await asyncio.open_connection(sock=theirs)
        except BaseException:
            ours.close()
            theirs.close()
            display_native.release_viewer(home)
            raise
        task = asyncio.create_task(self._serve(_Stream(reader, writer, desktop)), name="macos-bot-screen")

        def ended(_task) -> None:  # a callback, not _serve's finally: a task cancelled before its first step never runs one
            self._forget(task)
            writer.transport.abort()
            display_native.release_viewer(home)
        task.add_done_callback(ended)
        with self._lock:
            self._streams[task] = asyncio.get_running_loop()
            closed = self._closed
        if closed:  # unloaded while this stream was opening
            task.cancel()
        return viewer_end

    def _forget(self, task) -> None:
        with self._lock:
            self._streams.pop(task, None)

    async def _serve(self, stream: _Stream) -> None:
        pumps = [asyncio.create_task(stream.run()), asyncio.create_task(stream.watch())]
        try:
            done, _ = await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
            for pump in done:
                pump.result()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass  # the viewer closed or its link dropped; core decides what that means for control
        except (ValueError, TimeoutError) as exc:
            if await stream.scoped(_serving):  # a stopped screen ends its streams: nothing to report
                log.warning("Mac screen viewer ended: phase=%s message=%s frames=%s cause=%s", stream.phase,
                            stream.last_message, stream.frames_sent, str(exc) or type(exc).__name__)
        except Exception:
            log.exception("Mac screen viewer failed")
        finally:
            # From here an unload has nothing left to end. The server shutting down can still cancel any of
            # these waits, and every later step must run all the same.
            self._forget(asyncio.current_task())
            for pump in pumps:
                pump.cancel()
            stream.writer.transport.abort()  # close() would wait for a viewer that stopped reading
            try:
                await asyncio.wait(pumps)
            finally:
                await stream.scoped(stream.desktop.close)  # releases a held button and the capture session

    def close(self) -> None:
        """End every stream (plugin unload); safe from any thread."""
        with self._lock:
            self._closed = True
            streams = list(self._streams.items())
        for task, loop in streams:
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:  # that loop already ended, and its streams with it
                pass


def register(ctx) -> Optional[str]:
    """Register the screen with Hermes; None on success, else why Hermes did not take it."""
    screen = MacScreen()
    ctx.on_unload(screen.close)
    if ctx.register_screen_provider(screen) is None:
        screen.close()
        return "Hermes refused the screen provider (its own log line says why)"
    return None
