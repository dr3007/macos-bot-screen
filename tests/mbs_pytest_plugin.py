"""pytest plugin for macos-bot-screen tests (load with ``-p mbs_pytest_plugin``).

Imports the plugin directory exactly like Hermes' loader does (``hermes_plugins.macos_bot_screen``)
WITHOUT applying anything; tests opt into the seams with the ``mbs_seams`` fixture. The plugin dir is
``$MBS_PLUGIN_DIR`` or ``../macos-bot-screen`` next to this ``tests/`` directory.
"""
from __future__ import annotations

import importlib.util
import os
import sys
import types
from pathlib import Path

import pytest

MODULE = "hermes_plugins.macos_bot_screen"


def plugin_dir() -> Path:
    return Path(os.environ.get("MBS_PLUGIN_DIR") or Path(__file__).resolve().parents[1] / "macos-bot-screen")


def load_plugin_package():
    if MODULE in sys.modules:
        return sys.modules[MODULE]
    if "hermes_plugins" not in sys.modules:
        ns = types.ModuleType("hermes_plugins")
        ns.__path__ = []
        ns.__package__ = "hermes_plugins"
        sys.modules["hermes_plugins"] = ns
    root = plugin_dir()
    spec = importlib.util.spec_from_file_location(MODULE, root / "__init__.py", submodule_search_locations=[str(root)])
    module = importlib.util.module_from_spec(spec)
    module.__package__ = MODULE
    module.__path__ = [str(root)]
    sys.modules[MODULE] = module
    spec.loader.exec_module(module)
    return module


def has_hook() -> bool:
    """Whether the Hermes under test has the official screen provider hook."""
    from hermes_cli.plugins import PluginContext
    return hasattr(PluginContext, "register_screen_provider")


def pytest_configure(config):
    config.addinivalue_line("markers", "official_route: needs a Hermes with the screen provider hook")
    config.addinivalue_line("markers", "patched_route: needs a Hermes without that hook")
    load_plugin_package()
    if os.environ.get("MBS_APPLY_GLOBAL") == "1":
        # Regression mode: run CORE's own display/Bot Desktop tests with all six seams applied for the
        # whole session (profiles there never opt in, so core behaviour must be unchanged).
        from hermes_plugins.macos_bot_screen import seams
        reason = seams.preflight()
        assert reason is None, reason
        seams.apply()


#: Generated from the add-on, so the marker cannot live in them: they drive the patched WebSocket bridge.
PATCHED_ROUTE_FILES = {"test_mbs_display_native_rfb.py", "test_mbs_display_native_scope.py"}
PATCHED_ROUTE_TESTS = {"test_native_thumbnail_respects_human_control"}  # asks core's thumbnail through the patch


def pytest_collection_modifyitems(items):
    hook = has_hook()
    for item in items:
        if item.path.name in PATCHED_ROUTE_FILES or item.originalname in PATCHED_ROUTE_TESTS:
            item.add_marker(pytest.mark.patched_route)
        if item.get_closest_marker("patched_route" if hook else "official_route"):
            item.add_marker(pytest.mark.skip(reason="this Hermes has the hook: official route only" if hook
                                             else "this Hermes has no hook: patched route only"))


@pytest.fixture
def mbs():
    return load_plugin_package()


@pytest.fixture
def mbs_seams(mbs):
    """The six seams applied as in production (preflight must pass on this core), undone afterwards."""
    from hermes_plugins.macos_bot_screen import seams
    if has_hook():  # the vendored code under test runs unpatched there, as it does in production
        yield seams
        return
    reason = seams.preflight()
    assert reason is None, reason
    if os.environ.get("MBS_RED") == "1":  # RED run: prove the seam-dependent tests need the plugin
        yield seams
        return
    undo = seams.apply()
    assert len(seams.active()) == len(seams.SEAMS)
    yield seams
    undo()
    assert seams.active() == []


class FakeCtx:
    def __init__(self, *, fail_on_unload: bool = False):
        self.unload: list = []
        self.fail_on_unload = fail_on_unload

    def on_unload(self, callback):
        if self.fail_on_unload:
            raise RuntimeError("ledger refused on_unload")
        self.unload.append(callback)


@pytest.fixture
def fake_ctx():
    return FakeCtx


@pytest.fixture
def opt_in():
    """Write this test's profile config.yaml (HERMES_HOME is per-test, isolated by the core conftest)."""
    from hermes_constants import get_hermes_home

    def write(native_macos=True, native_mode="desktop", extra: str = ""):
        lines = ["bot_desktop:"]
        if native_macos is not None:
            lines.append(f"  native_macos: {'true' if native_macos else 'false'}")
        if native_mode is not None:
            lines.append(f"  native_mode: {native_mode}")
        if len(lines) == 1:
            lines = []
        (get_hermes_home() / "config.yaml").write_text("\n".join(lines) + "\n" + extra, encoding="utf-8")
    return write
