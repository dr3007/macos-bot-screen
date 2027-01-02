"""The six guarded, reversible core seams that serve the native macOS desktop (Phase 1).

Each seam is a module-global function that core resolves at CALL time, so replacing the module attribute
is enough; nothing is injected into core packages and no core file changes on disk.

    bots.desktop.runtime.status / start / stop      display.status / display.start / display.stop
    bots.desktop.runtime.rfb_socket_path            the display.observe "is a screen up?" precondition
    bots.desktop.thumbnail.thumbnail_data_url       display.thumbnail (the Screen hero preview)
    hermes_cli.web_routers.display._bridge          /api/display/ws, AFTER core's Host/Origin, ticket and
                                                    sign-out checks -> the vendored native RFB server

Every wrapper defers to the untouched original unless the CURRENT profile (read per call) has
``bot_desktop.native_macos: true`` and ``native_mode: desktop``; in that case it calls the original with
the exact arguments it received, so a non-opted-in profile (e.g. another profile multiplexed in the same
gateway) sees byte-identical core behaviour.

Preflight is all-or-nothing: each seam's exact signature, the sha256 of all six sources against ONE reviewed
core in :data:`CORES` (never a mix of two), the late-binding call sites in core, and every core symbol the
vendored code relies on must match. One mismatch => :func:`preflight` returns a reason naming it and
:func:`apply` is never called.
"""
from __future__ import annotations

import functools
import hashlib
import importlib
import importlib.util
import inspect
import logging
import os
import sys
from pathlib import Path
from typing import Any, Callable, NamedTuple, Optional

log = logging.getLogger(__name__)

_MARK = "_mbs_wrapped"


class Seam(NamedTuple):
    module: str
    attr: str
    params: tuple[str, ...]

    @property
    def name(self) -> str:
        return f"{self.module}.{self.attr}"


SEAMS: tuple[Seam, ...] = (
    Seam("bots.desktop.runtime", "status", ("profile",)),
    Seam("bots.desktop.runtime", "start", ("wait_seconds",)),
    Seam("bots.desktop.runtime", "stop", ("still_due",)),
    Seam("bots.desktop.runtime", "rfb_socket_path", ()),
    Seam("bots.desktop.thumbnail", "thumbnail_data_url", ("max_size", "quality")),
    Seam("hermes_cli.web_routers.display", "_bridge", ("ws", "info")),
)


class Core(NamedTuple):
    ref: str                  # the Hermes commit these were taken from
    releases: str             # the releases that carry exactly these six sources
    sha256: tuple[str, ...]   # sha256 of inspect.getsource(<function>), in SEAMS order


# Cores whose seam sources were read and tested against the wrappers below.
CORES: tuple[Core, ...] = (
    Core("364f6582025d4c9c85690e1030924699f175b02d", "v1.0.7 to v1.1.2", (
        "13e37c55a7b41b78b7cb31c15a45fadb0b52abb52b006d4af738b9a44c89b05e",
        "1462c06a7b61ce6901ecbd04fe49add7d3d3e51cdeffdc2189b4b406aedaada4",
        "f2c0a1e8e97e484a86e1b4e196b6180f0a0478904c277dae6b5c63ea0e7648d9",
        "a05f64a119759ed0d8b12bb3ca82b8e325d0e4ddec520e73321ac1698895dd10",
        "3b1e7f238ae63dd998995efd502be9c5f3863baf03afb5ebb674d789e0433358",
        "89ea7665b029c4f0fd9449e7c49309d65e5a95acb6900ef3b1edaef366d83ff2")),
    # start() also hands a takeover made on a screen that is gone back to the agent, and stop() keeps a sandbox
    # screen that did not answer. Both only for core's own Linux and sandbox screens: the native branch returns
    # before either, so a takeover of the Mac still ends only when the person (or a forced stop) ends it.
    Core("2973acab88a1580343b65a9811748f0c3e14840f", "v1.1.3", (
        "13e37c55a7b41b78b7cb31c15a45fadb0b52abb52b006d4af738b9a44c89b05e",
        "5805132778aa56f5e538dc93f260856f90f881af106345d73fcb61e898c7cead",
        "b7f394eb0d297eb24c6e005178d1706dfd2e2c0ba2f106088f8906081b79f9d6",
        "a05f64a119759ed0d8b12bb3ca82b8e325d0e4ddec520e73321ac1698895dd10",
        "3b1e7f238ae63dd998995efd502be9c5f3863baf03afb5ebb674d789e0433358",
        "89ea7665b029c4f0fd9449e7c49309d65e5a95acb6900ef3b1edaef366d83ff2")),
)

