# tools

Helper scripts. Nothing here runs on its own; nothing here touches a live gateway, a live `~/.hermes`, or
the signed Hermes app bundle.

| Script | What it does |
|---|---|
| `run_tests.py` | runs the plugin's pytest suite (or the e2e smoke) against a **pristine clone** of Hermes at the fingerprinted commit, with the Hermes Desktop app's bundled Python, a fake `HOME` (the real one with `--frame`) and a throwaway `HERMES_HOME`. The clone is where pytest runs; the app bundle is only read. |
| `e2e_smoke.py` | one throwaway process: real plugin discovery (`hermes_cli.plugins.discover_plugins`) → the route this Hermes calls for (registered with the hook, or 6 seams active) → a loopback uvicorn display server → core `display.status/start/observe/stop` RPCs → a raw RFB client over `ws://127.0.0.1` using core's single-use ticket (`RFB 003.008`, ServerInit 1600×900) → reused/missing ticket refused (4401) → unload restores core. **No HID input is ever sent.** Run it through `run_tests.py --e2e`. |
| `fingerprint.py` | prints the signature + `sha256(inspect.getsource())` of the six seams on whatever code is on `sys.path`. Use it after a Hermes update to see which seams drifted. |
| `make_plugin.py` | regenerates the **generated** parts of `macos-bot-screen/` (`_vendor/` and the ported `tests/tools/test_mbs_*.py`, `tests/hermes_cli/test_mbs_*.py`) from a snapshot directory of the macOS Bot Screen add-on, and rewrites `SHA256SUMS`. Hand-written files (`plugin.yaml`, `__init__.py`, `seams.py`, `provider.py`, `drift_check.py`, `README.md`, `tests/mbs*`) are edited directly. |

## Running the suite

```bash
# patched route (110 tests, 111 on v1.1.3); a tree with the screen provider hook runs the official route's tests instead
python3 -I tools/run_tests.py --hermes-src /path/to/hermes-agent@364f6582025d

# discovery + loopback RFB handshake (14 checks)
python3 -I tools/run_tests.py --hermes-src /path/to/hermes-agent@364f6582025d --e2e

# add --frame to also pull ONE real frame of this Mac's display (needs Screen Recording; view-only)
python3 -I tools/run_tests.py --hermes-src /path/to/hermes-agent@364f6582025d --e2e --frame
```

`--frame` runs the smoke test with your real `HOME`, because the screen-capture helper only answers inside your
login session. The test and its dependencies can then see your real `HOME`. The script itself writes only to its
throwaway `HERMES_HOME` and temporary work directory. Without `--frame`, `HOME` is fake.

Flags (env equivalents in parentheses):

- `--hermes-src` (`MBS_HERMES_SRC`, required) — a Hermes **source** tree of a reviewed release that includes
  `tests/`. Needed because the tests rely on core's own `tests/conftest.py` isolation. Never modified: it is
  APFS-cloned into a temp work dir. Hermes core source is deliberately **not** vendored in this repository.
- `--payload` (`MBS_AGENT_PAYLOAD`) — the app's `agent-payload` dir, read from `manifest.json` for the
  bundled Python and site-packages. Default: `/Applications/Hermes Agent.app/Contents/Resources/agent-payload`.
- `--pytest-path` (`MBS_PYTEST_PATH`) — a directory that provides an importable `pytest`, for when the
  bundled venv has none (e.g. `pip install --target <dir> pytest pytest-asyncio`).
- `--workdir` — where the clone + fake `HOME` + `HERMES_HOME` live (default: a new temp dir, removed after).
- `--plugin` — the plugin dir under test (default `macos-bot-screen/` at the repo root).
- `MBS_RED=1` / `MBS_APPLY_GLOBAL=1` — harness modes: prove the seam-dependent tests fail without the plugin,
  and apply the seams for a whole session (regression runs of core's own tests).

Any other argument is passed through to pytest, e.g.
`... --hermes-src <tree> tests/mbs/test_mbs_guard.py -x`.

## Re-validating after a Hermes update

1. `bash`-equivalent of:

   ```bash
   AP="/Applications/Hermes Agent.app/Contents/Resources/agent-payload"
   "$AP"/tools/python-*/bin/python3 -I -B macos-bot-screen/drift_check.py "$AP"
   ```

   `route: official` needs no fingerprints: skip step 2. Exit 0 = the plugin would activate; exit 1 = drift, and the JSON names the first seam/check that moved.
2. Review the core diff for each drifted seam. Only if the behaviour the wrapper depends on is unchanged,
   add a `Core` entry with the new hashes to `CORES` in `macos-bot-screen/seams.py` (use `tools/fingerprint.py`),
   then re-run the suite and the e2e smoke.
3. Refresh `SHA256SUMS`: `python3 -I tools/make_plugin.py --sums-only`.
