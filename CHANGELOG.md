# Changelog

All notable changes to macOS Bot Screen (`macos-bot-screen`) are documented here.
This project follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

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

[1.0.0]: https://github.com/dr3007/macos-bot-screen/releases/tag/v1.0.0
