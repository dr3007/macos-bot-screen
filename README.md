# macOS Bot Screen

**Watch, take over and hand back your real Mac desktop from Hermes Agent's built-in Bot Screen pane — on
Hermes Desktop, the web app and the phone — without Hermes shipping a VNC stack of its own.**

`macos-bot-screen` is an **unofficial, opt-in Hermes plugin** (a *general plugin*, `kind: standalone`). It
serves the Mac's **real main desktop** (not a sandbox window) to the official hermes-bots **Screen** pane
over RFB, so you can simply watch the machine, **Take Over** it as a human, and **Hand Back** to the agent.

It is a small shim, not a fork, and it picks one of two routes when it loads, never both:

- **Official:** if Hermes has the screen provider hook (`ctx.register_screen_provider`, proposed in
  [#168134](https://github.com/NousResearch/hermes-agent/pull/168134)), it registers there and patches nothing.
- **Patched:** if not, it wraps **six** existing Hermes-core functions in memory, behind an exact signature +
  source-hash guard. Nothing in core changes on disk.

- 🖥️ Real desktop, live RFB frames (about 6–7 fps on a 1600×900 desktop)
- 🖱️ Human pointer/keyboard input **only** while you hold the core control lease (Take Over)
- 🤖 Take Over pauses `computer_use` for the agent (`human_has_control`), Hand Back resumes it
- 🔐 No new ports, no new routes, no new auth: it rides Hermes core's existing `/api/display/ws` ticket flow
- 🧯 Fail-closed: on any mismatch it logs **one** WARNING and leaves core untouched

---

## Contents

| Path | What it is |
|---|---|
| [`macos-bot-screen/`](macos-bot-screen) | the plugin itself — copy this one folder into `~/.hermes/plugins/` |
| [`tests/`](tests) | the plugin's test suite (patched and official route) + `mbs_pytest_plugin.py`, the harness that loads the plugin like Hermes does |
| [`tools/`](tools) | `run_tests.py`, `e2e_smoke.py`, `fingerprint.py`, `make_plugin.py` |
| `SHA256SUMS` | sha256 of every file under `macos-bot-screen/` (`shasum -a 256 -c SHA256SUMS`) |

---

## Requirements

- **macOS** on the machine that should be visible (Apple Silicon or Intel; developed on macOS 26/27 arm64).
- **Hermes Agent v1.0.7, v1.0.8, v1.1.0, v1.1.1, v1.1.2 or v1.1.3.** The guard compares code, not version numbers. It
  knows two reviewed sets of fingerprints: one shared by v1.0.7 to v1.1.2, and one for v1.1.3, which changed
  `start` and `stop`. v1.1.3 needs plugin 2.1.0 or later.

  | Hermes | bundled commit | version guard | test suite |
  |---|---|---|---|
  | v1.0.7 | `364f6582025d` | passes | 110/110 |
  | v1.0.8 | `a6a705983d77` | passes | 100/100 |
  | v1.1.0 | `064c0c9df2d1` | passes | 100/100 |
  | v1.1.1 | `4f19896848cf` | passes | 100/100 |
  | v1.1.2 | `d8778557d325` | passes | 110/110 |
  | v1.1.3 | `2973acab88a1` | passes | 111/111 |

  The 100/100 rows were run with 2.0.0; the others with 2.1.0. All six take the patched route. No release has the hook yet; the official route is tested against the code
  proposed in #168134. A Hermes with the hook needs no fingerprints.

  On any other release, run the check in
  [After a Hermes update](#the-version-guard-and-what-happens-after-a-hermes-update).
- The bundled **cua-driver** that Hermes Desktop ships (no separate install), with macOS
  **Screen Recording** and **Accessibility** permissions granted to Hermes (System Settings → Privacy &
  Security). Screen Recording is what makes frames possible; Accessibility is what makes Take Over input
  possible.
- In-process plugins (the default; `plugins.isolation: host` is refused by the guard, because a plugin-host
  child cannot patch the gateway process).

## Install

Assumes `hermes` is the bundled launcher and `~/.hermes` is your Hermes home (adjust if not).

1. **Copy the plugin folder:**

   ```bash
   test ! -e ~/.hermes/plugins/macos-bot-screen && \
     cp -R macos-bot-screen ~/.hermes/plugins/macos-bot-screen
   ```

2. **Enable it for the profile that should serve its Mac:**

   ```bash
   hermes plugins enable macos-bot-screen
   ```

   This only appends `macos-bot-screen` under `plugins.enabled` (`hermes plugins list --plain | grep
   macos-bot-screen` shows it). The plugin declares no capabilities, so there is no consent prompt.

3. **Opt in in `~/.hermes/config.yaml`** (both keys are required; without them the plugin loads but does
   nothing):

   ```yaml
   bot_desktop:
     native_macos: true
     native_mode: desktop
   ```

   Optional: `bot_desktop.native_pointer: real` (default) draws/uses the real system pointer.
   Optional, official route only: `bot_desktop.native_alt_key: option` if you watch from Windows or Linux. The
   default treats the left Alt key as Command, which is what Mac and iPhone browsers send for it.

4. **Restart the gateway** — send **`/restart`** in a session, or quit and reopen Hermes Desktop. `plugins
   enable` also nudges the running gateway to reload plugins, but a restart gives a known state.

## Verify

1. **The log line** (one INFO line on a successful load):

   ```bash
   grep "macos-bot-screen" ~/.hermes/logs/agent.log | tail -3
   ```

   ```
   INFO hermes_plugins.macos_bot_screen: macos-bot-screen active: 6 core screen seams patched
        (fingerprints match Hermes 364f6582025d, v1.0.7 to v1.1.2); desktop mode served via display.* RPC and /api/display/ws
   ```

   On the official route the line ends `active: serving through Hermes' screen provider hook; no core function
   patched`.

   `... NOT active: <reason>` is a WARNING, and means **core is untouched** — the reason names the gate or
   the drifted seam. That is the fail-closed path working as designed.

2. **The Screen pane:** Hermes Desktop → **Bots** → (a bot) → **Screen**. Before you press Start the hero
   should already describe the native desktop: supported, display `macOS · main desktop`, geometry
   `1600x900` (instead of "Linux gateway hosts only"). Press **Start**: the live desktop appears.

3. **Acceptance checklist**
   1. **Watch** — move a window on the Mac; the pane follows.
   2. **Take Over** — ask the agent to use `computer_use`; it must answer `human_has_control`.
   3. Click and scroll in the pane — the real Mac pointer follows.
   4. **Hand Back** — the agent's `computer_use` works again.
   5. **Stop** — the screen ends and `~/.hermes/bot-desktop/native-running` disappears.

   The same pane works in the web app and on the phone (open the bot's Screen from the mobile browser).

## What it actually does

### Official route

Core keeps the ticket, the sign-in, the input filter and the control record. The plugin supplies state,
start/stop, the preview and an RFB byte stream. Its screen is `"host"`, the machine Hermes runs on, so one Take
Over pauses **every** agent that drives this Mac, not only the profile whose pane is open. If registration
fails the plugin stays off; it never falls back to patching.

If the Hermes build does not end an abandoned takeover, the plugin logs a WARNING: should a phone drop while in
control, every agent on the Mac waits until someone presses **Hand Back**.

### Patched route

Six Hermes-core module functions are looked up **at call time**, so replacing the module attribute for the
duration of the process is enough — nothing is injected into core packages, no `sys.modules` aliasing, no
files rewritten:

| Seam (wrapped only while the plugin is active) | Serves |
|---|---|
| `bots.desktop.runtime.status` / `start` / `stop` | the `display.status` / `display.start` / `display.stop` RPCs |
| `bots.desktop.runtime.rfb_socket_path` | the "is a screen up?" precondition `/api/display/observe` checks *before* core mints its single-use ticket |
| `bots.desktop.thumbnail.thumbnail_data_url` | `display.thumbnail` (the Screen hero preview); suppressed while a human holds the lease |
| `hermes_cli.web_routers.display._bridge` | `/api/display/ws`: core runs its Host/Origin → ticket → sign-out checks first, **then** hands the socket to the bundled native RFB server |

`apply()` is all-or-nothing and returns an `undo` that `register()` registers with `ctx.on_unload`, so
disabling or reloading the plugin restores the exact original functions (a stale undo never clobbers a
newer load). Gates are also re-checked **per call** for the current profile, so any other profile
multiplexed into the same gateway keeps byte-identical core behaviour.

## The version guard (and what happens after a Hermes update)

This is about the patched route. With the hook there are no fingerprints, only a check that the core symbols the
bundled modules use still exist.

Every seam is fingerprinted: exact parameter names, `sha256(inspect.getsource(fn))` against one reviewed Hermes
(`CORES` in `seams.py`; all six must come from the same one), the
core **call sites** that must keep resolving the seam late (a caller that switched to an import-time
`from … import status` would silently bypass the patch), the check order in `/api/display/ws`, and every
core symbol the bundled modules use. If any single check differs, **nothing** is patched and one WARNING
names it.

So if a Hermes update changes any of that, the plugin stops serving the native desktop until it is re-validated, and
core keeps working normally. If nothing it checks changed, as from v1.0.7 to v1.1.2, it keeps working. To check read-only, with the bundled interpreter and
a throwaway `HERMES_HOME` — it patches nothing and writes nothing:

```bash
AP="/Applications/Hermes Agent.app/Contents/Resources/agent-payload"
"$AP"/tools/python-*/bin/python3 -I -B \
  ~/.hermes/plugins/macos-bot-screen/drift_check.py "$AP"
# {"bundle_ref": "...", "route": "patched", "fingerprinted_ref": "364f6582...", "ok": true, "reason": null,
#  "warning": null}  + exit 0
```

`route` says which route that bundle would take. Exit 1 means it would not activate and the JSON says why. The plugin also steps aside automatically if a future core
ships `bots.desktop.native` itself (see [Upstream](#upstream-a-real-extension-point)).

## Security model

- **No new listener, port, route or auth scheme.** The plugin adds none of those; it reuses core's
  `/api/display/ws` and the display RPCs that Hermes Desktop already has.
- **Core owns authentication and authorization**: Host/Origin/client policy, a single-use ~30 s ticket
  minted over the authenticated `/api/ws`, and browser sign-out tracking. The plugin is reached only after
  those checks pass.
- **Loopback only.** The RFB server hands the WebSocket it was given to the bundled native desktop server;
  in this project's E2E run the display server bound to `127.0.0.1` only.
- **Input follows the lease.** Viewer pointer/keyboard events are accepted only while that viewer holds
  core's control lease (`Take Over`); the lease also pauses the agent (`human_has_control`). The plugin
  does not invent a second consent path.
- **At most 4 native viewers per profile.**
- **Reversible in-process.** Unload restores the original core functions.

That said: this is a plugin that, when enabled and opted in, shows your whole desktop to whoever can
authenticate to your Hermes display surface. Enable it on a machine and Hermes install you trust.

## Limitations

- **Desktop mode only** (`native_mode: desktop`). Window mode is not implemented.
- **One screen**: the Mac's main display, 1600×900 in the fingerprinted core; no multi-monitor picker.
- Roughly **6–7 fps** (full-frame RFB updates), fine for watching and clicking, not for video.
- **macOS host only**, and only when Hermes runs on that Mac (the gateway must be the Mac in question).
- The 10 agent-side `computer_use` routing wrappers of the upstream prototype (Finder / file-open /
  background apps / desktop-coordinate routing) are **not** included; watch + Take Over + Hand Back are.
- No transport-negotiation fields on the wire (`transport`, `supported_transports`) — the plugin routes the
  ticket at `_bridge` instead.
- On the patched route, loads only on Hermes releases whose checked functions match the fingerprints (see above).
- **Unofficial.** Not affiliated with or supported by Nous Research. It reaches into core internals on
  purpose, so treat it as a personal/experimental tool, not a supported Hermes feature.

## Uninstall

```bash
# 1. in the Screen pane: Hand Back, then Stop
hermes plugins disable macos-bot-screen
rm -rf ~/.hermes/plugins/macos-bot-screen
# 2. /restart the gateway (or quit and reopen Hermes Desktop)
```

`on_unload` restores the six original functions immediately on disable. `hermes plugins disable` moves the
name to `plugins.disabled` in `config.yaml`; remove that entry if you want no trace. If you skipped **Stop**,
delete a leftover `~/.hermes/bot-desktop/native-running` by hand. `register()` can never crash the gateway
(every exception is caught and logged), so removing the directory plus a restart is always sufficient.

## Upstream: a real extension point

This plugin exists because Hermes today has no public plugin extension point for display transport: core's
display surface assumes its own sandboxed/Linux screen. The proposed fix is
[NousResearch/hermes-agent#168134](https://github.com/NousResearch/hermes-agent/pull/168134), which lets plugins
provide a screen without patching core. It is open and not yet merged. This plugin already uses it wherever it is
present; the patched route will be removed once released versions have it.

The plugin keeps the classic `register(ctx)` entry point rather than Hermes's plugin toolkit (`hermes_sdk`):
no released toolkit can declare a screen yet, and the patched route is not something the toolkit can express.
It is not listed in the Hermes plugin catalog, so the catalog's toolkit rule (from 31 January 2027) does not
apply to installs from this repository. It will move to the toolkit once a Hermes release lets the toolkit
declare a screen.

## Development

Tests are run against a **pristine** copy of Hermes (the fingerprinted commit or a release listed above), with the Hermes Desktop
app's bundled interpreter, a fake `HOME` (the real one for `--e2e --frame`) and a throwaway `HERMES_HOME` (your real `~/.hermes` is untouched;
Hermes core source is never copied into this repository — its path comes from a flag/env var):

```bash
# patched route (110 tests, 111 on v1.1.3); a tree with the hook runs the official route's tests instead
python3 -I tools/run_tests.py --hermes-src /path/to/hermes-agent@364f6582025d

# discovery + loopback RFB handshake, no HID input (14 checks)
python3 -I tools/run_tests.py --hermes-src /path/to/hermes-agent@364f6582025d --e2e

# only rewrite SHA256SUMS / refresh the generated _vendor + ported tests from an add-on snapshot
python3 -I tools/make_plugin.py --sums-only
```

`--hermes-src` needs a source tree (not the app bundle) because the tests use core's own
`tests/conftest.py` isolation; `--payload` (default: `/Applications/Hermes Agent.app/Contents/Resources/agent-payload`)
selects the bundled Python + site-packages, and `--pytest-path` supplies `pytest` if the bundled venv has
none. See [`tools/README.md`](tools/README.md).

## License

MIT — see [LICENSE](LICENSE). Copyright (c) 2026 dr3007.