# Behaviour fingerprint of the core CALLERS: each must still look the seam up at call time (a caller that
# switched to ``from ... import status`` at import time would silently bypass the patch).
CALL_SITES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("tui_gateway.methods_display", (
        "st = _bd_runtime.status()",
        "_bd_runtime.start()",
        "stopped = _bd_runtime.stop()",
        "if _bd_runtime.rfb_socket_path() is None and not _bd_runtime.sandbox_screen_running():",
        "from bots.desktop.thumbnail import thumbnail_data_url",
        "data_url = thumbnail_data_url()",
        "if before.holder == _bd_lease.HUMAN:",
    )),
    ("tui_gateway.server", ("_session_profile_runtime_scope",)),
    ("tui_gateway.model_switch", ("def _session_profile_runtime_scope(session: dict",)),
)
# /api/display/ws must run core's checks, in this order, BEFORE handing the socket to _bridge.
WS_ORDER = ("_ws_request_is_allowed(ws)", "await ws.accept()", "_consume_display_ticket(ws)",
            "_signed_out(ws, info)", "await _bridge(ws, info)")

# Core symbols the vendored modules use (module, dotted attr, parameter names that must be present).
DEPENDENCIES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("bots.desktop.runtime", "_flocked", ("path",)),
    ("bots.desktop.runtime", "state_dir", ()),
    ("bots.desktop.runtime", "_profile_name", ()),
    ("bots.desktop.runtime", "touch_activity", ()),
    ("bots.desktop.runtime", "DesktopStatus", ()),
    ("bots.desktop.lease", "get", ("profile_key",)),
    ("bots.desktop.lease", "acquire", ("viewer_id", "profile_key")),
    ("bots.desktop.lease", "release", ("viewer_id", "profile_key")),
    ("bots.desktop.lease", "viewer_may_send_input", ("viewer_id", "profile_key")),
    ("bots.desktop.lease", "HUMAN", ()),
    ("bots.desktop.lease", "AGENT", ()),
    ("bots.desktop.placement", "resolve", ()),
    ("bots.desktop.placement", "GATEWAY", ()),
    ("gateway.status", "_get_lock_dir", ()),
    ("hermes_cli.web_routers.display", "_signed_out", ("ws", "info")),
    ("hermes_cli.web_routers.display", "_should_evict", ("held", "lease", "viewer_id")),
    ("hermes_cli.web_routers.display", "display_ws", ("ws",)),
    ("tools.computer_use.backend", "ActionResult", ()),
    ("tools.computer_use.backend", "CaptureResult", ()),
    ("tools.computer_use.cua_backend", "_cua_configured_permission_mode", ()),
    ("tools.computer_use.cua_backend", "CuaDriverBackend.capture", ("mode", "app", "pid", "window_id")),
    ("tools.computer_use.cua_backend", "CuaDriverBackend.start", ()),
    ("tools.computer_use.cua_backend", "CuaDriverBackend.stop", ()),
    ("tools.computer_use.cua_backend", "CuaDriverBackend.list_windows", ()),
    ("tools.computer_use.cua_backend", "CuaDriverBackend.call_tool", ()),
    ("tools.computer_use.cua_backend", "CuaDriverBackend._action", ("name", "args")),
    ("tools.computer_use.cua_backend_driver", "cua_driver_binary_available", ()),
    ("tools.computer_use.cua_backend_parse", "_parse_key_combo", ()),
    ("tools.computer_use.cua_backend_parse", "_image_from_tool_result", ()),
    ("tools.computer_use.cua_backend_parse", "_parse_elements_from_structured", ()),
    ("hermes_constants", "get_hermes_home", ()),
    ("hermes_constants", "secure_parent_dir", ()),
    ("hermes_constants", "set_hermes_home_override", ()),
    ("hermes_constants", "reset_hermes_home_override", ()),
    ("hermes_constants", "hermes_home_key", ()),
    ("hermes_platform.host.facts", "os_family", ()),
)
_STATUS_FIELDS = {"profile", "supported", "installed", "missing", "running", "pid", "display", "socket",
                  "geometry", "browser", "install_command", "blocker"}


