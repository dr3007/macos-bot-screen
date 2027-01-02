# Changelog

All notable changes to macOS Bot Screen (`macos-bot-screen`) are documented here.
This project follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [2.1.0] - 2027-01-02

- **Hermes v1.1.3** (`2973acab88a1580343b65a9811748f0c3e14840f`). Two seams moved: `bots.desktop.runtime.start` and
  `stop`. Upstream's start now returns a takeover to the agent when the screen it was made on is gone, and its stop
  keeps a sandbox screen that did not answer. Both act only on core's own Linux and sandbox screens. The Mac's desktop
  returns before either, so a takeover of the Mac still ends only when the person ends it or someone forces Stop.
- The guard holds one set of fingerprints per reviewed Hermes, and all six seams must match the same set. v1.0.7 to
  v1.1.2 keep the fingerprints they had.
- `drift_check.py` prints the matched commit as `fingerprinted_ref`, or null when nothing matches.
- New tests: takeover kept across start, a vanished screen and a reconnect; Stop refused, then forced; core's start and
  stop never reached in desktop mode; other profiles reach core with their own arguments; mixed fingerprints refused.
- Tested on Hermes v1.1.2 (`d8778557d325`): version guard passes, 100/100 tests, e2e smoke 15/15 with a real frame.
- `tools/run_tests.py --e2e --frame` keeps the real `HOME`, so the frame check can reach the screen-capture
  helper; before, it failed with a fake `HOME`. The plugin itself is unchanged.

## [2.0.0] - 2026-12-25

- **Official route.** Where Hermes has `ctx.register_screen_provider` (proposed in NousResearch/hermes-agent#168134)
  the plugin registers there and patches nothing. Elsewhere it patches the same six seams as 1.0.1, with the same
  fingerprints. Never both, and a failed registration never falls back to patching.
- On the official route the screen is `"host"`: one Take Over pauses every agent that drives this Mac.
- On the official route input counts only for the person it came from, including a key that was still queued when
  someone else took over.
- New setting `bot_desktop.native_alt_key: option` (official route) for watching from Windows or Linux.
- A WARNING when the Hermes build does not end an abandoned takeover.
- `drift_check.py` also prints `route` and `warning`.

## [1.0.1] - 2026-12-20

Re-fingerprinted for Hermes Agent v1.0.7 (`364f6582025d4c9c85690e1030924699f175b02d`).

- One seam moved: `hermes_cli.web_routers.display._bridge`. Upstream now dials a sandbox-hosted screen under
  the profile's full scope (`_dial_sandbox`) and closes 4001 instead of erroring when the sandbox is
  unreachable. That path is core's own (the wrapper still defers to the original for every non-native
  profile), so only `CORE_REF` and that hash change. All other seams, call sites and dependencies are
  unchanged at v1.0.7.
- Validated: 100/100 tests on v1.0.7; with 1.0.0 the same suite fails its 6 guard tests on v1.0.7, as it
  should.

## [1.0.0] - 2026-12-11

First public release.

- Hermes general plugin (`kind: standalone`, `manifest_version: 2`) that serves the Mac's real main desktop
  to Hermes' built-in Bot Screen pane (Hermes Desktop, web app, mobile) with Watch, Take Over and Hand Back.
- Opt-in via `bot_desktop.native_macos: true` and `bot_desktop.native_mode: desktop`; inert otherwise.
- Six core seams wrapped strictly in memory, each guarded by exact signature + `sha256(inspect.getsource())`
  at Hermes `750c82d8c6ea29fe0d431cd71d4baef86692eb64` (Hermes Desktop v1.0.2), plus call-site, check-order
  and dependency guards. All-or-nothing; one WARNING on refusal; original functions restored on unload.
- Reuses core's display RPCs, single-use ticket flow and control lease. No new ports, routes or auth.
- `drift_check.py`, a read-only "would this activate on that bundle?" gate for after a Hermes update.
- 100 tests against a pristine copy of the fingerprinted Hermes commit, plus a 14-step discovery + loopback
  RFB end-to-end smoke that never sends input.

[2.1.0]: https://github.com/dr3007/macos-bot-screen/releases/tag/v2.1.0
[2.0.0]: https://github.com/dr3007/macos-bot-screen/releases/tag/v2.0.0
[1.0.1]: https://github.com/dr3007/macos-bot-screen/commit/ac4c49c
[1.0.0]: https://github.com/dr3007/macos-bot-screen/commit/c84c138
