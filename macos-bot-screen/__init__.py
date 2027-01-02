"""macos-bot-screen: general-plugin entry point (desktop mode only).

``register(ctx)`` never raises. It serves the Mac's desktop by exactly one of two routes:

* **official**: Hermes has ``ctx.register_screen_provider``, so :mod:`.provider` registers there and no core
  function is patched. If that fails the plugin stays off; it never falls back to patching;
* **patched**: Hermes has no such hook, so the six screen seams in :mod:`.seams` are applied, all-or-nothing.

Gates for both routes are 1-4, and the core symbols the vendored code uses. The patched route adds 5:

1. the plugin is enabled (otherwise this module is never imported);
2. the profile that loads it opted in: ``bot_desktop.native_macos: true`` AND
   ``bot_desktop.native_mode: desktop``;
3. macOS, in-process plugin isolation (not inside a plugin-host child);
4. core does not already ship ``bots.desktop.native`` (upstream merge / patched checkout);
5. every seam matches its signature + source fingerprint from one reviewed Hermes (``seams.CORES``), every core call
   site still resolves it late, and every core symbol the vendored code uses still exists.

Any failure logs ONE warning naming the reason and leaves core behaviour untouched. ``on_unload``
restores the original core functions.
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)  # hermes_plugins.macos_bot_screen -> gateway.log + agent.log

PLUGIN_ID = "macos-bot-screen"


def opt_in_reason() -> str | None:
    """None when this profile opted in to desktop mode, else why the plugin stays inert."""
    from hermes_cli.config import load_config_readonly
    cfg = load_config_readonly() or {}
    bd = cfg.get("bot_desktop") or {}
    if not isinstance(bd, dict) or bd.get("native_macos") is not True:
        return "bot_desktop.native_macos is not true for this profile"
    if bd.get("native_mode") != "desktop":
        return f"bot_desktop.native_mode is {bd.get('native_mode')!r}, not 'desktop' (Phase 1 serves desktop mode only)"
    return None


def _register_official(ctx) -> None:
    from . import provider
    reason = provider.preflight() or provider.register(ctx)
    if reason:
        log.warning("%s NOT active: %s; core Bot Desktop behaviour unchanged", PLUGIN_ID, reason)
        return
    log.info("%s active: serving through Hermes' screen provider hook; no core function patched", PLUGIN_ID)
    from bots.desktop import lease
    if not hasattr(lease, "release_abandoned"):
        log.warning("%s: this Hermes build does not end an abandoned takeover. If a phone or browser drops while "
                    "in control, every agent on this Mac waits until someone presses Hand Back", PLUGIN_ID)


def register(ctx) -> None:
    undo = None
    try:
        reason = opt_in_reason()
        if reason:
            log.info("%s inactive (opt-in off): %s; no core seams patched", PLUGIN_ID, reason)
            return
        if hasattr(ctx, "register_screen_provider"):
            _register_official(ctx)
            return
        from . import seams
        reason = seams.preflight()
        if reason:
            log.warning("%s NOT active: %s; no core seams patched, core Bot Desktop behaviour unchanged",
                        PLUGIN_ID, reason)
            return
        core = seams.matched_core()
        undo = seams.apply()
        ctx.on_unload(undo)
        log.info("%s active: %d core screen seams patched (fingerprints match Hermes %s); "
                 "desktop mode served via display.* RPC and /api/display/ws",
                 PLUGIN_ID, len(seams.SEAMS), f"{core.ref[:12]}, {core.releases}" if core else "unknown")
    except Exception as exc:  # fail-safe: the gateway must keep running whatever happens here
        if undo is not None:
            try:
                undo()
            except Exception:
                log.debug("%s rollback after register failure also failed", PLUGIN_ID, exc_info=True)
        log.warning("%s NOT active: register failed (%s: %s); core behaviour unchanged",
                    PLUGIN_ID, type(exc).__name__, exc, exc_info=log.isEnabledFor(logging.DEBUG))