# ── helpers ─────────────────────────────────────────────────────────────────────────────────────────
def _original(fn: Any) -> Any:
    """Unwrap any macos-bot-screen wrapper (a previous load of this plugin in this process)."""
    while getattr(fn, _MARK, False):
        fn = fn.__wrapped__
    return fn


def _resolve(module: str, dotted: str) -> tuple[Any, str, Any]:
    owner: Any = importlib.import_module(module)
    parts = dotted.split(".")
    for part in parts[:-1]:
        owner = getattr(owner, part)
    return owner, parts[-1], getattr(owner, parts[-1])


def _source_text(module: str) -> str:
    """A core module's source WITHOUT importing it (no side effects in non-gateway processes)."""
    spec = importlib.util.find_spec(module)
    if spec is None or not spec.origin or not spec.origin.endswith(".py"):
        raise ImportError(f"no source for {module}")
    return Path(spec.origin).read_text(encoding="utf-8")


def fingerprint(fn: Any) -> str:
    return hashlib.sha256(inspect.getsource(_original(fn)).encode("utf-8")).hexdigest()


# ── preflight ───────────────────────────────────────────────────────────────────────────────────────
def environment_reason() -> Optional[str]:
    if sys.platform != "darwin":
        return "macOS only"
    if os.environ.get("HERMES_PLUGIN_HOST_PROCESS") == "1":
        return "loaded inside a plugin-host child (plugins.isolation: host); patches could not reach the gateway"
    try:
        from hermes_cli.plugin_isolation import ISOLATION_IN_PROCESS, isolation_mode
        if isolation_mode() != ISOLATION_IN_PROCESS:
            return "plugins.isolation is not in_process; patches could not reach the gateway"
    except ImportError:
        pass
    if importlib.util.find_spec("bots.desktop.native") is not None:
        return ("core already ships bots.desktop.native (upstream merge or a patched checkout); "
                "the plugin steps aside")
    return None


def matched_core() -> Optional[Core]:
    """The reviewed core whose six seam sources are ALL the ones in this process, or None."""
    try:
        found = tuple(fingerprint(_resolve(seam.module, seam.attr)[2]) for seam in SEAMS)
    except (ImportError, AttributeError, OSError, TypeError):
        return None
    return next((core for core in CORES if core.sha256 == found), None)


