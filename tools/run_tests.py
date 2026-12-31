"""Run the macos-bot-screen tests (or the e2e smoke) against a PRISTINE copy of Hermes 364f658.

The tests import Hermes core (bots.desktop, hermes_cli, tui_gateway, ...) and rely on core's own
``tests/conftest.py`` isolation, so they need a Hermes SOURCE tree at the fingerprinted commit
(``364f6582025d4c9c85690e1030924699f175b02d``) that includes ``tests/``. That tree is never modified:
it is cloned (APFS ``cp -c``) into a throwaway work dir, our tests are copied into the clone's
``tests/`` and pytest runs there with the Hermes Desktop app's BUNDLED interpreter + site-packages,
a fake ``HOME`` and a temporary ``HERMES_HOME`` (your real ~/.hermes is never touched).

usage:
  python3 -I tools/run_tests.py --hermes-src <hermes-agent@364f658> [--pytest-path <dir>] [pytest args...]
  python3 -I tools/run_tests.py --hermes-src <...> --e2e [--frame]

Options may also come from the environment: MBS_HERMES_SRC, MBS_AGENT_PAYLOAD, MBS_PYTEST_PATH.
``--pytest-path`` is a directory containing an importable ``pytest`` (e.g. made with
``pip install --target <dir> pytest pytest-asyncio``) for when the bundled venv has none.
Stdlib only.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DEFAULT_PAYLOAD = "/Applications/Hermes Agent.app/Contents/Resources/agent-payload"


def bundle_runtime(payload: Path) -> tuple[str, str]:
    """(python, site-packages) of a Hermes Desktop agent-payload, from its manifest.json."""
    runtime = json.loads((payload / "manifest.json").read_text())["runtime"]
    return str(payload / runtime["storePython"]), str(payload / runtime["sitePackages"])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hermes-src", type=Path, default=os.environ.get("MBS_HERMES_SRC"),
                    help="Hermes source tree at 364f658 incl. tests/ (env MBS_HERMES_SRC)")
    ap.add_argument("--payload", type=Path, default=os.environ.get("MBS_AGENT_PAYLOAD", DEFAULT_PAYLOAD),
                    help="Hermes Desktop agent-payload dir (env MBS_AGENT_PAYLOAD)")
    ap.add_argument("--pytest-path", type=Path, default=os.environ.get("MBS_PYTEST_PATH"),
                    help="extra sys.path dir that provides pytest (env MBS_PYTEST_PATH)")
    ap.add_argument("--plugin", type=Path, default=REPO / "macos-bot-screen", help="plugin dir under test")
    ap.add_argument("--workdir", type=Path, help="work dir (default: a new temp dir, removed afterwards)")
    ap.add_argument("--e2e", action="store_true", help="run tools/e2e_smoke.py instead of pytest")
    ap.add_argument("--frame", action="store_true", help="e2e: also pull ONE real frame (needs Screen Recording)")
    args, pytest_args = ap.parse_known_args()
    if not args.hermes_src or not (args.hermes_src / "tests" / "conftest.py").is_file():
        ap.error("--hermes-src must be a Hermes source tree (364f658) that contains tests/conftest.py")
    payload = args.payload.expanduser().resolve()
    py, site = bundle_runtime(payload)
    plugin = args.plugin.expanduser().resolve()
    tests = REPO / "tests"

    own_workdir = args.workdir is None
    work = Path(tempfile.mkdtemp(prefix="mbs-tests-")) if own_workdir else args.workdir.expanduser().resolve()
    work.mkdir(parents=True, exist_ok=True)
    run = work / "hermes"
    if run.exists():
        shutil.rmtree(run)
    clone = subprocess.run(["cp", "-c", "-R", str(args.hermes_src.resolve()), str(run)])
    if clone.returncode != 0:  # not APFS / clonefile unsupported
        shutil.rmtree(run, ignore_errors=True)
        subprocess.run(["cp", "-R", str(args.hermes_src.resolve()), str(run)], check=True)
    targets = []
    for sub in ("tools", "hermes_cli", "mbs"):
        dst = run / "tests" / sub
        dst.mkdir(parents=True, exist_ok=True)
        for f in (tests / sub).glob("*.py"):
            shutil.copy2(f, dst / f.name)
            if f.name.startswith("test_"):
                targets.append(str((dst / f.name).relative_to(run)))
    for d in ("home", "tmp", "hermes-home"):
        (work / d).mkdir(exist_ok=True)
    pypath = [str(run), site] + ([str(args.pytest_path.resolve())] if args.pytest_path else []) + [str(tests)]
    # --frame keeps the real HOME: the bundled cua-driver daemon runs in the user's login session, and a
    # client with a fake HOME cannot reach it, so the frame never arrives. HERMES_HOME stays throwaway.
    home = os.path.expanduser("~") if args.e2e and args.frame else str(work / "home")
    env = {"PATH": "/usr/bin:/bin", "HOME": home, "HERMES_HOME": str(work / "hermes-home"),
           "PYTHONPATH": os.pathsep.join(pypath), "MBS_PLUGIN_DIR": str(plugin), "MBS_AGENT_PAYLOAD": str(payload),
           "MBS_ISOLATED": "1", "PYTHONDONTWRITEBYTECODE": "1", "TMPDIR": str(work / "tmp")}
    for key in ("MBS_RED", "MBS_APPLY_GLOBAL"):
        if os.environ.get(key):
            env[key] = os.environ[key]
    if args.e2e:
        cmd = [py, "-P", "-c",
               "import runpy,site,sys;site.addsitedir(sys.argv[1]);sys.argv=sys.argv[2:];"
               "runpy.run_path(sys.argv[0],run_name='__main__')",
               site, str(REPO / "tools" / "e2e_smoke.py")] + (["--frame"] if args.frame else [])
    else:
        if not any(not a.startswith("-") for a in pytest_args):
            pytest_args += sorted(targets)
        cmd = [py, "-P", "-c",
               "import site,sys;site.addsitedir(sys.argv[1]);import pytest;sys.exit(pytest.main(sys.argv[2:]))",
               site, "-q", "-p", "no:cacheprovider", "-o", "addopts=", "-p", "mbs_pytest_plugin", "-rfEs",
               *pytest_args]
    try:
        return subprocess.run(cmd, cwd=run, env=env).returncode
    finally:
        if own_workdir:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
