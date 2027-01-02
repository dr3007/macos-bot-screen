# macOS Bot Screen (`macos-bot-screen`) — desktop mode

_Unofficial Hermes plugin. Full docs, install and uninstall steps: https://github.com/dr3007/macos-bot-screen_

A Hermes general plugin. It serves the Mac's **main desktop** to the official hermes-bots **Screen** pane
(noVNC/RFB) on Hermes Desktop and on the web app (iPhone). You can watch, **Take Over** and **Hand Back**.
It uses only core surfaces: the `display.status/start/stop/observe/thumbnail` RPCs, the core control
lease (`display.lease.acquire/release`, which already pauses `computer_use` with `human_has_control`),
and core `/api/display/ws` with its single-use tickets.

It takes one of two routes when it loads, never both:

- **Official:** Hermes has `ctx.register_screen_provider`. `provider.py` registers there and nothing is patched.
  One Take Over pauses every agent that drives this Mac.
- **Patched:** Hermes has no such hook. `seams.py` wraps six core functions, fingerprinted against Hermes
  **364f6582025d** (v1.0.7 to v1.1.2) and **2973acab88a1** (v1.1.3). The rest of this file describes this route unless it says otherwise.

## When it does anything

Everything below must hold, or the plugin does nothing. The official route needs 1-4, plus the last check of 5:

1. The plugin is enabled (`plugins.enabled` contains `macos-bot-screen`).
2. The loading profile's `config.yaml` has `bot_desktop.native_macos: true` **and**
   `bot_desktop.native_mode: desktop`. Window mode is Phase 2.
3. It runs on macOS, with in-process plugins (not `plugins.isolation: host`, and not inside a plugin-host child).
4. Core does not already ship `bots.desktop.native`. If an upstream merge or a patched checkout provides it,
   the plugin steps aside.
5. **Preflight passes.** Every check below must pass:
   - each of the 6 seams: exact signature, and the sha256 of all six sources from one reviewed Hermes;
   - the core call sites that resolve those seams late;
   - the order of checks in `/api/display/ws`: Host/Origin → ticket → sign-out → `_bridge`;
   - every core symbol the vendored code uses.

If any check fails, the gateway log gets **one** WARNING naming the reason, and core stays untouched. On
success, the log gets one INFO line: `macos-bot-screen active: 6 core screen seams patched ...`

Gates 2 and 3 are also re-checked **per call** for the current profile, so other profiles in the same
gateway get byte-identical core behaviour.

## The 6 seams (module attributes that core looks up at call time)

| Seam | Serves |
|---|---|
| `bots.desktop.runtime.status` / `start` / `stop` | `display.status` / `display.start` / `display.stop` |
| `bots.desktop.runtime.rfb_socket_path` | the `display.observe` "screen is up" precondition before core mints its ticket |
| `bots.desktop.thumbnail.thumbnail_data_url` | `display.thumbnail` (Screen hero). It is suppressed while a human holds the lease. |
| `hermes_cli.web_routers.display._bridge` | `/api/display/ws`. It is reached only **after** core's Host/Origin, ticket and sign-out checks; it hands the socket to the vendored native RFB server. |

`seams.apply()` is all-or-nothing and returns `undo`, which `register()` hands to `ctx.on_unload`. Disabling
or reloading the plugin restores the exact original functions. A stale undo never clobbers a newer load.

## What is not included (Phase 1)

- **The 10 agent-side `computer_use` wrappers** (background_only, Finder/file-open, desktop-coordinate routing,
  window follow). They are not needed for watch, Take Over or Hand Back: core `computer_use` already
  captures `app="screen"`, and the core lease already pauses the agent.
- Window mode (`native_mode: window`) and its plugin pane.
- Transport negotiation fields on the wire (`transport`, `supported_transports`).
- The `tui_gateway/server.py` profile-first-import fix (upstream bug).

## Layout

```
plugin.yaml, __init__.py (register: fail-safe, never raises), seams.py (guards + wrappers + undo),
provider.py (the official route)
_vendor/   the add-on's own modules: native, native_desktop, native_hid, native_input, native_preview,
           native_rfb, native_rfb_protocol, display_native, display_native_rfb, cua_snapshot, policy
drift_check.py  read-only "would this activate on that Hermes bundle?" gate
```

**What changed in `_vendor/`:** these are verbatim copies of the macOS Bot Screen add-on (upstream prototype snapshot), with three changes:
- imports between the add-on's own modules were made package-relative;
- `native.status()` passes `transport` only if core's `DesktopStatus` has that field;
- `policy.py` is only `background_only()`, copied from the add-on's `cua_background.py`.

Nothing is injected into core packages, and there are no `sys.modules` aliases.

## Security

- **No new listener, port or route.** The plugin adds no HTTP or RPC route.
- **Authentication is entirely core's:**
  - the Host/Origin/client policy;
  - a single-use 30 s ticket from an authenticated `/api/ws`;
  - browser sign-out tracking.
- **Viewer input** (the real HID pointer, by default `bot_desktop.native_pointer: real`) is accepted only while
  that viewer holds the core lease.
- **Viewer limit:** at most 4 native viewers per profile.

## After a Hermes update

On the patched route the plugin fails closed until the fingerprints in `seams.py` are re-validated against the new core. To check
the drift gate without touching the gateway (read-only, throwaway HERMES_HOME), run:

```
AP="/Applications/Hermes Agent.app/Contents/Resources/agent-payload"
"$AP"/tools/python-*/bin/python3 -I ~/.hermes/plugins/macos-bot-screen/drift_check.py "$AP"
```

Exit 0 means the plugin would activate. Exit 1 means drift, and the output names the seam.