def seam_reason() -> Optional[str]:
    """None when every seam, call site and dependency matches one reviewed core; else the FIRST drift found."""
    for index, seam in enumerate(SEAMS):
        try:
            _, _, fn = _resolve(seam.module, seam.attr)
        except (ImportError, AttributeError) as exc:
            return f"seam {seam.name} is missing ({type(exc).__name__}: {exc})"
        fn = _original(fn)
        if not callable(fn):
            return f"seam {seam.name} is not callable"
        params = tuple(inspect.signature(fn).parameters)
        if params != seam.params:
            return f"seam {seam.name} signature drifted: {params} != {seam.params}"
        if seam.attr == "_bridge" and not inspect.iscoroutinefunction(fn):
            return f"seam {seam.name} is no longer a coroutine function"
        try:
            digest = fingerprint(fn)
        except (OSError, TypeError) as exc:
            return f"seam {seam.name} source unavailable ({exc})"
        known = list(dict.fromkeys(core.sha256[index] for core in CORES))
        if digest not in known:
            return (f"seam {seam.name} source drifted from every reviewed Hermes ({', '.join(c.releases for c in CORES)}): "
                    f"sha256 {digest[:12]} not in {', '.join(k[:12] for k in known)}")
    if matched_core() is None:
        return "the six seams do not all come from one reviewed Hermes; each matches, but not the same one"
    for module, needles in CALL_SITES:
        try:
            text = _source_text(module)
        except (ImportError, OSError, ValueError) as exc:
            return f"call site module {module} unavailable ({exc})"
        for needle in needles:
            if needle not in text:
                return f"call site drifted: {module} no longer contains {needle!r}"
    try:
        from hermes_cli.web_routers import display
        ws_src = inspect.getsource(display.display_ws)
    except Exception as exc:  # noqa: BLE001 - any failure is drift
        return f"call site hermes_cli.web_routers.display.display_ws unavailable ({exc})"
    positions = [ws_src.find(n) for n in WS_ORDER]
    if -1 in positions or positions != sorted(positions):
        return "call site drifted: /api/display/ws no longer runs Host/ticket/sign-out checks before _bridge"
    return dependency_reason()


def dependency_reason(*, bridge: bool = True) -> Optional[str]:
    """None when every core symbol the vendored code uses still fits. ``bridge=False`` leaves out the
    WebSocket bridge's own, which only the patched route calls."""
    for module, dotted, params in DEPENDENCIES:
        if not bridge and module == "hermes_cli.web_routers.display":
            continue
        try:
            _, _, obj = _resolve(module, dotted)
        except (ImportError, AttributeError) as exc:
            return f"dependency {module}.{dotted} is missing ({type(exc).__name__})"
        if params:
            try:
                have = set(inspect.signature(obj).parameters)
            except (TypeError, ValueError):
                return f"dependency {module}.{dotted} has no signature"
            if not set(params) <= have:
                return f"dependency {module}.{dotted} signature drifted (needs {params})"
    import dataclasses
    from bots.desktop.runtime import DesktopStatus
    if not _STATUS_FIELDS <= {f.name for f in dataclasses.fields(DesktopStatus)}:
        return "dependency bots.desktop.runtime.DesktopStatus fields drifted"
    from tools.computer_use import cua_backend_capture
    if "screen" not in getattr(cua_backend_capture, "_FULL_SCREEN_SENTINELS", ()):
        return "dependency tools.computer_use.cua_backend_capture no longer treats app='screen' as the full desktop"
    return None


def preflight() -> Optional[str]:
    return environment_reason() or seam_reason()


# ── the wrappers ────────────────────────────────────────────────────────────────────────────────────
def _guarded(check: Callable[[], bool], what: str) -> bool:
    try:
        return bool(check())
    except Exception:  # noqa: BLE001 - an unreadable native state must never break core
        log.warning("macos-bot-screen: %s check failed; using core behaviour", what, exc_info=True)
        return False


