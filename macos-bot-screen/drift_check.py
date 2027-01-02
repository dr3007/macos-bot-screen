"""Read-only drift gate: would macos-bot-screen activate on this Hermes bundle?

usage (bundled interpreter, isolated mode):
  "<agent-payload>/tools/python-*/bin/python3" -I drift_check.py "/Applications/Hermes Agent.app/Contents/Resources/agent-payload"

Imports the bundle's code from its own paths with a throwaway HERMES_HOME (no config, no state, no gateway),
loads this plugin package exactly as the loader names it, and prints which route it would take and the
preflight verdict. ``official``: the bundle has the screen provider hook. ``patched``: it does not, so all six
seams, call sites and dependencies must match; ``fingerprinted_ref`` is the reviewed Hermes commit they
match, or null. Exit 0 = it would activate; 1 = it would not (the reason says
why); 2 = usage/import error. ``warning`` is set when it would activate but this bundle does not end an
abandoned takeover. Never patches or registers anything.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import types
from pathlib import Path


def main() -> int:
    sys.dont_write_bytecode = True  # never write __pycache__ into the signed bundle or the plugin dir
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    payload = Path(sys.argv[1])
    repo = payload / "hermes-agent"
    site = next(iter(sorted((payload / "venv" / "lib").glob("python3*/site-packages"))), None)
    if not (repo / "hermes_cli").is_dir() or site is None:
        print(f"not an agent-payload dir: {payload}")
        return 2
    with tempfile.TemporaryDirectory(prefix="mbs-drift-") as home:
        os.environ["HERMES_HOME"] = home
        os.environ["HERMES_GATEWAY_LOCK_DIR"] = str(Path(home) / "locks")
        sys.path[:0] = [str(repo), str(site)]
        here = Path(__file__).resolve().parent
        ns = types.ModuleType("hermes_plugins")
        ns.__path__ = []
        sys.modules.setdefault("hermes_plugins", ns)
        spec = importlib.util.spec_from_file_location("hermes_plugins.macos_bot_screen", here / "__init__.py",
                                                      submodule_search_locations=[str(here)])
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        from hermes_plugins.macos_bot_screen import seams
        ref = None
        try:
            ref = json.loads((payload / "manifest.json").read_text()).get("ref")
        except (OSError, ValueError):
            pass
        from hermes_cli.plugins import PluginContext
        official, warning, core = hasattr(PluginContext, "register_screen_provider"), None, None
        if official:
            from hermes_plugins.macos_bot_screen import provider
            reason = provider.preflight()
            from bots.desktop import lease
            if not hasattr(lease, "release_abandoned"):
                warning = "this bundle does not end an abandoned takeover; every agent on this Mac waits for Hand Back"
        else:
            reason, core = seams.preflight(), seams.matched_core()
        print(json.dumps({"bundle_ref": ref, "route": "official" if official else "patched",
                          "fingerprinted_ref": core.ref if core else None, "ok": reason is None,
                          "reason": reason, "warning": warning}, indent=1))
        return 0 if reason is None else 1


if __name__ == "__main__":
    sys.exit(main())
