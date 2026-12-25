"""register(ctx): opt-in gating and exception isolation (the gateway must never be taken down)."""
import importlib
import logging

import pytest

pytestmark = pytest.mark.platforms("macos")
LOGGER = "hermes_plugins.macos_bot_screen"


@pytest.fixture
def seams(mbs):
    from hermes_plugins.macos_bot_screen import seams
    return seams


def _originals(seams):
    return {s.name: getattr(importlib.import_module(s.module), s.attr) for s in seams.SEAMS}


def _untouched(seams, originals):
    return seams.active() == [] and all(
        getattr(importlib.import_module(s.module), s.attr) is originals[s.name] for s in seams.SEAMS)


@pytest.mark.parametrize("config", [
    dict(native_macos=None, native_mode=None),        # no bot_desktop section at all
    dict(native_macos=False, native_mode="desktop"),
    dict(native_macos=True, native_mode="window"),    # window mode is Phase 2
    dict(native_macos=True, native_mode=None),
    dict(native_macos=None, native_mode="desktop"),
], ids=["absent", "macos-false", "window-mode", "mode-unset", "macos-unset"])
def test_opt_in_off_applies_no_patches(mbs, seams, fake_ctx, opt_in, caplog, config):
    opt_in(**config)
    originals = _originals(seams)
    ctx = fake_ctx()
    with caplog.at_level(logging.INFO, logger=LOGGER):
        mbs.register(ctx)
    assert _untouched(seams, originals)
    assert ctx.unload == []
    assert any("inactive (opt-in off)" in r.getMessage() for r in caplog.records)
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


@pytest.mark.patched_route
def test_opted_in_register_applies_and_unload_restores(mbs, seams, fake_ctx, opt_in, caplog):
    opt_in()
    originals = _originals(seams)
    ctx = fake_ctx()
    with caplog.at_level(logging.INFO, logger=LOGGER):
        mbs.register(ctx)
    assert len(seams.active()) == 6 and len(ctx.unload) == 1
    assert any("macos-bot-screen active: 6 core screen seams patched" in r.getMessage() for r in caplog.records)
    ctx.unload[0]()
    assert _untouched(seams, originals)


@pytest.mark.patched_route
@pytest.mark.parametrize("where", ["opt_in", "preflight", "apply", "on_unload", "import"])
def test_register_never_raises_and_leaves_core_untouched(mbs, seams, fake_ctx, opt_in, monkeypatch, caplog, where):
    opt_in()
    originals = _originals(seams)
    boom = RuntimeError(f"boom in {where}")

    def explode(*a, **k):
        raise boom
    if where == "opt_in":
        monkeypatch.setattr(mbs, "opt_in_reason", explode)
    elif where == "preflight":
        monkeypatch.setattr(seams, "preflight", explode)
    elif where == "apply":
        monkeypatch.setattr(seams, "apply", explode)
    elif where == "import":  # e.g. a vendored module that no longer imports on a future core
        from hermes_plugins.macos_bot_screen import _vendor
        monkeypatch.delattr(_vendor, "display_native_rfb", raising=False)
        monkeypatch.setitem(__import__("sys").modules,
                            "hermes_plugins.macos_bot_screen._vendor.display_native_rfb", None)
    ctx = fake_ctx(fail_on_unload=(where == "on_unload"))
    with caplog.at_level(logging.INFO, logger=LOGGER):
        mbs.register(ctx)  # must not raise
    assert _untouched(seams, originals)
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "NOT active: register failed" in warnings[0], warnings


@pytest.mark.patched_route
def test_register_through_the_real_plugin_loader_path(mbs, seams, opt_in, monkeypatch, tmp_path):
    """register() with a real hermes_cli PluginContext; unload via the manager's ledger restores core."""
    import shutil
    from hermes_cli import plugins as hp
    from hermes_constants import get_hermes_home
    from mbs_pytest_plugin import plugin_dir
    opt_in(extra="plugins:\n  enabled:\n    - macos-bot-screen\n")
    dest = get_hermes_home() / "plugins" / "macos-bot-screen"
    shutil.copytree(plugin_dir(), dest, ignore=shutil.ignore_patterns("tests", "__pycache__"))
    originals = _originals(seams)
    # Keep this test's own copy of the package (imported by other test modules) out of the loader's
    # eviction: claim the bare module name for another scope so the manager loads a __home_ twin.
    from hermes_cli import plugins_loader
    monkeypatch.setitem(plugins_loader._BARE_MODULE_SCOPE, "hermes_plugins.macos_bot_screen", "/elsewhere")
    manager = hp.PluginManager()
    manager.discover_and_load()
    loaded = {k: p for k, p in manager._plugins.items() if "macos-bot-screen" in k}
    assert loaded, sorted(manager._plugins)
    (plugin,) = loaded.values()
    assert plugin.enabled and not plugin.error, plugin.error
    assert len(seams.active()) == 6
    manager.unload()
    assert seams.active() == []
    for s in seams.SEAMS:
        assert getattr(importlib.import_module(s.module), s.attr) is originals[s.name]