def _wrappers(v) -> dict[str, Callable[[Callable], Callable]]:
    native, native_preview, display_native_rfb = v.native, v.native_preview, v.display_native_rfb

    def status(orig):
        sig = inspect.signature(orig)

        @functools.wraps(orig)
        def status(*args, **kwargs):
            if _guarded(native.desktop_mode, "status"):
                from bots.desktop.runtime import _profile_name
                profile = sig.bind(*args, **kwargs).arguments.get("profile")
                return native.status(profile or _profile_name())
            return orig(*args, **kwargs)
        return status

    def start(orig):
        @functools.wraps(orig)
        def start(*args, **kwargs):
            if _guarded(native.desktop_mode, "start"):
                from bots.desktop.runtime import _profile_name
                native.start()
                return native.status(_profile_name())
            return orig(*args, **kwargs)
        return start

    def stop(orig):
        @functools.wraps(orig)
        def stop(*args, **kwargs):
            from bots.desktop.runtime import state_dir
            if (state_dir() / "native-running").exists():  # only a screen this plugin started
                return native.stop()
            return orig(*args, **kwargs)
        return stop

    def rfb_socket_path(orig):
        @functools.wraps(orig)
        def rfb_socket_path(*args, **kwargs):
            # display.observe only asks "is a screen up?" before minting its single-use ticket.
            if _guarded(lambda: native.desktop_mode() and native.running(), "rfb_socket_path"):
                from bots.desktop.runtime import state_dir
                return state_dir() / "native-running"
            return orig(*args, **kwargs)
        return rfb_socket_path

    def thumbnail_data_url(orig):
        sig = inspect.signature(orig)

        @functools.wraps(orig)
        def thumbnail_data_url(*args, **kwargs):
            if _guarded(native.desktop_mode, "thumbnail"):
                bound = sig.bind(*args, **kwargs)
                bound.apply_defaults()
                if not native.running():
                    return None
                return native_preview.thumbnail(bound.arguments["max_size"], bound.arguments["quality"])
            return orig(*args, **kwargs)
        return thumbnail_data_url

    def _bridge(orig):
        sig = inspect.signature(orig)

        @functools.wraps(orig)
        async def _bridge(*args, **kwargs):
            # Reached only after core accepted Host/Origin, consumed the single-use ticket and checked
            # sign-out. Decide under the TICKET's profile home, never the process default.
            bound = sig.bind(*args, **kwargs)
            ws, info = bound.arguments["ws"], bound.arguments["info"]
            home = info.get("hermes_home") if isinstance(info, dict) else None
            serve = False
            if home:
                from hermes_constants import reset_hermes_home_override, set_hermes_home_override
                token = set_hermes_home_override(Path(str(home)))
                try:
                    serve = _guarded(lambda: native.desktop_mode() and native.running(), "display bridge")
                finally:
                    reset_hermes_home_override(token)
            if serve:
                return await display_native_rfb.bridge_native_rfb(ws, info)
            return await orig(*args, **kwargs)
        return _bridge

    return {"status": status, "start": start, "stop": stop, "rfb_socket_path": rfb_socket_path,
            "thumbnail_data_url": thumbnail_data_url, "_bridge": _bridge}


def apply() -> Callable[[], None]:
    """Patch all six seams or none. Call only after :func:`preflight` returned None. Returns ``undo``."""
    from types import SimpleNamespace
    from ._vendor import display_native_rfb, native, native_preview  # import errors surface BEFORE patching
    makers = _wrappers(SimpleNamespace(native=native, native_preview=native_preview,
                                       display_native_rfb=display_native_rfb))
    planned = []
    for seam in SEAMS:
        owner, attr, current = _resolve(seam.module, seam.attr)
        orig = _original(current)
        wrapper = makers[attr](orig)
        setattr(wrapper, _MARK, True)
        wrapper.__wrapped__ = orig
        planned.append((owner, attr, orig, wrapper))
    done: list = []
    try:
        for owner, attr, orig, wrapper in planned:
            setattr(owner, attr, wrapper)
            done.append((owner, attr, orig, wrapper))
    except BaseException:
        _restore(done)
        raise

    def undo() -> None:
        _restore(done)
        done.clear()
    undo.__name__ = "macos_bot_screen_undo"
    return undo


def _restore(done: list) -> None:
    for owner, attr, orig, wrapper in reversed(done):
        try:
            if getattr(owner, attr, None) is wrapper:  # never clobber a newer load's wrapper
                setattr(owner, attr, orig)
        except Exception:  # noqa: BLE001
            log.warning("macos-bot-screen: could not restore %s.%s", getattr(owner, "__name__", owner), attr,
                        exc_info=True)


def active() -> list[str]:
    """Names of the seams currently wrapped in this process (diagnostics/tests)."""
    out = []
    for seam in SEAMS:
        try:
            if getattr(_resolve(seam.module, seam.attr)[2], _MARK, False):
                out.append(seam.name)
        except (ImportError, AttributeError):
            pass
    return out
